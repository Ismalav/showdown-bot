"""Reseau acteur-critique IAASUKA v3 + sauvegarde/chargement."""

from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

from .features import N_ACTIONS, OBS_SIZE

ARCH = "iaasuka-v3"


class ActorCritic(nn.Module):
    def __init__(self, obs_size=OBS_SIZE, n_actions=N_ACTIONS, hidden=512):
        super().__init__()
        self.obs_size, self.n_actions, self.hidden = obs_size, n_actions, hidden
        self.body = nn.Sequential(
            nn.Linear(obs_size, hidden), nn.LayerNorm(hidden), nn.ReLU(),
            nn.Linear(hidden, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden // 2), nn.ReLU(),
        )
        self.actor = nn.Linear(hidden // 2, n_actions)
        self.critic = nn.Linear(hidden // 2, 1)
        nn.init.orthogonal_(self.actor.weight, 0.01)
        nn.init.zeros_(self.actor.bias)

    def forward(self, obs, mask=None):
        h = self.body(obs)
        logits = self.actor(h)
        if mask is not None:
            logits = logits.masked_fill(~mask, -1e9)
        return logits, self.critic(h).squeeze(-1)

    @torch.no_grad()
    def act(self, obs_np, mask_np, greedy=False, temperature=1.0):
        obs = torch.as_tensor(obs_np, dtype=torch.float32).unsqueeze(0)
        mask = torch.as_tensor(mask_np, dtype=torch.bool).unsqueeze(0)
        logits, value = self(obs, mask)
        if greedy:
            action = int(logits.argmax(-1).item())
            logp = float(torch.log_softmax(logits, -1)[0, action].item())
        else:
            dist = torch.distributions.Categorical(logits=logits / max(1e-3, temperature))
            a = dist.sample()
            action, logp = int(a.item()), float(dist.log_prob(a).item())
        return action, logp, float(value.item())

    @torch.no_grad()
    def logp_of(self, obs_np, mask_np, action):
        """Log-probabilite d'une action imposee (ex. un reflexe du calculateur)."""
        obs = torch.as_tensor(obs_np, dtype=torch.float32).unsqueeze(0)
        mask = torch.as_tensor(mask_np, dtype=torch.bool).unsqueeze(0)
        logits, _ = self(obs, mask)
        return float(torch.log_softmax(logits, -1)[0, action].item())


def save_brain(model, path, meta=None):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    torch.save({
        "arch": ARCH,
        "obs_size": model.obs_size,
        "n_actions": model.n_actions,
        "hidden": model.hidden,
        "state_dict": model.state_dict(),
        "meta": meta or {},
    }, tmp)
    tmp.replace(path)
    # Fiche lisible sans PyTorch (le serveur l'affiche dans la liste des cerveaux).
    import json
    side = Path(str(path) + ".json")
    side_tmp = Path(str(side) + ".tmp")
    side_tmp.write_text(json.dumps({"arch": ARCH, **(meta or {})}, indent=2, ensure_ascii=False), encoding="utf-8")
    side_tmp.replace(side)


def is_v3_brain(path):
    try:
        data = torch.load(path, map_location="cpu", weights_only=False)
        return isinstance(data, dict) and data.get("arch") == ARCH
    except Exception:
        return False


def load_brain(path):
    data = torch.load(path, map_location="cpu", weights_only=False)
    if not (isinstance(data, dict) and data.get("arch") == ARCH):
        raise ValueError(f"{Path(path).name} n'est pas un cerveau v3")
    model = ActorCritic(data["obs_size"], data["n_actions"], data.get("hidden", 512))
    model.load_state_dict(data["state_dict"])
    model.eval()
    return model, data.get("meta", {})


def brain_meta(path):
    try:
        data = torch.load(path, map_location="cpu", weights_only=False)
        if isinstance(data, dict) and data.get("arch") == ARCH:
            return data.get("meta", {})
    except Exception:
        pass
    return None
