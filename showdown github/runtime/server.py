"""
IAASUKA MONSTER - Serveur Flask API
"""

import copy, json, os, re, subprocess, sys, threading, time
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
# Uniquement l'interface locale : ce serveur pilote ton compte Showdown.
CORS(app, origins=[r"http://127\.0\.0\.1(:\d+)?", r"http://localhost(:\d+)?"])

HOST = os.environ.get("IAASUKA_BACKEND_HOST", "127.0.0.1")
PORT = int(os.environ.get("IAASUKA_BACKEND_PORT", "50562"))
BACKEND_URL = f"http://127.0.0.1:{PORT}"

BASE_DIR   = Path(__file__).resolve().parent
# Donnees de l'utilisateur : dans l'application installee, un dossier a part
# (AppData) pour que les mises a jour n'y touchent jamais.
DATA_DIR   = Path(os.environ.get("IAASUKA_DATA_DIR") or BASE_DIR).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR = DATA_DIR / "models"
STATS_FILE = DATA_DIR / "stats.json"
BOT_STATS_FILE = DATA_DIR / "bot_stats.json"
TEAMS_FILE = DATA_DIR / "teams.json"
STOP_TRAINING_FILE = DATA_DIR / "stop_training.flag"
V3_BEST = "iaasuka_v3_best.pt"
V3_BSS_BEST = "iaasuka_v3_bss_best.pt"
V3_BESTS = {V3_BEST, V3_BSS_BEST}
ICON_FILE  = BASE_DIR.parent / "assets" / "maraiste.png"
MODELS_DIR.mkdir(exist_ok=True)
CHECKPOINT_RE = re.compile(r"_(?P<battles>\d+)combats_(?P<wr>\d+(?:\.\d+)?)wr\.pt$", re.IGNORECASE)

PHASE_NAMES = {
    1: "Imitation",
    2: "Renforcement",
}

def resolve_python_executable():
    """Les scripts enfants tournent avec le meme Python que ce serveur."""
    configured = str(os.environ.get("IAASUKA_CHILD_PYTHON", "") or "").strip()
    return configured or sys.executable

class LogBuffer:
    """Tampon de logs borne avec un compteur qui ne fait qu'augmenter.

    L'interface demande "les lignes depuis N". Avec un simple deque(maxlen),
    le total restait bloque au maximum et plus aucune ligne n'etait renvoyee
    une fois le tampon plein.
    """

    def __init__(self, maxlen):
        self._lines = deque(maxlen=maxlen)
        self._total = 0
        self._lock = threading.Lock()

    def append(self, line):
        with self._lock:
            self._lines.append(line)
            self._total += 1

    @property
    def total(self):
        return self._total

    def since(self, since):
        with self._lock:
            first = self._total - len(self._lines)
            start = max(0, int(since) - first)
            if since > self._total:  # le client a un vieux compteur (redemarrage)
                start = 0
            return list(self._lines)[start:], self._total

    def tail(self, n):
        with self._lock:
            return list(self._lines)[-n:] if n > 0 else []

    def __iter__(self):
        return iter(self.snapshot())

    def snapshot(self):
        with self._lock:
            return list(self._lines)

    def __len__(self):
        return len(self._lines)


def child_env():
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def popen_python(args, extra_env=None):
    env = child_env()
    if extra_env:
        env.update(extra_env)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        [resolve_python_executable(), *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        cwd=str(BASE_DIR), env=env, **kwargs,
    )


