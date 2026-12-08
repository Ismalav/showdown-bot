"""Tests du serveur Flask (aucun reseau, aucun combat reel)."""

import json
import sys
from pathlib import Path

import pytest

RUNTIME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RUNTIME))

import server  # noqa: E402


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    """Serveur isole : fichiers de donnees dans un dossier temporaire."""
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(server, "MODELS_DIR", models)
    monkeypatch.setattr(server, "STATS_FILE", tmp_path / "stats.json")
    monkeypatch.setattr(server, "BOT_STATS_FILE", tmp_path / "bot_stats.json")
    monkeypatch.setattr(server, "TEAMS_FILE", tmp_path / "teams.json")
    monkeypatch.setattr(server, "STOP_TRAINING_FILE", tmp_path / "stop_training.flag")
    monkeypatch.setattr(server, "GLOBAL_STATS", server.empty_stats())
    server._CHECKPOINT_CACHE.update({"key": None, "value": []})
    server.app.config["TESTING"] = True
    return server


@pytest.fixture()
def client(srv):
    return srv.app.test_client()


# ── LogBuffer ────────────────────────────────────────────────

def test_logbuffer_keeps_streaming_after_capacity():
    buf = server.LogBuffer(5)
    for i in range(3):
        buf.append(f"l{i}")
    lines, total = buf.since(0)
    assert lines == ["l0", "l1", "l2"] and total == 3

    for i in range(3, 12):
        buf.append(f"l{i}")
    # Le client avait lu jusqu'a 3 : il doit recevoir les nouvelles lignes encore en memoire.
    lines, total = buf.since(3)
    assert total == 12
    assert lines == ["l7", "l8", "l9", "l10", "l11"]
    # Rien de nouveau.
    assert buf.since(12) == ([], 12)
    buf.append("l12")
    assert buf.since(12) == (["l12"], 13)


def test_logbuffer_resets_for_stale_client():
    buf = server.LogBuffer(10)
    buf.append("a")
    lines, total = buf.since(500)
    assert lines == ["a"] and total == 1


# ── Stats ────────────────────────────────────────────────────

def test_reset_stats_does_not_share_state(client, srv):
    srv.GLOBAL_STATS["sessions"].append({"battles": 1})
    assert client.post("/api/reset_stats").get_json() == {"ok": True}
    srv.GLOBAL_STATS["sessions"].append({"battles": 2})
    assert server.EMPTY_STATS["sessions"] == []


def test_normalize_stats_fills_missing_fields():
    stats = server.normalize_stats({"sessions": [{"battles": 10, "wr": 50}]})
    assert stats["total_battles"] == 10
    assert stats["total_wins"] == 5
    assert stats["sessions"][0]["level"] == server.compute_level(1, 50, 10)


def test_parse_train_line_updates_state():
    t = server.STATE["training"]
    t.update({"phase": 2, "log_lines": server.LogBuffer(10)})
    server.parse_train_line("[    40/500] WIN  | WR:  52.5% | WR100:  60.0% | Lvl: 32/100 | vs vs MaxBasePo | 1200 c/h")
    assert t["battles"] == 40
    assert t["wr_total"] == 52.5
    assert t["wr_recent"] == 60.0
    assert t["speed"] == 1200
    assert t["wins"] == 21
    server.parse_train_line("*** PHASE 3 -> 70% MaxBase + 30% Heuristique ! ***")
    assert t["phase"] == 3


# ── Checkpoints ──────────────────────────────────────────────

def test_checkpoint_listing_and_selection(srv, tmp_path):
    (srv.MODELS_DIR / "iaasuka_v2_local_500combats_42.0wr.pt").write_bytes(b"x")
    (srv.MODELS_DIR / "iaasuka_v2_local_FINAL.pt").write_bytes(b"x")
    cps = srv.get_checkpoints()
    names = {c["name"] for c in cps}
    assert names == {"iaasuka_v2_local_500combats_42.0wr.pt", "iaasuka_v2_local_FINAL.pt"}
    final = next(c for c in cps if c["is_final"])
    assert final["is_auto"] and final["wr"] == 42.0  # herite du checkpoint de la meme famille
    assert srv.resolve_checkpoint("auto")["name"] == "iaasuka_v2_local_FINAL.pt"

    # Un fichier hors du dossier models est refuse.
    outside = tmp_path / "evil.pt"
    outside.write_bytes(b"x")
    assert srv.resolve_checkpoint(str(outside)) is None


