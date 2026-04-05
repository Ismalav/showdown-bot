"""
IAASUKA MONSTER - Serveur Flask API
"""

import asyncio, json, os, re, signal, subprocess, sys, threading, time
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

BASE_DIR   = Path(__file__).parent
MODELS_DIR = BASE_DIR / "models"
STATS_FILE = BASE_DIR / "stats.json"
BOT_STATS_FILE = BASE_DIR / "bot_stats.json"
TEAMS_FILE = BASE_DIR / "teams.json"
MODELS_DIR.mkdir(exist_ok=True)
CHECKPOINT_RE = re.compile(r"_(?P<battles>\d+)combats_(?P<wr>\d+(?:\.\d+)?)wr\.pt$", re.IGNORECASE)

PHASE_NAMES = {
    1: "Random 100%",
    2: "MaxBasePower 100%",
    3: "70% MaxBase + 30% Heuristique",
    4: "40% MaxBase + 60% Heuristique",
    5: "Heuristique 100%",
}

def resolve_python_executable():
    configured = str(os.environ.get("PYTHON_CMD", "") or "").strip()
    candidates = []
    if configured:
        configured_path = Path(configured)
        if not configured_path.is_absolute():
            configured_path = (BASE_DIR.parent / configured_path).resolve()
        candidates.append(configured_path)

    if os.name == "nt":
        candidates.extend([
            BASE_DIR / ".venv" / "Scripts" / "python.exe",
            BASE_DIR.parent / ".venv" / "Scripts" / "python.exe",
            BASE_DIR.parent.parent / ".venv" / "Scripts" / "python.exe",
            BASE_DIR.parent / "iaasuka-env" / "Scripts" / "python.exe",
            BASE_DIR.parent.parent / "iaasuka-env" / "Scripts" / "python.exe",
        ])

    candidates.extend([
        BASE_DIR / ".venv" / "bin" / "python",
        BASE_DIR.parent / ".venv" / "bin" / "python",
        BASE_DIR.parent.parent / ".venv" / "bin" / "python",
        BASE_DIR.parent / "iaasuka-env" / "bin" / "python",
        BASE_DIR.parent.parent / "iaasuka-env" / "bin" / "python",
        Path(sys.executable),
    ])

    for candidate in candidates:
        try:
            c = Path(candidate)
            if not c.exists():
                continue
            if os.name == "nt" and c.suffix.lower() != ".exe":
                continue
            return str(c)
        except Exception:
            continue

    return sys.executable

STATE = {
    "training": {
        "running": False, "process": None, "pid": None, "start_time": None,
        "battles": 0, "wins": 0, "phase": 1, "phase_name": "Random 100%",
        "wr_total": 0.0, "wr_recent": 0.0, "speed": 0, "level": 0,
        "last_result": "", "checkpoint": "", "session_recorded": False,
        "log_lines": deque(maxlen=500),
    },
    "online": {
        "running": False, "process": None, "battles": 0, "wins": 0,
        "wr": 0.0, "log_lines": deque(maxlen=200),
        "model_path": None, "model_name": None, "model_wr": None, "model_level": 0,
        "stop_after_battle": False, "current_battle_room": None,
    },
    "eval": {
        "running": False, "process": None, "battles": 0, "wins": 0,
        "wr": 0.0, "log_lines": deque(maxlen=200),
    }
}

EMPTY_STATS = {
    "total_battles": 0,
    "total_wins": 0,
    "total_losses": 0,
    "total_bot_ff": 0,
    "total_opponent_ff": 0,
    "best_wr": 0.0,
    "best_phase": 1,
    "sessions": [],
}

def compute_level(phase, wr_recent, battles):
    base  = (max(1, min(5, phase)) - 1) * 20
    bonus = min(wr_recent / 100.0 * 20, 20)
    exp   = min(battles / 50000 * 1, 1)
    return round(min(base + bonus + exp, 99))

def normalize_stat_session(session):
    if not isinstance(session, dict):
        return None
    battles = int(session.get("battles", 0) or 0)
    wr = float(session.get("wr", session.get("winrate", 0.0)) or 0.0)
    phase = int(session.get("phase", 1) or 1)
    wins = session.get("wins")
    if wins is None:
        wins = round(battles * wr / 100) if battles > 0 else 0
    level = session.get("level")
    if level is None:
        level = compute_level(phase, wr, battles)
    losses = session.get("losses")
    if losses is None:
        bot_ff = int(session.get("bot_ff", 0) or 0)
        opponent_ff = int(session.get("opponent_ff", 0) or 0)
        losses = battles - int(wins or 0) - bot_ff - opponent_ff
    bot_ff = int(session.get("bot_ff", 0) or 0)
    opponent_ff = int(session.get("opponent_ff", 0) or 0)
    return {
        "date": str(session.get("date", "")),
        "battles": battles,
        "wins": int(wins or 0),
        "losses": int(losses or 0),
        "bot_ff": bot_ff,
        "opponent_ff": opponent_ff,
        "wr": round(wr, 1),
        "phase": max(1, min(5, phase)),
        "level": int(level or 0),
    }

def normalize_stats(raw):
    if not isinstance(raw, dict):
        return dict(EMPTY_STATS)
    sessions = [s for s in (normalize_stat_session(item) for item in raw.get("sessions", [])) if s]
    total_battles = raw.get("total_battles")
    if total_battles is None:
        total_battles = sum(s["battles"] for s in sessions)
    total_wins = raw.get("total_wins")
    if total_wins is None:
        total_wins = sum(s["wins"] for s in sessions)
    total_losses = raw.get("total_losses")
    if total_losses is None:
        total_losses = sum(s["losses"] for s in sessions)
    total_bot_ff = raw.get("total_bot_ff")
    if total_bot_ff is None:
        total_bot_ff = sum(s["bot_ff"] for s in sessions)
    total_opponent_ff = raw.get("total_opponent_ff")
    if total_opponent_ff is None:
        total_opponent_ff = sum(s["opponent_ff"] for s in sessions)
    best_wr = raw.get("best_wr")
    if best_wr is None:
        best_wr = raw.get("best_winrate", 0.0)
    best_phase = raw.get("best_phase")
    if best_phase is None:
        best_phase = max([1, *[s["phase"] for s in sessions]])
    return {
        "total_battles": int(total_battles or 0),
        "total_wins": int(total_wins or 0),
        "total_losses": int(total_losses or 0),
        "total_bot_ff": int(total_bot_ff or 0),
        "total_opponent_ff": int(total_opponent_ff or 0),
        "best_wr": round(float(best_wr or 0.0), 1),
        "best_phase": max(1, min(5, int(best_phase or 1))),
        "sessions": sessions[-20:],
    }