def kill_process_tree(proc):
    """Termine un processus et ses enfants (sous Windows, terminate() laisse les enfants)."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


STATE = {
    "training": {
        "running": False, "process": None, "pid": None, "start_time": None,
        "battles": 0, "wins": 0, "phase": 1, "phase_name": "Imitation",
        "wr_total": 0.0, "wr_recent": 0.0, "speed": 0, "level": 0,
        "last_result": "", "checkpoint": "", "session_recorded": False,
        "log_lines": LogBuffer(500), "target": 0, "stopping": False,
        "history": [], "evals": [],
    },
    "online": {
        "running": False, "process": None, "battles": 0, "wins": 0,
        "wr": 0.0, "log_lines": LogBuffer(200),
        "model_path": None, "model_name": None, "model_wr": None, "model_level": 0,
        "stop_after_battle": False, "current_battle_room": None,
    },
    "eval": {
        "running": False, "process": None, "battles": 0, "wins": 0,
        "wr": 0.0, "log_lines": LogBuffer(200),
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
        return empty_stats()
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

def empty_stats():
    return copy.deepcopy(EMPTY_STATS)

def write_json_atomic(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)

def load_stats():
    if STATS_FILE.exists():
        try: return normalize_stats(json.loads(STATS_FILE.read_text(encoding='utf-8')))
        except Exception: pass
    return empty_stats()

def save_stats(s): write_json_atomic(STATS_FILE, normalize_stats(s))

GLOBAL_STATS = load_stats()

def estimate_bot_level(wr):
    try: return max(0, min(100, round(float(wr))))
    except (TypeError, ValueError): return 0

def load_bot_stats():
    if BOT_STATS_FILE.exists():
        try:
            data = json.loads(BOT_STATS_FILE.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                data.setdefault("sessions", [])
                return data
        except Exception: pass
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
    write_json_atomic(TEAMS_FILE, store)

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

def read_brain_meta(path):
    """Infos d'un cerveau v3 (fichier .json a cote du .pt)."""
    side = Path(str(path) + ".json")
    if side.exists():
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None

def checkpoint_info_from_path(path):
    p = Path(path)
    parsed = parse_checkpoint_name(p.name)
    wr = parsed["wr"]
    meta = read_brain_meta(p) if p.name.startswith("iaasuka_v3_") else None
    if meta:
        wr = meta.get("best_wr") if p.name in V3_BESTS else meta.get("last_eval_wr", meta.get("best_wr"))
        parsed["battles"] = meta.get("battles")
    return {
        "name": p.name,
        "path": str(p),
        "size_kb": round(p.stat().st_size / 1024) if p.exists() else None,
        "modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if p.exists() else None,
        "battles": parsed["battles"],
        "wr": wr,
        "level": estimate_bot_level(wr),
        "level_source": "checkpoint_name" if wr is not None else None,
        "is_final": "FINAL" in p.name or p.name in V3_BESTS,
        "format": (meta or {}).get("format"),
        "is_v3": p.name.startswith("iaasuka_v3_"),
        "wr_source": "eval_vs_heuristique" if meta else "nom_du_fichier",
        "is_auto": False,
    }

_CHECKPOINT_CACHE = {"key": None, "value": []}
_CHECKPOINT_LOCK = threading.Lock()

def _checkpoint_cache_key():
    try:
        files = [(p.name, p.stat().st_mtime_ns) for p in MODELS_DIR.glob("*.pt*")]
    except OSError:
        files = []
    stats_mtime = BOT_STATS_FILE.stat().st_mtime_ns if BOT_STATS_FILE.exists() else 0
    return (len(files), max((m for _, m in files), default=0), hash(frozenset(files)), stats_mtime)

def get_checkpoints():
    """Liste des cerveaux .pt (mise en cache : l'interface la demande toutes les 2 s)."""
    with _CHECKPOINT_LOCK:
        key = _checkpoint_cache_key()
        if _CHECKPOINT_CACHE["key"] != key:
            _CHECKPOINT_CACHE["value"] = _scan_checkpoints()
            _CHECKPOINT_CACHE["key"] = key
        return copy.deepcopy(_CHECKPOINT_CACHE["value"])

