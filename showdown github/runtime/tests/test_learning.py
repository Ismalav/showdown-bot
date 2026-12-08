"""Tests du reseau et de l'apprentissage (sans serveur Showdown)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import torch

RUNTIME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RUNTIME))

import train_local as tl  # noqa: E402


def make_policy():
    torch.manual_seed(0)
    return tl.PolicyNet(tl.OBS_SIZE, 10, tl.CONFIG["net_arch"])


def test_existing_brains_load():
    for name in ("iaasuka_v2_local_FINAL.pt", "iaasuka_online_FINAL.pt"):
        path = RUNTIME / "models" / name
        if path.exists():
            p = make_policy()
            p.load_state_dict(torch.load(path, map_location="cpu", weights_only=True))


def test_get_action_respects_bias():
    p = make_policy()
    obs = np.zeros(tl.OBS_SIZE, dtype=np.float32)
    bias = [-1e9] * 10
    bias[3] = 0.0
    for _ in range(20):
        action, prob, _ = p.get_action(obs, action_bias=bias)
        assert action == 3 and prob > 0.99


def test_update_policy_changes_weights():
    p = make_policy()
    opt = torch.optim.Adam(p.parameters(), lr=1e-2)
    before = [t.detach().clone() for t in p.parameters()]
    rng = np.random.default_rng(0)
    traj = [(rng.random(tl.OBS_SIZE).astype(np.float32), int(rng.integers(0, 10)), float(r), False)
            for r in (0.5, -0.2, 1.0, 0.0)]
    traj[-1] = (*traj[-1][:3], True)
    loss = tl.update_policy(p, opt, traj)
    assert np.isfinite(loss)
    assert any(not torch.equal(a, b) for a, b in zip(before, p.parameters()))
    assert tl.update_policy(p, opt, []) == 0.0


def fake_player():
    player = SimpleNamespace(trajectory=[], _prev_opp_ko=0, _prev_ally_ko=0)
    player.finalize_trajectory = tl.RLPlayer.finalize_trajectory.__get__(player)
    return player


def mon(fainted):
    return SimpleNamespace(fainted=fainted)


def test_finalize_trajectory_adds_win_reward():
    player = fake_player()
    obs = np.zeros(tl.OBS_SIZE, dtype=np.float32)
    player.trajectory = [(obs, 0, 1.0, False), (obs, 1, 0.5, False)]
    battle = SimpleNamespace(
        finished=True, won=True,
        opponent_team={"a": mon(True), "b": mon(True)},
        team={"x": mon(False)},
    )
    player.finalize_trajectory(battle)
    _, _, reward, done = player.trajectory[-1]
    assert done is True
    assert reward == 0.5 + 2 * 2.0 + 15.0
    # Idempotent : un deuxieme appel ne rajoute rien.
    player.finalize_trajectory(battle)
    assert player.trajectory[-1][2] == reward


def test_finalize_trajectory_loss_and_noop_cases():
    player = fake_player()
    obs = np.zeros(tl.OBS_SIZE, dtype=np.float32)
    player.trajectory = [(obs, 0, 0.0, False)]
    lost = SimpleNamespace(finished=True, won=False, opponent_team={}, team={"x": mon(True)})
    player.finalize_trajectory(lost)
    assert player.trajectory[-1][2] == -1.5 - 15.0

    empty = fake_player()
    empty.finalize_trajectory(lost)  # pas de trajectoire : rien a faire
    assert empty.trajectory == []


def test_stop_file_is_consumed(tmp_path, monkeypatch):
    stop = tmp_path / "stop.flag"
    monkeypatch.setitem(tl.CONFIG, "stop_file", stop)
    assert tl._stop_requested() is False
    stop.write_text("stop")
    assert tl._stop_requested() is True
    assert not stop.exists()


def test_bot_stats_legacy_file_is_completed(tmp_path, monkeypatch):
    f = tmp_path / "bot_stats.json"
    f.write_text('{"sessions": [{"battles": 3}]}', encoding="utf-8")
    monkeypatch.setitem(tl.CONFIG, "stats_file", f)
    stats = tl._load_bot_stats()
    assert stats["sessions"] == [{"battles": 3}]
    assert stats["by_opponent"]["heuristic"] == {"battles": 0, "wins": 0}
    stats["total_battles"] += 1
    tl._save_bot_stats(stats)
    assert tl._load_bot_stats()["total_battles"] == 1