def load_stats():
    if STATS_FILE.exists():
        try: return normalize_stats(json.loads(STATS_FILE.read_text(encoding='utf-8')))
        except: pass
    return dict(EMPTY_STATS)

def save_stats(s): STATS_FILE.write_text(json.dumps(normalize_stats(s), indent=2), encoding='utf-8')

GLOBAL_STATS = load_stats()

def estimate_bot_level(wr):
    try: return max(0, min(100, round(float(wr))))
    except (TypeError, ValueError): return 0

def load_bot_stats():
    if BOT_STATS_FILE.exists():
        try: return json.loads(BOT_STATS_FILE.read_text(encoding='utf-8'))
        except: pass
    return {"sessions": []}

def team_key_for_format(fmt):
    fmt = (fmt or "").strip().lower()
    if not fmt: return ""
    key = re.sub(r"^gen\d+", "", fmt)
    return key or fmt

def _new_team_store():
    return {"formats": {}}

def _slugify_team_id(value):
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return slug or "team"

def _unique_team_id(base_id, existing_ids):
    candidate = _slugify_team_id(base_id)
    if candidate not in existing_ids:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in existing_ids:
        suffix += 1
    return f"{candidate}-{suffix}"

def _normalize_team_store(raw):
    store = _new_team_store()
    if not isinstance(raw, dict):
        return store

    formats_source = raw.get("formats") if isinstance(raw.get("formats"), dict) else raw
    if not isinstance(formats_source, dict):
        return store

    for raw_format, raw_value in formats_source.items():
        format_key = team_key_for_format(raw_format)
        if not format_key:
            continue

        format_store = {"default": "", "teams": {}}

        if isinstance(raw_value, str):
            team_text = raw_value.strip()
            if not team_text:
                continue
            format_store["teams"]["default"] = {
                "name": f"Preset {format_key.upper()}",
                "team": team_text,
                "updated_at": datetime.utcnow().isoformat(),
            }
            format_store["default"] = "default"
            store["formats"][format_key] = format_store
            continue

        if not isinstance(raw_value, dict):
            continue

        raw_teams = raw_value.get("teams", {})
        raw_default = str(raw_value.get("default", "") or "").strip()
        id_map = {}
        normalized_teams = {}

        if isinstance(raw_teams, list):
            raw_items = []
            for index, item in enumerate(raw_teams, start=1):
                if isinstance(item, dict):
                    raw_items.append((str(item.get("id", "") or f"team-{index}"), item))
        elif isinstance(raw_teams, dict):
            raw_items = list(raw_teams.items())
        else:
            raw_items = []

        for raw_team_id, raw_team in raw_items:
            if isinstance(raw_team, str):
                team_text = raw_team.strip()
                team_name = str(raw_team_id or "Team").strip() or "Team"
                updated_at = ""
            elif isinstance(raw_team, dict):
                team_text = str(raw_team.get("team", "") or "").strip()
                team_name = str(raw_team.get("name", "") or raw_team_id or "Team").strip() or "Team"
                updated_at = str(raw_team.get("updated_at", "") or "")
            else:
                continue

            if not team_text:
                continue

            normalized_id = _unique_team_id(raw_team_id or team_name, normalized_teams.keys())
            id_map[str(raw_team_id)] = normalized_id
            normalized_teams[normalized_id] = {
                "name": team_name,
                "team": team_text,
                "updated_at": updated_at or datetime.utcnow().isoformat(),
            }

        if not normalized_teams:
            direct_team = str(raw_value.get("team", "") or "").strip()
            if not direct_team:
                continue
            normalized_teams["default"] = {
                "name": str(raw_value.get("name", "") or f"Preset {format_key.upper()}").strip(),
                "team": direct_team,
                "updated_at": str(raw_value.get("updated_at", "") or datetime.utcnow().isoformat()),
            }
            raw_default = raw_default or "default"

        format_store["teams"] = normalized_teams
        format_store["default"] = id_map.get(raw_default, raw_default if raw_default in normalized_teams else next(iter(normalized_teams), ""))
        if format_store["default"]:
            store["formats"][format_key] = format_store

    return store

def load_team_store():
    if TEAMS_FILE.exists():
        try:
            raw = json.loads(TEAMS_FILE.read_text(encoding='utf-8'))
            return _normalize_team_store(raw)
        except:
            pass
    return _new_team_store()

def save_team_store(store):
    TEAMS_FILE.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding='utf-8')

def export_team_store(store):
    payload = {"formats": {}, "flat": {}}
    for format_key, format_data in sorted((store.get("formats") or {}).items()):
        teams = []
        default_id = str(format_data.get("default", "") or "")
        for team_id, team_entry in sorted((format_data.get("teams") or {}).items(), key=lambda item: item[1].get("name", item[0]).lower()):
            teams.append({
                "id": team_id,
                "name": str(team_entry.get("name", "") or team_id),
                "team": str(team_entry.get("team", "") or ""),
                "updated_at": str(team_entry.get("updated_at", "") or ""),
                "is_default": team_id == default_id,
            })
        payload["formats"][format_key] = {"default": default_id, "teams": teams}
        default_team = (format_data.get("teams") or {}).get(default_id)
        if default_team and str(default_team.get("team", "") or "").strip():
            payload["flat"][format_key] = str(default_team.get("team", ""))
    return payload

