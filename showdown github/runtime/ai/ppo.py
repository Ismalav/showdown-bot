"""Apprentissage : imitation (warm start) puis PPO avec GAE et masques d'actions."""

import numpy as np
import torch
import torch.nn.functional as F


def _stack(episodes):
    obs, masks, actions, logps, values, rewards, dones, teachers = [], [], [], [], [], [], [], []
    for ep in episodes:
        steps = ep["steps"]
        for i, s in enumerate(steps):
            obs.append(s["obs"]); masks.append(s["mask"]); actions.append(s["action"])
            logps.append(s["logp"]); values.append(s["value"]); rewards.append(s["reward"])
            dones.append(i == len(steps) - 1)
            t = s.get("teacher")
            teachers.append(-1 if t is None else t)
    return (np.array(obs, dtype=np.float32), np.array(masks, dtype=bool), np.array(actions),
            np.array(logps, dtype=np.float32), np.array(values, dtype=np.float32),
            np.array(rewards, dtype=np.float32), np.array(dones, dtype=bool), np.array(teachers))


def gae(rewards, values, dones, gamma=0.99, lam=0.95):
    adv = np.zeros_like(rewards)
    last = 0.0
    for t in reversed(range(len(rewards))):
        next_value = 0.0 if dones[t] else values[t + 1]
        delta = rewards[t] + gamma * next_value - values[t]
        last = delta + gamma * lam * (0.0 if dones[t] else last)
        adv[t] = last
    return adv, adv + values


def ppo_update(model, optimizer, episodes, epochs=4, minibatch=512, clip=0.2,
               vf_coef=0.5, ent_coef=0.003, max_grad=0.5, bc_coef=0.0, target_kl=0.02):
    """bc_coef > 0 : garde la politique proche du professeur (ancrage qui evite la derive)."""
    if not episodes:
        return {}
    obs, masks, actions, old_logp, values, rewards, dones, teachers = _stack(episodes)
    adv, returns = gae(rewards, values, dones)
    adv = (adv - adv.mean()) / (adv.std() + 1e-8)

    obs_t = torch.as_tensor(obs); mask_t = torch.as_tensor(masks)
    act_t = torch.as_tensor(actions, dtype=torch.long)
    oldlp_t = torch.as_tensor(old_logp); adv_t = torch.as_tensor(adv); ret_t = torch.as_tensor(returns)
    teach_t = torch.as_tensor(teachers, dtype=torch.long)

    model.train()
    n = len(obs)
    stats = {"loss": 0.0, "kl": 0.0, "entropy": 0.0, "clipfrac": 0.0}
    updates = 0
    for _ in range(epochs):
        perm = torch.randperm(n)
        for start in range(0, n, minibatch):
            idx = perm[start:start + minibatch]
            logits, v = model(obs_t[idx], mask_t[idx])
            logp_all = torch.log_softmax(logits, -1)
            logp = logp_all.gather(1, act_t[idx].unsqueeze(1)).squeeze(1)
            probs = logp_all.exp()
            entropy = -(probs * logp_all.masked_fill(~mask_t[idx], 0.0)).sum(-1).mean()
            ratio = (logp - oldlp_t[idx]).exp()
            a = adv_t[idx]
            pg = -torch.min(ratio * a, ratio.clamp(1 - clip, 1 + clip) * a).mean()
            vf = F.smooth_l1_loss(v, ret_t[idx])
            loss = pg + vf_coef * vf - ent_coef * entropy
            if bc_coef > 0:
                t = teach_t[idx]
                has = t >= 0
                if has.any():
                    loss = loss + bc_coef * F.cross_entropy(logits[has], t[has])
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_grad)
            optimizer.step()
            with torch.no_grad():
                stats["kl"] += float((oldlp_t[idx] - logp).mean())
                stats["clipfrac"] += float(((ratio - 1).abs() > clip).float().mean())
            stats["loss"] += float(loss.detach()); stats["entropy"] += float(entropy.detach())
            updates += 1
        if stats["kl"] / max(1, updates) > target_kl:  # politique qui bouge trop : on s'arrete
            break
    model.eval()
    return {k: v / max(1, updates) for k, v in stats.items()}


def imitation_update(model, optimizer, episodes, epochs=3, minibatch=512, value_coef=0.5):
    """Apprend a reproduire les choix du professeur (et a estimer la valeur des positions)."""
    obs, masks, targets, rets = [], [], [], []
    for ep in episodes:
        steps = ep["steps"]
        g = 0.0
        returns = []
        for s in reversed(steps):
            g = s["reward"] + 0.99 * g
            returns.append(g)
        returns.reverse()
        for s, r in zip(steps, returns):
            if s.get("teacher") is None:
                continue
            obs.append(s["obs"]); masks.append(s["mask"]); targets.append(s["teacher"]); rets.append(r)
    if not obs:
        return {}
    obs_t = torch.as_tensor(np.array(obs, dtype=np.float32))
    mask_t = torch.as_tensor(np.array(masks, dtype=bool))
    tgt_t = torch.as_tensor(np.array(targets), dtype=torch.long)
    ret_t = torch.as_tensor(np.array(rets, dtype=np.float32))
    model.train()
    n = len(obs_t)
    total, correct, updates = 0.0, 0, 0
    for _ in range(epochs):
        perm = torch.randperm(n)
        for start in range(0, n, minibatch):
            idx = perm[start:start + minibatch]
            logits, v = model(obs_t[idx], mask_t[idx])
            loss = F.cross_entropy(logits, tgt_t[idx]) + value_coef * F.smooth_l1_loss(v, ret_t[idx])
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            total += float(loss.detach()); updates += 1
            correct += int((logits.argmax(-1) == tgt_t[idx]).sum())
    model.eval()
    return {"loss": total / max(1, updates), "accuracy": correct / max(1, n * epochs)}