def test_checkpoint_cache_sees_new_files(srv):
    assert srv.get_checkpoints() == []
    (srv.MODELS_DIR / "a_10combats_10.0wr.pt").write_bytes(b"x")
    assert len(srv.get_checkpoints()) == 1


# ── Teams ────────────────────────────────────────────────────

TEAM = "Pikachu @ Light Ball\nAbility: Static\n- Thunderbolt"


def test_team_crud(client):
    r = client.post("/api/teams", json={"format": "gen9ou", "team": TEAM, "name": "Ma team"})
    body = r.get_json()
    assert r.status_code == 200 and body["key"] == "ou"
    team_id = body["team_id"]

    r = client.post("/api/teams", json={"format": "gen9ou", "team": TEAM + "\n- Surf", "name": "Autre"})
    other_id = r.get_json()["team_id"]
    assert other_id != team_id

    assert client.post("/api/teams/default", json={"format": "gen9ou", "team_id": other_id}).status_code == 200
    data = client.get("/api/teams").get_json()
    assert data["formats"]["ou"]["default"] == other_id
    assert data["flat"]["ou"].endswith("- Surf")

    assert client.delete("/api/teams", json={"format": "gen9ou", "team_id": other_id}).status_code == 200
    data = client.get("/api/teams").get_json()
    assert data["formats"]["ou"]["default"] == team_id
    assert client.delete("/api/teams", json={"format": "gen9ou", "team_id": "nope"}).status_code == 404


def test_legacy_team_file_is_migrated(srv):
    srv.TEAMS_FILE.write_text(json.dumps({"gen9ou": TEAM}), encoding="utf-8")
    store = srv.load_team_store()
    assert store["formats"]["ou"]["default"] == "default"


# ── Endpoints ────────────────────────────────────────────────

def test_status_and_logs(client, srv):
    srv.STATE["training"]["log_lines"] = server.LogBuffer(3)
    for i in range(5):
        srv.STATE["training"]["log_lines"].append(f"x{i}")
    body = client.get("/api/logs?since=0").get_json()
    assert body == {"lines": ["x2", "x3", "x4"], "total": 5}
    status = client.get("/api/status").get_json()
    assert status["training"] is False and "checkpoints" in status


def test_stop_training_when_idle(client):
    assert client.post("/api/stop_training").status_code == 400


def test_start_training_rejects_bad_input(client, srv):
    srv.STATE["training"]["running"] = False
    srv.STATE["online"]["running"] = False
    assert client.post("/api/start_training", json={"battles": "abc"}).status_code == 400
    assert client.post("/api/start_training", json={"format": "gen9ou; rm -rf"}).status_code == 400


def test_online_requires_team_for_team_formats(client, srv):
    srv.STATE["online"]["running"] = False
    r = client.post("/api/start_online", json={"format": "gen9ou"})
    assert r.status_code == 400
    assert "team" in r.get_json()["error"]


def test_online_without_model(client, srv):
    srv.STATE["online"]["running"] = False
    r = client.post("/api/start_online", json={"format": "gen9randombattle"})
    assert r.status_code == 400
    assert "modele" in r.get_json()["error"]


def test_online_password_never_written_to_disk(client, srv, monkeypatch):
    (srv.MODELS_DIR / "iaasuka_v2_local_FINAL.pt").write_bytes(b"x")
    captured = {}

    class FakeProc:
        pid = 1234
        stdout = iter(())

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def fake_popen(args, extra_env=None):
        captured["args"] = args
        captured["env"] = extra_env
        return FakeProc()

    monkeypatch.setattr(srv, "popen_python", fake_popen)
    monkeypatch.setattr(srv.threading, "Thread", lambda target, daemon, **kw: type("T", (), {"start": lambda self: None})())
    srv.STATE["online"]["running"] = False
    r = client.post("/api/start_online", json={
        "format": "gen9randombattle", "username": "Bot", "password": "s3cret", "n_battles": 2,
    })
    assert r.status_code == 200, r.get_json()
    assert captured["args"][0].endswith("online_runner.py")
    assert captured["env"]["IAASUKA_SHOWDOWN_PASSWORD"] == "s3cret"
    cfg = json.loads(captured["env"]["IAASUKA_ONLINE_CONFIG"])
    assert "password" not in cfg and cfg["n_battles"] == 2
    for f in RUNTIME.glob("*.py"):
        assert "s3cret" not in f.read_text(encoding="utf-8")
    srv.STATE["online"]["running"] = False
    srv.STATE["online"]["process"] = None