def load_teams():
    return export_team_store(load_team_store()).get("flat", {})

def _get_or_create_format_bucket(store, format_key):
    formats = store.setdefault("formats", {})
    bucket = formats.get(format_key)
    if not isinstance(bucket, dict):
        bucket = {"default": "", "teams": {}}
        formats[format_key] = bucket
    bucket.setdefault("teams", {})
    bucket.setdefault("default", "")
    return bucket

def upsert_team(store, format_key, team_text, name="", team_id="", set_default=False):
    bucket = _get_or_create_format_bucket(store, format_key)
    teams = bucket["teams"]
    cleaned_team = str(team_text or "").strip()
    if not cleaned_team:
        return ""

    requested_id = str(team_id or "").strip()
    current_id = requested_id
    if not current_id:
        current_id = _unique_team_id(name or format_key, teams.keys())
    elif current_id not in teams:
        current_id = _unique_team_id(current_id, teams.keys())

    existing = teams.get(current_id, {})
    team_name = str(name or existing.get("name") or f"Preset {format_key.upper()}").strip() or f"Preset {format_key.upper()}"
    teams[current_id] = {
        "name": team_name,
        "team": cleaned_team,
        "updated_at": datetime.utcnow().isoformat(),
    }

    if set_default or not bucket.get("default"):
        bucket["default"] = current_id

    return current_id

def delete_team(store, format_key, team_id):
    bucket = (store.get("formats") or {}).get(format_key)
    if not bucket or team_id not in (bucket.get("teams") or {}):
        return False
    del bucket["teams"][team_id]
    if not bucket["teams"]:
        del store["formats"][format_key]
        return True
    if bucket.get("default") == team_id:
        bucket["default"] = next(iter(bucket["teams"]), "")
    return True

def set_default_team(store, format_key, team_id):
    bucket = (store.get("formats") or {}).get(format_key)
    if not bucket or team_id not in (bucket.get("teams") or {}):
        return False
    bucket["default"] = team_id
    return True

def save_teams(teams):
    store = _new_team_store()
    for format_key, team_text in (teams or {}).items():
        normalized_key = team_key_for_format(format_key)
        if normalized_key and str(team_text or "").strip():
            upsert_team(store, normalized_key, team_text, name=f"Preset {normalized_key.upper()}", team_id="default", set_default=True)
    save_team_store(store)

def format_requires_team(fmt):
    fmt = (fmt or "").lower()
    no_team_tokens = ("random", "battlefactory", "challengecup", "hackmonscup")
    return bool(fmt) and not any(token in fmt for token in no_team_tokens)

def parse_checkpoint_name(name):
    m = CHECKPOINT_RE.search(name)
    if not m: return {"battles": None, "wr": None}
    return {"battles": int(m.group("battles")), "wr": float(m.group("wr"))}

def checkpoint_info_from_path(path):
    p = Path(path)
    parsed = parse_checkpoint_name(p.name)
    wr = parsed["wr"]
    return {
        "name": p.name,
        "path": str(p),
        "size_kb": round(p.stat().st_size / 1024) if p.exists() else None,
        "modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if p.exists() else None,
        "battles": parsed["battles"],
        "wr": wr,
        "level": estimate_bot_level(wr),
        "level_source": "checkpoint_name" if wr is not None else None,
        "is_final": "FINAL" in p.name,
        "is_auto": False,
    }

def get_checkpoints():
    pts = [checkpoint_info_from_path(p) for p in sorted(MODELS_DIR.glob("*.pt"), key=lambda x: x.stat().st_mtime, reverse=True)]
    latest_session = (load_bot_stats().get("sessions") or [None])[-1]
    named_with_wr = [p for p in pts if p["wr"] is not None]
    global_fallback = named_with_wr[0] if named_with_wr else None
    if not global_fallback and latest_session:
        global_fallback = {"wr": latest_session.get("wr"), "battles": latest_session.get("battles")}
    for p in pts:
        if p["wr"] is None and p["is_final"]:
            family_prefix = p["name"].split("_FINAL", 1)[0]
            family_fallback = next((c for c in named_with_wr if c["name"].startswith(family_prefix)), None)
            fallback = family_fallback or global_fallback
            if not fallback: continue
            p["wr"] = fallback["wr"]
            p["battles"] = fallback["battles"]
            p["level"] = estimate_bot_level(p["wr"])
            p["level_source"] = "family_checkpoint" if family_fallback else "latest_checkpoint"
    auto_pick = next((p for p in pts if p["is_final"]), None) or (pts[0] if pts else None)
    if auto_pick:
        for p in pts: p["is_auto"] = p["path"] == auto_pick["path"]
    return pts

def resolve_checkpoint(checkpoint="auto", checkpoints=None):
    checkpoints = checkpoints or get_checkpoints()
    pts = [p for p in checkpoints if p["name"].endswith(".pt")]
    if not pts: return None
    if checkpoint == "auto" or not checkpoint:
        chosen = next((p for p in pts if p.get("is_auto")), None) or pts[0]
        return {**chosen, "selection": "auto"}
    chosen = next((p for p in pts if checkpoint in {p["path"], p["name"]}), None)
    if chosen: return {**chosen, "selection": "manual"}
    p = Path(checkpoint)
    if p.exists():
        return {**checkpoint_info_from_path(p), "selection": "manual"}
    return None

def current_brain_info(checkpoints=None):
    checkpoints = checkpoints or get_checkpoints()
    o = STATE["online"]
    t = STATE["training"]
    if o["running"] and o.get("model_name"):
        return {
            "name": o.get("model_name"),
            "path": o.get("model_path"),
            "wr": o.get("model_wr"),
            "level": o.get("model_level", 0),
            "source": "online",
            "selection": "manual",
        }
    if t["running"]:
        checkpoint_name = t.get("checkpoint")
        checkpoint_path = next((c["path"] for c in checkpoints if c["name"] == checkpoint_name), None)
        wr = round(t["wr_total"] or t["wr_recent"], 1)
        return {
            "name": checkpoint_name or "Cerveau en entrainement",
            "path": checkpoint_path,
            "wr": wr,
            "level": estimate_bot_level(wr),
            "source": "training",
            "selection": "training",
        }
    return None