def _scan_checkpoints():
    paths = []
    for p in MODELS_DIR.glob("*.pt"):
        try:
            paths.append((p.stat().st_mtime, p))
        except OSError:
            pass
    pts = [checkpoint_info_from_path(p) for _, p in sorted(paths, key=lambda x: x[0], reverse=True)]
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
    # Par defaut : le meilleur cerveau v3, sinon l'ancien FINAL.
    auto_pick = (next((p for p in pts if p["name"] == V3_BEST), None)
                 or next((p for p in pts if p["is_final"]), None)
                 or (pts[0] if pts else None))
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
    # Seulement un fichier .pt du dossier models (pas un chemin arbitraire).
    p = Path(checkpoint)
    if p.suffix == ".pt" and p.exists() and p.resolve().parent == MODELS_DIR.resolve():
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
        # Le niveau affiche est celui de l'evaluation (vs heuristique), pas le taux de la
        # session d'entrainement, qui melange des adversaires faibles et gonfle le chiffre.
        evals = t.get("evals") or []
        wr = evals[-1][1] if evals else None
        level = t.get("level") or (estimate_bot_level(wr) if wr is not None else 0)
        return {
            "name": checkpoint_name or "Cerveau en entrainement",
            "path": checkpoint_path,
            "wr": wr,
            "level": level,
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
            total = re.match(r"\[\s*\d+\s*/\s*(\d+)\]", line)
            if total: t["target"] = int(total.group(1))
            # Courbe de progression : un point tous les 100 combats (taille bornee).
            hist = t.setdefault("history", [])
            # WR100 n'a de sens qu'apres 100 combats.
            if t["battles"] >= 100 and (not hist or t["battles"] - hist[-1][0] >= 100 or t["battles"] < hist[-1][0]):
                hist.append([t["battles"], t["wr_recent"]])
                if len(hist) > 2000:
                    del hist[::2]
            lvl = re.search(r"Lvl:\s*(\d+)", line)
            t["level"] = int(lvl.group(1)) if lvl else compute_level(t["phase"], t["wr_recent"], t["battles"])
        except: pass
    if "*** PHASE" in line:
        try:
            ph = int(line.split("PHASE")[1].split("->")[0].strip())
            t["phase"] = ph; t["phase_name"] = PHASE_NAMES.get(ph, "")
        except: pass
    if "Checkpoint ->" in line:
        try: t["checkpoint"] = line.split("Checkpoint ->", 1)[1].split("|", 1)[0].strip()
        except: pass
        ev = re.search(r"Eval vs Heuristique:\s*([\d.]+)%", line)
        if ev:
            # best et latest sont ecrits apres la meme evaluation : un seul point par evaluation.
            evals = t.setdefault("evals", [])
            if not evals or evals[-1][0] != t["battles"]:
                evals.append([t["battles"], float(ev.group(1))])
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
    proc.wait()
    STATE["training"]["running"] = False
    STATE["training"]["process"] = None
    STATE["training"]["stopping"] = False
    record_session()

# ══ TRAINING ══════════════════════════════════════════════════

@app.route("/api/train/start", methods=["POST"])
@app.route("/api/start_training", methods=["POST"])
def train_start():
    t = STATE["training"]
    if t["running"]: return jsonify({"error": "Deja en cours"}), 400
    data = request.json or {}
    if STATE["online"]["running"]: return jsonify({"error": "Une session online est en cours"}), 400
    try:
        n_battles = max(1, int(data.get("battles", 50000)))
        # v3 : "checkpoint" = evaluation tous les N combats (une evaluation coute 200 combats).
        ckpt_every = max(2500, int(data.get("checkpoint", 5000)))
    except (TypeError, ValueError):
        return jsonify({"error": "Parametres invalides"}), 400
    fmt = str(data.get("format", "gen9randombattle") or "gen9randombattle").strip()
    if not re.fullmatch(r"[a-z0-9]+", fmt):
        return jsonify({"error": "Format invalide"}), 400
    t.update({"running": True, "battles": 0, "wins": 0, "wr_total": 0.0, "wr_recent": 0.0,
               "phase": 1, "phase_name": "Imitation", "speed": 0, "level": 0,
               "last_result": "", "checkpoint": "", "session_recorded": False,
               "log_lines": LogBuffer(500), "start_time": time.time(),
               "target": n_battles, "stopping": False, "history": [], "evals": []})
    try: STOP_TRAINING_FILE.unlink()
    except OSError: pass
    try:
        proc = popen_python([str(BASE_DIR/"train_v3.py"),
                             "--battles", str(n_battles),
                             "--checkpoint", str(ckpt_every),
                             "--format", fmt])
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
    proc = t.get("process")
    # Arret propre : le script termine le combat en cours, sauvegarde le
    # cerveau FINAL puis s'arrete. (SIGINT n'existe pas pour Popen sous Windows.)
    try: STOP_TRAINING_FILE.write_text("stop", encoding="utf-8")
    except OSError: pass
    t["stopping"] = True

    def _force_stop_later():
        deadline = time.time() + 45
        while proc is not None and proc.poll() is None and time.time() < deadline:
            time.sleep(0.5)
        kill_process_tree(proc)
        try: STOP_TRAINING_FILE.unlink()
        except OSError: pass

    threading.Thread(target=_force_stop_later, daemon=True).start()
    return jsonify({"ok": True, "stopping": True})

@app.route("/api/train/status")
def train_status():
    t = STATE["training"]
    return jsonify({"running": t["running"], "battles": t["battles"], "wins": t["wins"],
                    "wr_total": t["wr_total"], "wr_recent": t["wr_recent"], "phase": t["phase"],
                    "phase_name": t["phase_name"], "speed": t["speed"], "level": t["level"],
                    "elapsed": int(time.time()-t["start_time"]) if t["start_time"] else 0})

@app.route("/api/train/history")
def train_history():
    t = STATE["training"]
    return jsonify({"points": t.get("history", []), "evals": t.get("evals", []),
                    "target": t.get("target", 0), "running": t["running"]})

@app.route("/api/train/logs")
@app.route("/api/logs")
def train_logs():
    since = request.args.get("since", 0, type=int) or 0
    lines, total = STATE["training"]["log_lines"].since(since)
    return jsonify({"lines": lines, "total": total})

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
    mode           = "duel" if str(data.get("mode", "ladder")) == "duel" else "ladder"
    opponent       = str(data.get("opponent", "") or "").strip()
    if mode == "duel" and not re.fullmatch(r"[A-Za-z0-9 _.\-]{1,18}", opponent):
        return jsonify({"error": "Pseudo adverse invalide pour le duel"}), 400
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
    if (checkpoint in ("auto", "", None)) and "bss" in fmt and (MODELS_DIR / V3_BSS_BEST).exists():
        checkpoint = V3_BSS_BEST  # cerveau specialise BSS
    model = resolve_checkpoint(checkpoint, get_checkpoints())
    if not model: return jsonify({"error": "Aucun modele .pt disponible"}), 400
    runner_cfg = {
        "username": username,
        "format": fmt,
        "team": team,
        "intro_message": intro_message,
        "n_battles": n_battles,
        "model_path": model["path"],
        "backend_url": BACKEND_URL,
        "learn": bool(data.get("learn_online", True)),
        "mode": mode,
        "opponent": opponent,
    }
    try:
        # Le mot de passe passe par l'environnement du processus : jamais ecrit sur disque.
        proc = popen_python([str(BASE_DIR / "online_runner.py")], extra_env={
            "IAASUKA_ONLINE_CONFIG": json.dumps(runner_cfg),
            "IAASUKA_SHOWDOWN_PASSWORD": password,
        })
        o.update({"running": True, "process": proc, "battles": 0, "wins": 0, "wr": 0.0,
              "log_lines": LogBuffer(200), "model_path": model["path"],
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
                write_json_atomic(BOT_STATS_FILE, bot_stats)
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
            proc.wait()
            _save_online_session_stats()
            if o.get("process") is proc:
                o["running"] = False
                o["process"] = None
                o["current_battle_room"] = None
        threading.Thread(target=stream, daemon=True).start()
        return jsonify({"ok": True, "model": model["name"], "level": model.get("level", 0),
                        "wr": model.get("wr"), "saved_team_key": saved_team_key})
    except Exception as e:
        o["running"] = False; return jsonify({"error": str(e)}), 500

@app.route("/api/online/logs")
def online_logs():
    o = STATE["online"]
    since = request.args.get("since", 0, type=int) or 0
    lines, total = o["log_lines"].since(since)
    return jsonify({"lines": lines, "total": total, "running": o["running"]})

@app.route("/api/eval/logs")
def eval_logs():
    e = STATE["eval"]
    since = request.args.get("since", 0, type=int) or 0
    lines, total = e["log_lines"].since(since)
    return jsonify({"lines": lines, "total": total, "running": e["running"]})

@app.route("/api/stop_online", methods=["POST"])
def online_stop():
    o = STATE["online"]
    proc = o["process"]
    o["process"] = None
    kill_process_tree(proc)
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
    return jsonify({
        "running": o.get("running", False),
        "current_battle_room": o.get("current_battle_room"),
        "stop_after_battle": o.get("stop_after_battle", False),
        "last_logs": o["log_lines"].tail(20),
    })

@app.route("/api/online/should_stop")
def online_should_stop():
    o = STATE["online"]
    return jsonify({"stop": o.get("stop_after_battle", False)})

@app.route("/api/online/status")
def online_status():
    o = STATE["online"]
    return jsonify({"running": o["running"], "battles": o["battles"],
                    "wins": o["wins"], "wr": o["wr"], "logs": o["log_lines"].tail(20)})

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
    if not ICON_FILE.exists():
        return ("", 404)
    return send_file(ICON_FILE, mimetype="image/png")

@app.route("/api/stats/reset", methods=["POST"])
@app.route("/api/reset_stats", methods=["POST"])
def reset_stats():
    global GLOBAL_STATS
    GLOBAL_STATS = empty_stats()
    save_stats(GLOBAL_STATS)
    # L'onglet Stats affiche aussi les sessions en ligne : on les vide avec le reste.
    write_json_atomic(BOT_STATS_FILE, {"sessions": []})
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
        "training_stopping": t.get("stopping", False), "target": t.get("target", 0),
        "elapsed": int(time.time() - t["start_time"]) if t["running"] and t["start_time"] else 0,
        "last_eval": (t.get("evals") or [[0, None]])[-1][1],
        "online_battles": o["battles"], "online_wins": o["wins"], "online_wr": o["wr"],
        "online_room": o.get("current_battle_room"),
        "level": display_brain.get("level", 0), "phase": t["phase"], "phase_name": t["phase_name"],
        "battles": t["battles"], "wr_total": t["wr_total"], "wr100": t["wr_recent"], "speed": t["speed"],
        "last_result": t.get("last_result"), "checkpoint": t.get("checkpoint"),
        "checkpoints": checkpoints, "default_brain": default_brain, "active_brain": active_brain,
    })

@app.route("/")
def index():
    return jsonify({"ok": True, "app": "IAASUKA backend", "ui": "http://127.0.0.1:5177"})

def shutdown_children():
    kill_process_tree(STATE["training"].get("process"))
    kill_process_tree(STATE["online"].get("process"))

def _parent_alive(pid):
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def watch_parent():
    """Si l'application qui nous a lance disparait, on s'arrete (avec nos enfants)."""
    try:
        pid = int(os.environ.get("IAASUKA_PARENT_PID", "0"))
    except ValueError:
        return
    if pid <= 0:
        return

    def loop():
        while True:
            time.sleep(2)
            if not _parent_alive(pid):
                shutdown_children()
                os._exit(0)

    threading.Thread(target=loop, daemon=True).start()

if __name__ == "__main__":
    import atexit
    watch_parent()
    atexit.register(shutdown_children)
    print(f"IAASUKA MONSTER API - http://{HOST}:{PORT}", flush=True)
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=True)
 