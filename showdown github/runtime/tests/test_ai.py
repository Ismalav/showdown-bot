"""Tests de l'IA v3 (encodage, apprentissage, sauvegarde) sans serveur Showdown."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import torch

RUNTIME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RUNTIME))

from poke_env.battle.move import Move  # noqa: E402
from poke_env.battle.pokemon import Pokemon  # noqa: E402

from ai import features as F  # noqa: E402
from ai.model import ActorCritic, brain_meta, load_brain, save_brain  # noqa: E402
from ai.ppo import gae, imitation_update, ppo_update  # noqa: E402


def mon(species, hp=1.0, moves=()):
    p = Pokemon(gen=9, species=species)
    p._current_hp = int(hp * 100)
    p._max_hp = 100
    for m in moves:
        p._moves[m] = Move(m, gen=9)
    return p


def fake_battle(me, opp, moves, switches, can_tera=True):
    return SimpleNamespace(
        active_pokemon=me, opponent_active_pokemon=opp,
        available_moves=[Move(m, gen=9) for m in moves], available_switches=switches,
        team={"a": me, **{f"s{i}": s for i, s in enumerate(switches)}},
        opponent_team={"o": opp}, turn=5, can_tera=can_tera,
        weather={}, fields={}, side_conditions={}, opponent_side_conditions={},
    )


# ── Encodage ─────────────────────────────────────────────────

def test_damage_estimate_respects_type_chart():
    chomp = mon("garchomp")
    eq = Move("earthquake", gen=9)
    se = F.move_damage_fraction(eq, chomp, mon("heatran"))      # x4
    neutral = F.move_damage_fraction(eq, chomp, mon("tyranitar"))  # x1
    immune = F.move_damage_fraction(eq, chomp, mon("corviknight"))  # vol : immunise
    assert se > neutral > 0
    assert immune == 0
    assert F.move_damage_fraction(Move("swordsdance", gen=9), chomp, mon("heatran")) == 0


def test_embed_shape_mask_and_values():
    me = mon("garchomp", 0.8)
    opp = mon("heatran", 0.5)
    switches = [mon("rotomwash", 1.0, ["hydropump"]), mon("clefable", 0.3)]
    b = fake_battle(me, opp, ["earthquake", "dragonclaw", "swordsdance"], switches)
    obs = F.embed(b)
    assert obs.shape == (F.OBS_SIZE,)
    assert np.isfinite(obs).all()
    mask = F.action_mask(b)
    assert mask.tolist() == [True, True, True, False, True, True, True, False, True, True, False, False, False]
    b.can_tera = False
    assert not F.action_mask(b)[4:8].any()


def test_order_action_roundtrip():
    created = []

    class P:
        def create_order(self, order, terastallize=False):
            o = SimpleNamespace(order=order, terastallize=terastallize)
            created.append(o)
            return o

        def choose_random_move(self, battle):
            return SimpleNamespace(order=None, terastallize=False)

    b = fake_battle(mon("garchomp"), mon("heatran"), ["earthquake", "dragonclaw"], [mon("rotomwash")])
    for action in (0, 1, 4, 5, 8):
        order = F.action_to_order(P(), b, action)
        assert F.order_to_action(b, order) == action


def test_robust_to_incomplete_moves():
    class Broken:
        id = "weird"

        def __getattr__(self, name):
            raise KeyError(name)

    me, opp = mon("garchomp"), mon("heatran")
    assert F.move_damage_fraction(Broken(), me, opp) == 0.0
    assert F.mv(Broken(), "priority", 0) == 0


# ── Apprentissage ────────────────────────────────────────────

def test_gae_simple_episode():
    rewards = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    values = np.zeros(3, dtype=np.float32)
    dones = np.array([False, False, True])
    adv, ret = gae(rewards, values, dones, gamma=1.0, lam=1.0)
    assert np.allclose(ret, [1.0, 1.0, 1.0])
    # Deux episodes concatenes : pas de fuite de recompense de l'un vers l'autre.
    adv, ret = gae(np.array([5.0, 0.0], dtype=np.float32), np.zeros(2, dtype=np.float32), np.array([True, True]))
    assert np.allclose(ret, [5.0, 0.0])


def make_episodes(model, n=6, steps=5, seed=0):
    rng = np.random.default_rng(seed)
    eps = []
    for _ in range(n):
        traj = []
        for t in range(steps):
            obs = rng.random(F.OBS_SIZE).astype(np.float32)
            mask = np.ones(F.N_ACTIONS, dtype=bool)
            a, logp, v = model.act(obs, mask)
            traj.append({"obs": obs, "mask": mask, "action": a, "logp": logp, "value": v,
                         "reward": float(rng.normal()), "teacher": int(rng.integers(0, F.N_ACTIONS))})
        eps.append({"steps": traj, "won": bool(rng.integers(0, 2))})
    return eps


def test_ppo_and_imitation_update_weights():
    torch.manual_seed(0)
    model = ActorCritic()
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    before = [p.detach().clone() for p in model.parameters()]
    stats = ppo_update(model, opt, make_episodes(model), bc_coef=0.3)
    assert np.isfinite(stats["loss"])
    assert any(not torch.equal(a, b) for a, b in zip(before, model.parameters()))
    st = imitation_update(model, opt, make_episodes(model, seed=1))
    assert 0.0 <= st["accuracy"] <= 1.0
    assert ppo_update(model, opt, []) == {}


def test_masked_actions_never_chosen():
    model = ActorCritic()
    obs = np.zeros(F.OBS_SIZE, dtype=np.float32)
    mask = np.zeros(F.N_ACTIONS, dtype=bool)
    mask[9] = True
    for greedy in (True, False):
        assert model.act(obs, mask, greedy=greedy)[0] == 9


def test_brain_save_load_roundtrip(tmp_path):
    model = ActorCritic()
    path = tmp_path / "iaasuka_v3_best.pt"
    save_brain(model, path, {"best_wr": 55.5, "battles": 1234})
    loaded, meta = load_brain(path)
    assert meta["best_wr"] == 55.5
    obs = np.random.default_rng(0).random(F.OBS_SIZE).astype(np.float32)
    mask = np.ones(F.N_ACTIONS, dtype=bool)
    assert model.act(obs, mask, greedy=True)[0] == loaded.act(obs, mask, greedy=True)[0]
    side = json.loads(Path(str(path) + ".json").read_text(encoding="utf-8"))
    assert side["best_wr"] == 55.5 and side["arch"] == "iaasuka-v3"
    assert brain_meta(path)["battles"] == 1234


def test_shipped_brain_loads():
    path = RUNTIME / "models" / "iaasuka_v3_best.pt"
    if path.exists():
        model, meta = load_brain(path)
        assert meta.get("best_wr", 0) > 15  # bien meilleur que l'ancienne IA (15 % mesures)


def test_mega_is_forced_when_available():
    b = fake_battle(mon("garchomp"), mon("heatran"), ["earthquake", "dragonclaw"], [mon("rotomwash")], can_tera=False)
    b.can_mega_evolve = True
    mask = F.action_mask(b)
    assert not mask[0:2].any() and mask[4:6].all() and mask[8]


def test_teampreview_picks_three_of_six():
    from ai.teampreview import choose_team
    team = [mon(s) for s in ("garchomp", "heatran", "rotomwash", "corviknight", "primarina", "gholdengo")]
    b = SimpleNamespace(team={f"p1: {m.species}": m for m in team},
                        teampreview_opponent_team=[mon("dragonite"), mon("kingambit"), mon("hippowdon")],
                        max_team_size=3)
    order = choose_team(b).split()[1]
    assert sorted(order) == list("123456")
    assert sum(1 for m in team if getattr(m, "_selected_in_teampreview", False)) == 3


def test_bss_team_pool_is_available():
    from ai.teams import pool_for
    assert pool_for("gen9randombattle") is None
    team = pool_for("gen9championsbssregmd").yield_team()
    assert team.count("]") == 5