def parse_train_line(line):
    t = STATE["training"]
    line = line.strip()
    if not line: return
    t["log_lines"].append(line)
    if line.startswith("[") and "|" in line:
        try:
            parts = line.split("|")
            t["battles"] = int(parts[0].strip().strip("[]").split("/")[0].strip())
            t["last_result"] = "WIN" if "WIN" in parts[0] else "LOSE"
            for p in parts:
                if "WR:" in p and "WR100" not in p: t["wr_total"]  = float(p.split(":")[1].strip().replace("%",""))
                if "WR100:" in p:                    t["wr_recent"] = float(p.split(":")[1].strip().replace("%",""))
                if "c/h" in p:
                    try: t["speed"] = int(float(p.strip().replace("c/h","").strip()))
                    except: pass
            t["wins"]  = round(t["battles"] * t["wr_total"] / 100)
            t["level"] = compute_level(t["phase"], t["wr_recent"], t["battles"])
        except: pass
    if "*** PHASE" in line:
        try:
            ph = int(line.split("PHASE")[1].split("->")[0].strip())
            t["phase"] = ph; t["phase_name"] = PHASE_NAMES.get(ph, "")
        except: pass
    if "Checkpoint ->" in line:
        try: t["checkpoint"] = line.split("Checkpoint ->", 1)[1].split("|", 1)[0].strip()
        except: pass
    if line.startswith("Cerveau charge :"):
        try: t["checkpoint"] = line.split(":", 1)[1].strip()
        except: pass