def test_v3_brain_is_default_and_shows_eval_level(srv):
    (srv.MODELS_DIR / "iaasuka_v2_local_FINAL.pt").write_bytes(b"x")
    (srv.MODELS_DIR / "iaasuka_v3_best.pt").write_bytes(b"x")
    (srv.MODELS_DIR / "iaasuka_v3_best.pt.json").write_text(
        json.dumps({"arch": "iaasuka-v3", "best_wr": 57.5, "battles": 4000}), encoding="utf-8")
    auto = srv.resolve_checkpoint("auto")
    assert auto["name"] == "iaasuka_v3_best.pt"
    assert auto["wr"] == 57.5 and auto["level"] == 58 and auto["is_v3"]


def test_training_uses_v3_trainer(client, srv, monkeypatch):
    captured = {}

    class FakeProc:
        pid = 1
        stdout = iter(())

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(srv, "popen_python", lambda args, extra_env=None: captured.setdefault("args", args) and FakeProc())
    monkeypatch.setattr(srv.threading, "Thread", lambda target, daemon, **kw: type("T", (), {"start": lambda self: None})())
    srv.STATE["training"]["running"] = False
    srv.STATE["online"]["running"] = False
    r = client.post("/api/start_training", json={"battles": 100, "checkpoint": 10})
    assert r.status_code == 200
    assert captured["args"][0].endswith("train_v3.py")
    assert captured["args"][captured["args"].index("--checkpoint") + 1] == "2500"
    srv.STATE["training"]["running"] = False


# ── Interface v2 : duel, reset, courbe ───────────────────────

def test_duel_mode_is_passed_to_runner(client, srv, monkeypatch):
    (srv.MODELS_DIR / "iaasuka_v2_local_FINAL.pt").write_bytes(b"x")
    captured = {}

    class FakeProc:
        pid = 1
        stdout = iter(())

        def poll(self):
            return 0

    monkeypatch.setattr(srv, "popen_python", lambda args, extra_env=None: captured.update(env=extra_env) or FakeProc())
    monkeypatch.setattr(srv.threading, "Thread", lambda target, daemon, **kw: type("T", (), {"start": lambda self: None})())
    srv.STATE["online"]["running"] = False
    assert client.post("/api/start_online", json={"format": "gen9randombattle", "mode": "duel", "opponent": ""}).status_code == 400
    assert client.post("/api/start_online", json={"format": "gen9randombattle", "mode": "duel", "opponent": "bad|name"}).status_code == 400
    r = client.post("/api/start_online", json={"format": "gen9randombattle", "mode": "duel", "opponent": "Some Player"})
    assert r.status_code == 200
    cfg = json.loads(captured["env"]["IAASUKA_ONLINE_CONFIG"])
    assert cfg["mode"] == "duel" and cfg["opponent"] == "Some Player"
    srv.STATE["online"]["running"] = False
    srv.STATE["online"]["process"] = None


def test_reset_stats_also_clears_online_sessions(client, srv):
    srv.BOT_STATS_FILE.write_text(json.dumps({"sessions": [{"battles": 5, "wins": 3, "source": "online_runner_v2"}]}), encoding="utf-8")
    assert client.get("/api/online/stats").get_json()["total_battles"] == 5
    client.post("/api/reset_stats")
    assert client.get("/api/online/stats").get_json()["total_battles"] == 0


def test_training_history_points_and_evals(client, srv):
    t = srv.STATE["training"]
    t.update({"history": [], "evals": [], "target": 0, "log_lines": server.LogBuffer(10)})
    for n in (1, 50, 100, 150, 200, 260):
        server.parse_train_line(f"[ {n:5d}/1000] WIN  | WR:  50.0% | WR100:  {40 + n / 100:.1f}% | Lvl: 45/100 | vs X | 100 c/h")
    server.parse_train_line("  Checkpoint -> iaasuka_v3_best.pt | Niveau: 52/100 | Eval vs Heuristique: 52.0% (nouveau record)")
    server.parse_train_line("  Checkpoint -> iaasuka_v3_latest.pt | Niveau: 52/100 | Eval vs Heuristique: 52.0% (record: 52.0%)")
    body = client.get("/api/train/history").get_json()
    assert [p[0] for p in body["points"]] == [100, 200]
    assert body["evals"] == [[260, 52.0]]
    assert body["target"] == 1000