def record_session():
    t = STATE["training"]
    if t["session_recorded"] or t["battles"] <= 0: return
    wr = round(t["wr_total"], 1)
    losses = t["battles"] - t["wins"] - t.get("bot_ff", 0) - t.get("opponent_ff", 0)
    GLOBAL_STATS["total_battles"] += t["battles"]
    GLOBAL_STATS["total_wins"]    += t["wins"]
    GLOBAL_STATS["total_losses"] = GLOBAL_STATS.get("total_losses", 0) + losses
    GLOBAL_STATS["total_bot_ff"] = GLOBAL_STATS.get("total_bot_ff", 0) + t.get("bot_ff", 0)
    GLOBAL_STATS["total_opponent_ff"] = GLOBAL_STATS.get("total_opponent_ff", 0) + t.get("opponent_ff", 0)
    if wr > GLOBAL_STATS["best_wr"]:       GLOBAL_STATS["best_wr"]    = wr
    if t["phase"] > GLOBAL_STATS["best_phase"]: GLOBAL_STATS["best_phase"] = t["phase"]
    GLOBAL_STATS["sessions"].append({"date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "battles": t["battles"], "wins": t["wins"], "losses": losses, "bot_ff": t.get("bot_ff", 0), "opponent_ff": t.get("opponent_ff", 0), "wr": wr, "phase": t["phase"], "level": t["level"]})
    GLOBAL_STATS["sessions"] = GLOBAL_STATS["sessions"][-20:]
    t["session_recorded"] = True
    save_stats(GLOBAL_STATS)

def build_stats_payload():
    t = STATE["training"]
    base_stats = normalize_stats(GLOBAL_STATS)
    sessions = list(base_stats["sessions"])
    live_wr = round(t["wr_total"] or t["wr_recent"], 1)
    live_losses = t["battles"] - t["wins"] - t.get("bot_ff", 0) - t.get("opponent_ff", 0) if t["running"] else 0
    if t["running"] and t["battles"] > 0:
        sessions.append({
            "date": "En cours",
            "battles": t["battles"],
            "wins": t["wins"],
            "losses": live_losses,
            "bot_ff": t.get("bot_ff", 0),
            "opponent_ff": t.get("opponent_ff", 0),
            "wr": live_wr,
            "phase": t["phase"],
            "level": t["level"],
            "is_live": True,
        })
    total = base_stats["total_battles"] + (t["battles"] if t["running"] else 0)
    wins = base_stats["total_wins"] + (t["wins"] if t["running"] else 0)
    losses = base_stats["total_losses"] + live_losses
    bot_ff = base_stats["total_bot_ff"] + (t.get("bot_ff", 0) if t["running"] else 0)
    opponent_ff = base_stats["total_opponent_ff"] + (t.get("opponent_ff", 0) if t["running"] else 0)
    best_wr = max(base_stats["best_wr"], live_wr if t["running"] else 0.0)
    best_phase = max(base_stats["best_phase"], t["phase"] if t["running"] else 1)
    best_level = max([*(s.get("level", 0) for s in sessions), t["level"] if t["running"] else 0], default=0)
    return {
        "total_battles": total,
        "total_wins": wins,
        "total_losses": losses,
        "total_bot_ff": bot_ff,
        "total_opponent_ff": opponent_ff,
        "winrate": round(wins/total*100,1) if total else 0,
        "best_wr": round(best_wr, 1),
        "best_phase": best_phase,
        "best_phase_name": PHASE_NAMES.get(best_phase,""),
        "best_level": best_level,
        "current_level": t["level"],
        "current_phase": t["phase"],
        "current_phase_name": t["phase_name"],
        "sessions": sessions,
        "checkpoints": get_checkpoints(),
    }

def stream_train(proc):
    for line in iter(proc.stdout.readline, ""):
        if not line: break
        parse_train_line(line)
    STATE["training"]["running"] = False
    record_session()

# ══ TRAINING ══════════════════════════════════════════════════

@app.route("/api/train/start", methods=["POST"])
@app.route("/api/start_training", methods=["POST"])
def train_start():
    t = STATE["training"]
    if t["running"]: return jsonify({"error": "Deja en cours"}), 400
    data = request.json or {}
    t.update({"running": True, "battles": 0, "wins": 0, "wr_total": 0.0, "wr_recent": 0.0,
               "phase": 1, "phase_name": "Random 100%", "speed": 0, "level": 0,
               "last_result": "", "checkpoint": "", "session_recorded": False,
               "log_lines": deque(maxlen=500), "start_time": time.time()})
    python = resolve_python_executable()
    cmd = [python, str(BASE_DIR/"train_local.py"),
           "--battles",    str(data.get("battles", 50000)),
           "--checkpoint", str(data.get("checkpoint", 500)),
           "--format",     data.get("format", "gen9randombattle")]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, bufsize=1, cwd=str(BASE_DIR))
        t["process"] = proc; t["pid"] = proc.pid
        threading.Thread(target=stream_train, args=(proc,), daemon=True).start()
        return jsonify({"ok": True, "pid": proc.pid})
    except Exception as e:
        t["running"] = False; return jsonify({"error": str(e)}), 500

@app.route("/api/train/stop", methods=["POST"])
@app.route("/api/stop_training", methods=["POST"])
def train_stop():
    t = STATE["training"]
    if not t["running"]: return jsonify({"error": "Pas en cours"}), 400
    try:
        t["process"].send_signal(signal.SIGINT); time.sleep(2)
        if t["process"].poll() is None: t["process"].terminate()
        record_session(); t["running"] = False
        return jsonify({"ok": True})
    except Exception as e: return jsonify({"error": str(e)}), 500

@app.route("/api/train/status")
def train_status():
    t = STATE["training"]
    return jsonify({"running": t["running"], "battles": t["battles"], "wins": t["wins"],
                    "wr_total": t["wr_total"], "wr_recent": t["wr_recent"], "phase": t["phase"],
                    "phase_name": t["phase_name"], "speed": t["speed"], "level": t["level"],
                    "elapsed": int(time.time()-t["start_time"]) if t["start_time"] else 0})

@app.route("/api/train/logs")
@app.route("/api/logs")
def train_logs():
    since = int(request.args.get("since", 0))
    lines = list(STATE["training"]["log_lines"])
    return jsonify({"lines": lines[since:], "total": len(lines)})

# ══ ONLINE ════════════════════════════════════════════════════

@app.route("/api/start_online", methods=["POST"])
def online_start():
    o = STATE["online"]
    if o["running"]: return jsonify({"error": "Deja en ligne"}), 400
    data           = request.json or {}
    username       = str(data.get("username", "IAASUKA") or "IAASUKA").strip()
    password       = str(data.get("password", "") or "")
    fmt            = str(data.get("format", "gen9randombattle") or "gen9randombattle")
    team           = str(data.get("team", "") or "").strip()
    intro_message  = str(data.get("intro_message", "") or "").strip()
    try:
        n_battles = max(1, int(data.get("n_battles", 10)))
    except (TypeError, ValueError):
        return jsonify({"error": "Nombre de combats invalide"}), 400
    if not format_requires_team(fmt):
        team = ""
    elif not team:
        return jsonify({"error": "Ce format demande une team. Choisis une equipe ou colle une team Showdown."}), 400
    saved_team_key = None
    if team:
        saved_team_key = team_key_for_format(fmt)
        if saved_team_key:
            teams = load_teams()
            if teams.get(saved_team_key) != team:
                store = load_team_store()
                upsert_team(store, saved_team_key, team, team_id="default", name=f"Preset {saved_team_key.upper()}", set_default=True)
                save_team_store(store)
    checkpoint = data.get("checkpoint", "auto")
    model = resolve_checkpoint(checkpoint, get_checkpoints())
    if not model: return jsonify({"error": "Aucun modele .pt disponible"}), 400
    model_path = model["path"]
    python = resolve_python_executable()
    script = f"""
import asyncio, json, sys, time, torch
from pathlib import Path
import requests
sys.path.insert(0, {str(BASE_DIR)!r})
from train_local import RLPlayer, PolicyNet, OBS_SIZE, update_policy
from poke_env.ps_client.account_configuration import AccountConfiguration
from poke_env.ps_client.ps_client import PSClient
from poke_env.ps_client.server_configuration import ServerConfiguration
policy = PolicyNet({50}, 10, [256, 256, 128])
MODEL_PATH = Path({str(model_path)!r})
BASE_USERNAME = {username!r}
PASSWORD = {password!r}
FORMAT = {fmt!r}
TEAM = {team!r} or None
INTRO_MESSAGE = {intro_message!r}
N_BATTLES = {n_battles}
ONLINE_LR = 5e-5
ONLINE_RUN_ID = int(time.time())
ONLINE_FINAL_PATH = MODEL_PATH.parent / "iaasuka_online_FINAL.pt"
policy.load_state_dict(torch.load(MODEL_PATH, map_location='cpu'))
policy.eval()
optimizer = torch.optim.Adam(policy.parameters(), lr=ONLINE_LR)
server_cfg = ServerConfiguration('wss://sim3.psim.us/showdown/websocket', 'https://play.pokemonshowdown.com/action.php?')
account_cfg = AccountConfiguration(BASE_USERNAME, PASSWORD) if PASSWORD else AccountConfiguration.generate(BASE_USERNAME, rand=True)

def save_online_brain(total, wr):
    ckpt = MODEL_PATH.parent / f"iaasuka_online_{{ONLINE_RUN_ID}}_{{total}}combats_{{wr:.1f}}wr.pt"
    torch.save(policy.state_dict(), ckpt)
    torch.save(policy.state_dict(), ONLINE_FINAL_PATH)
    return ckpt

async def patched_log_in(self, split_message):
    if self.account_configuration.password:
        challstr = split_message[2] + "|" + split_message[3]
        try:
            response = requests.post(
                "https://play.pokemonshowdown.com/api/login",
                data={{
                    "name": self.account_configuration.username,
                    "pass": self.account_configuration.password,
                    "challstr": challstr,
                }},
                timeout=20,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(f"Impossible de contacter le login Showdown: {{exc}}") from exc
        self.logger.info("Sending authentication request")
        raw = response.text[1:] if response.text.startswith("]") else response.text
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            snippet = response.text[:240].replace("\\n", " ")
            raise RuntimeError(f"Reponse login Showdown invalide: {{snippet}}") from exc
        assertion = payload.get("assertion")
        if not assertion:
            message = payload.get("message") or payload.get("actionerror") or payload.get("error") or response.text[:240]
            print(f"Erreur d'authentification Showdown: {{message}}", flush=True)
            raise RuntimeError(message)
    else:
        self.logger.info("Bypassing authentication request")
        assertion = ""
    await self.send_message(f"/trn {{self.username}},0,{{assertion}}")
    await self.change_avatar(self._avatar)

PSClient.log_in = patched_log_in

async def play():
    player = RLPlayer(
        policy=policy,
        battle_format=FORMAT,
        server_configuration=server_cfg,
        account_configuration=account_cfg,
        log_level=20,
        team=TEAM,
        intro_message=INTRO_MESSAGE if INTRO_MESSAGE else None,
    )
    print(f'Connecte en tant que {{player.username}}', flush=True)
    print(f'Format: {{FORMAT}} | Cerveau: {{MODEL_PATH.name}}', flush=True)
    if TEAM:
        print('Equipe perso chargee', flush=True)
    print(f'Apprentissage online actif | lr={{ONLINE_LR}}', flush=True)
    print('En attente de matchs...', flush=True)

    # ── Moniteur de room en arriere-plan pour toute la session ──────────────
    _current_room  = None
    _monitor_stop  = False

    async def _room_monitor():
        nonlocal _current_room, _monitor_stop
        while not _monitor_stop:
            await asyncio.sleep(0.4)
            try:
                # Snapshot pour eviter les erreurs si le dict change pendant l'iteration.
                battle_items = list(player.battles.items())
                # Prendre la battle active (non finie) la plus recente.
                # Plus robuste que "new key", car certaines situations rapides
                # peuvent rater la fenetre de detection.
                active_rooms = [rid for rid, b in battle_items if not getattr(b, "finished", False)]
                active_room = active_rooms[-1] if active_rooms else None
                if active_room and active_room != _current_room:
                    _current_room = active_room
                    print(f'ROOM: {{active_room}}', flush=True)
                if _current_room and not active_room:
                    print('ROOM_END', flush=True)
                    _current_room = None
            except Exception:
                pass

    _monitor_task = asyncio.create_task(_room_monitor())

    try:
        for i in range(N_BATTLES):
            player.reset_trajectory()
            print(f'Recherche match {{i+1}}/{{N_BATTLES}}...', flush=True)
            _prev_finished = player.n_finished_battles
            _prev_won      = player.n_won_battles
            await player.ladder(1)
            await asyncio.sleep(0.5)
            total = player.n_finished_battles
            won   = player.n_won_battles
            # Fallback: si n_finished_battles n'a pas bouge (cas forfeit)
            if total == _prev_finished:
                _all_b = list(player.battles.values())
                _fin   = [b for b in _all_b if b.finished]
                total  = len(_fin)
                won    = len([b for b in _fin if b.won is True])
            wr = round(won/total*100,1) if total else 0
            if total <= _prev_finished:
                print('Aucun combat termine, apprentissage online ignore', flush=True)
                continue
            _last_battles = list(player.battles.values())
            result = 'WIN' if _last_battles and _last_battles[-1].finished and _last_battles[-1].won else 'LOSE'
            _is_ff  = len(player.trajectory) == 0
            _ff_tag = ''
            if _is_ff:
                _ff_tag = ' | FF: BOT' if result == 'LOSE' else ' | FF: OPP'
            print(f'Combat {{total}}: {{result}} | WR: {{wr}}% | WINS: {{won}}{{_ff_tag}}', flush=True)
            policy.train()
            loss = update_policy(policy, optimizer, player.trajectory)
            policy.eval()
            ckpt = save_online_brain(total, wr)
            print(f'Apprentissage online: loss={{loss:.4f}}', flush=True)
            print(f'Online checkpoint -> {{ckpt.name}} | Alias: {{ONLINE_FINAL_PATH.name}} | Niveau: {{round(wr)}}/100', flush=True)
            try:
                stop_flag = requests.get('http://localhost:50562/api/online/should_stop', timeout=2).json().get('stop')
                if stop_flag:
                    print("Arret demande par l'utilisateur", flush=True)
                    break
            except:
                pass
    finally:
        _monitor_stop = True
        _monitor_task.cancel()
        try: await _monitor_task
        except asyncio.CancelledError: pass

    print(f'Session terminee ! {{won}}W/{{total-won}}L ({{round(won/total*100,1) if total else 0}}%)', flush=True)

asyncio.run(play())
"""
    sp = BASE_DIR / "_online_runner.py"; sp.write_text(script, encoding='utf-8')
    try:
        proc = subprocess.Popen([python, str(sp)], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, bufsize=1)
        o.update({"running": True, "process": proc, "battles": 0, "wins": 0, "wr": 0.0,
              "log_lines": deque(maxlen=200), "model_path": model["path"],
              "model_name": model["name"], "model_wr": model.get("wr"),
              "model_level": model.get("level", 0), "bot_ff": 0, "opponent_ff": 0,
              "stop_after_battle": False, "current_battle_room": None})
        session_start_date = datetime.now().strftime("%Y-%m-%d %H:%M")

        def _save_online_session_stats():
            try:
                nb  = o["battles"]
                w   = o["wins"]
                wr  = o["wr"]
                lvl = o.get("model_level", 0)
                bot_stats = load_bot_stats()
                sessions  = bot_stats.get("sessions", [])
                # cherche la session en cours (même date de départ)
                existing = next((s for s in sessions if s.get("_run_date") == session_start_date), None)
                entry = {
                    "_run_date":  session_start_date,
                    "date":       session_start_date,
                    "battles":    nb,
                    "wins":       w,
                    "losses":     nb - w,
                    "bot_ff":     o.get("bot_ff", 0),
                    "opponent_ff":o.get("opponent_ff", 0),
                    "wr":         round(wr, 1),
                    "level":      lvl,
                    "source":     "online_runner_v2",
                }
                if existing:
                    existing.update(entry)
                else:
                    sessions.append(entry)
                bot_stats["sessions"] = sessions[-50:]
                BOT_STATS_FILE.write_text(json.dumps(bot_stats, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

        def stream():
            for line in iter(proc.stdout.readline, ""):
                if not line: break
                line = line.strip(); o["log_lines"].append(line)
                if "WR:" in line:
                    try:
                        parts = line.split("|")
                        nb = int(parts[0].split(":")[0].replace("Combat","").strip())
                        wr = float(next(p for p in parts if "WR:" in p).split(":")[1].replace("%","").strip())
                        wins_part = next((p for p in parts if "WINS:" in p), None)
                        if wins_part:
                            exact_wins = int(wins_part.split(":")[1].strip())
                        else:
                            exact_wins = round(nb*wr/100)
                        o["battles"]=nb; o["wins"]=exact_wins; o["wr"]=wr
                        if "FF: BOT" in line: o["bot_ff"] = o.get("bot_ff", 0) + 1
                        elif "FF: OPP" in line: o["opponent_ff"] = o.get("opponent_ff", 0) + 1
                        _save_online_session_stats()
                    except: pass
                if line.startswith("ROOM:"):
                    o["current_battle_room"] = line[5:].strip()
                if line.startswith("ROOM_END"):
                    o["current_battle_room"] = None
                if line.startswith("Recherche match"):
                    o["current_battle_room"] = None
                if line.startswith("Online checkpoint ->"):
                    try:
                        parts = [p.strip() for p in line.split("|")]
                        ckpt_name = parts[0].split("->", 1)[1].strip()
                        alias_name = parts[1].split(":", 1)[1].strip() if len(parts) > 1 and "Alias:" in parts[1] else ckpt_name
                        level = int(parts[2].split(":", 1)[1].replace("/100", "").strip()) if len(parts) > 2 and "Niveau:" in parts[2] else o.get("model_level", 0)
                        parsed = parse_checkpoint_name(ckpt_name)
                        o["model_name"] = alias_name
                        o["model_path"] = str(MODELS_DIR / alias_name)
                        o["model_wr"] = parsed.get("wr")
                        o["model_level"] = level
                    except: pass
            _save_online_session_stats()
            o["running"] = False
            o["current_battle_room"] = None
        threading.Thread(target=stream, daemon=True).start()
        return jsonify({"ok": True, "model": model["name"], "level": model.get("level", 0),
                        "wr": model.get("wr"), "saved_team_key": saved_team_key})
    except Exception as e:
        o["running"] = False; return jsonify({"error": str(e)}), 500

@app.route("/api/online/logs")
def online_logs():
    o = STATE["online"]
    since = int(request.args.get("since", 0))
    lines = list(o.get("log_lines", []))
    return jsonify({"lines": lines[since:], "total": len(lines), "running": o["running"]})

@app.route("/api/eval/logs")
def eval_logs():
    e = STATE["eval"]
    since = int(request.args.get("since", 0))
    lines = list(e.get("log_lines", []))
    return jsonify({"lines": lines[since:], "total": len(lines), "running": e["running"]})

@app.route("/api/stop_online", methods=["POST"])
def online_stop():
    o = STATE["online"]
    if o["process"]:
        try: o["process"].terminate()
        except: pass
    o["running"] = False
    o["process"] = None
    o["model_path"] = None
    o["model_name"] = None
    o["model_wr"] = None
    o["model_level"] = 0
    o["stop_after_battle"] = False
    return jsonify({"ok": True})

@app.route("/api/stop_online_after_battle", methods=["POST"])
def online_stop_after_battle():
    o = STATE["online"]
    if not o["running"]:
        return jsonify({"error": "Pas de session online active"}), 400
    o["stop_after_battle"] = True
    return jsonify({"ok": True})

@app.route("/api/online/current-battle")
def online_current_battle():
    o = STATE["online"]
    room = o.get("current_battle_room")
    return jsonify({
        "room": room,
        "url": f"https://play.pokemonshowdown.com/{room}" if room else None,
        "ws_url": "wss://sim3.psim.us/showdown/websocket",
        "running": o["running"],
    })

@app.route("/api/online/current-battle/debug")
def online_current_battle_debug():
    o = STATE["online"]
    logs = list(o.get("log_lines", []))
    return jsonify({
        "running": o.get("running", False),
        "current_battle_room": o.get("current_battle_room"),
        "stop_after_battle": o.get("stop_after_battle", False),
        "last_logs": logs[-20:],
    })

@app.route("/api/online/should_stop")
def online_should_stop():
    o = STATE["online"]
    return jsonify({"stop": o.get("stop_after_battle", False)})

@app.route("/api/online/status")
def online_status():
    o = STATE["online"]
    return jsonify({"running": o["running"], "battles": o["battles"],
                    "wins": o["wins"], "wr": o["wr"], "logs": list(o["log_lines"])[-20:]})

# ══ STATS ═════════════════════════════════════════════════════

@app.route("/api/online/stats")
def online_stats():
    """Retourne les stats du mode online depuis bot_stats.json"""
    bot_stats = load_bot_stats()
    raw_sessions = bot_stats.get("sessions", [])
    v2_sessions = [s for s in raw_sessions if s.get("source") == "online_runner_v2"]

    if v2_sessions:
        sessions = v2_sessions
        legacy_warning = None
    else:
        legacy_total = sum(int(s.get("battles", 0) or 0) for s in raw_sessions)
        legacy_suspicious = legacy_total > 10000 or any(int(s.get("battles", 0) or 0) > 2000 for s in raw_sessions)
        sessions = [] if legacy_suspicious else raw_sessions
        legacy_warning = "legacy_online_stats_ignored" if legacy_suspicious else None

    total_battles = sum(s.get("battles", 0) for s in sessions)
    total_wins = sum(s.get("wins", 0) for s in sessions)
    total_losses = sum(s.get("losses", 0) for s in sessions)
    total_bot_ff = sum(s.get("bot_ff", 0) for s in sessions)
    total_opponent_ff = sum(s.get("opponent_ff", 0) for s in sessions)
    best_wr = max([s.get("wr", 0.0) for s in sessions], default=0.0)
    best_level = max([s.get("level", 0) for s in sessions], default=0)
    
    # Formater les sessions pour l'affichage
    formatted_sessions = []
    for s in sessions[-20:]:
        formatted_sessions.append({
            "date": s.get("date", ""),
            "battles": s.get("battles", 0),
            "wins": s.get("wins", 0),
            "losses": s.get("losses", 0),
            "bot_ff": s.get("bot_ff", 0),
            "opponent_ff": s.get("opponent_ff", 0),
            "wr": s.get("wr", 0.0),
            "level": s.get("level", 0),
        })
    
    return jsonify({
        "total_battles": total_battles,
        "total_wins": total_wins,
        "total_losses": total_losses,
        "total_bot_ff": total_bot_ff,
        "total_opponent_ff": total_opponent_ff,
        "best_wr": round(best_wr, 1),
        "best_level": best_level,
        "winrate": round(total_wins / total_battles * 100, 1) if total_battles > 0 else 0.0,
        "legacy_warning": legacy_warning,
        "sessions": formatted_sessions,
    })

@app.route("/api/stats")
@app.route("/api/global_stats")
def get_stats():
    payload = build_stats_payload()
    payload["global"] = {
        "total_battles": payload["total_battles"],
        "total_wins": payload["total_wins"],
        "winrate": payload["winrate"],
        "best_wr": payload["best_wr"],
        "best_phase": payload["best_phase"],
        "best_phase_name": payload["best_phase_name"],
        "best_level": payload["best_level"],
    }
    return jsonify(payload)

@app.route("/maraiste.png")
@app.route("/favicon.ico")
def maraiste_icon():
    from flask import send_file

    return send_file(BASE_DIR / "maraiste.png", mimetype="image/png")

@app.route("/api/stats/reset", methods=["POST"])
@app.route("/api/reset_stats", methods=["POST"])
def reset_stats():
    global GLOBAL_STATS
    GLOBAL_STATS = dict(EMPTY_STATS)
    save_stats(GLOBAL_STATS)
    return jsonify({"ok": True})

@app.route("/api/checkpoints")
def checkpoints():
    return jsonify(get_checkpoints())

@app.route("/api/teams", methods=["GET", "POST", "DELETE"])
def teams():
    if request.method == "GET":
        return jsonify(export_team_store(load_team_store()))

    if request.method == "DELETE":
        data = request.json or {}
        fmt = str(data.get("format", "") or data.get("key", "") or "").strip()
        key = team_key_for_format(fmt)
        team_id = str(data.get("team_id", "") or "").strip()
        if not key or not team_id:
            return jsonify({"error": "Format ou team introuvable"}), 400
        store = load_team_store()
        if not delete_team(store, key, team_id):
            return jsonify({"error": "Team introuvable"}), 404
        save_team_store(store)
        return jsonify({"ok": True, "format": key, "teams": export_team_store(store)})

    data = request.json or {}
    team = str(data.get("team", "") or "").strip()
    fmt = str(data.get("format", "") or data.get("key", "") or "").strip()
    key = team_key_for_format(fmt)
    if not key:
        return jsonify({"error": "Tier introuvable pour cette team"}), 400
    if not team:
        return jsonify({"error": "Team vide"}), 400

    requested_team_id = str(data.get("team_id", "") or "").strip()
    requested_name = str(data.get("name", "") or "").strip()
    set_default_flag = bool(data.get("set_default", False))
    legacy_request = not requested_team_id and not requested_name and "set_default" not in data

    store = load_team_store()
    saved_team_id = upsert_team(
        store,
        key,
        team,
        name=requested_name or f"Preset {key.upper()}",
        team_id=requested_team_id or ("default" if legacy_request else ""),
        set_default=set_default_flag or legacy_request,
    )
    save_team_store(store)
    return jsonify({"ok": True, "key": key, "format": key, "team_id": saved_team_id, "teams": export_team_store(store)})

@app.route("/api/teams/default", methods=["POST"])
def set_teams_default():
    data = request.json or {}
    fmt = str(data.get("format", "") or data.get("key", "") or "").strip()
    key = team_key_for_format(fmt)
    team_id = str(data.get("team_id", "") or "").strip()
    if not key or not team_id:
        return jsonify({"error": "Format ou team introuvable"}), 400
    store = load_team_store()
    if not set_default_team(store, key, team_id):
        return jsonify({"error": "Team introuvable"}), 404
    save_team_store(store)
    return jsonify({"ok": True, "format": key, "team_id": team_id, "teams": export_team_store(store)})

@app.route("/api/status")
def status():
    t = STATE["training"]; o = STATE["online"]
    checkpoints = get_checkpoints()
    default_brain = resolve_checkpoint("auto", checkpoints)
    active_brain = current_brain_info(checkpoints)
    display_brain = active_brain or default_brain or {}
    return jsonify({
        "training_running": t["running"], "online_running": o["running"],
        "training": t["running"], "online": o["running"],
        "online_stop_after_battle": o.get("stop_after_battle", False),
        "level": display_brain.get("level", 0), "phase": t["phase"], "phase_name": t["phase_name"],
        "battles": t["battles"], "wr_total": t["wr_total"], "wr100": t["wr_recent"], "speed": t["speed"],
        "last_result": t.get("last_result"), "checkpoint": t.get("checkpoint"),
        "checkpoints": checkpoints, "default_brain": default_brain, "active_brain": active_brain,
    })

@app.route("/")
def index():
    return (BASE_DIR / "index.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    print("IAASUKA MONSTER API - http://0.0.0.0:50562")
    app.run(host="0.0.0.0", port=50562, debug=False, use_reloader=False)
 