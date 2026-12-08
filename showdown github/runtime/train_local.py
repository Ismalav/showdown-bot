"""
IAASUKA - Entrainement local self-play
Ecrit son etat dans training_state.json pour le serveur web
"""

import asyncio
from contextlib import contextmanager
import json
import re
import signal
import sys
import time
from pathlib import Path
from datetime import datetime
from collections import deque
from urllib import error as urllib_error
from urllib import request as urllib_request

import numpy as np

from poke_env.battle.abstract_battle import AbstractBattle
from poke_env.battle.double_battle import DoubleBattle
from poke_env.battle.move import Move
from poke_env.battle.move_category import MoveCategory
from poke_env.battle.target import Target
from poke_env.battle.status import Status
from poke_env.battle.weather import Weather
from poke_env.battle.field import Field
from poke_env.battle.pokemon_type import PokemonType
from poke_env.calc import calculate_damage
from poke_env.data import to_id_str
from poke_env.player.player import Player
from poke_env.player.baselines import PseudoBattle, SimpleHeuristicsPlayer, RandomPlayer, MaxBasePowerPlayer
from poke_env.player.battle_order import DefaultBattleOrder, DoubleBattleOrder, ForfeitBattleOrder, PassBattleOrder
from poke_env.ps_client.account_configuration import AccountConfiguration
from poke_env.ps_client.server_configuration import LocalhostServerConfiguration

import torch
import torch.nn as nn
import torch.optim as optim

# ══════════════════════════════════════════════════════════════
#  CONFIG
# ══════════════════════════════════════════════════════════════

BASE_DIR = Path(__file__).resolve().parent

CONFIG = {
    "battle_format":    "gen9randombattle",
    "model_dir":        BASE_DIR / "models",
    "state_file":       BASE_DIR / "training_state.json",
    "stats_file":       BASE_DIR / "bot_stats.json",
    # Fichier cree par le serveur pour demander l'arret propre de l'entrainement.
    "stop_file":        BASE_DIR / "stop_training.flag",
    "n_battles":        500_000,
    "checkpoint_every": 500,
    "lr":               3e-4,
    "gamma":            0.99,
    "net_arch":         [256, 256, 128],
}

for d in [CONFIG["model_dir"]]:
    d.mkdir(parents=True, exist_ok=True)

OBS_SIZE = 50
SMOGON_CACHE_FILE = BASE_DIR / "smogon_moves_cache.json"
SMOGON_RATINGS = ("1500", "1630", "1760", "0")
SMOGON_BLOCK_RE = re.compile(
    r"\+\-+\+\s*\|\s*(?P<name>[^|\n]+?)\s*\|\s*\+\-+\+\s*\|\s*Raw count:(?P<body>.*?)(?=(?:\+\-+\+\s*\|\s*[^|\n]+?\s*\|\s*\+\-+\+\s*\|\s*Raw count:)|\Z)",
    re.S,
)
SMOGON_SECTION_RE = re.compile(
    r"\+\-+\+\s*\|\s*(?P<section>[^|\n]+?)\s*\|\s*(?P<body>.*?)(?=(?:\+\-+\+\s*\|\s*[^|\n]+?\s*\|\s*)|\Z)",
    re.S,
)
SMOGON_USAGE_RE = re.compile(r"\|\s*(?P<label>[^|]+?)\s+(?P<pct>\d+(?:\.\d+)?)%\s*\|")
SMOGON_UNSUPPORTED_TOKENS = (
    "random",
    "battlefactory",
    "challengecup",
    "hackmonscup",
    "superstaffbros",
    "metronome",
)
SMOGON_CACHE = None
SMOGON_MISS_CACHE = set()

STATUS_MAP = {
    None: 0.0, Status.BRN: 0.2, Status.PAR: 0.4,
    Status.PSN: 0.5, Status.TOX: 0.6, Status.SLP: 0.8, Status.FRZ: 1.0,
}

WEATHER_MAP = {
    None: 0.0,
    Weather.UNKNOWN: 0.0,
    Weather.SUNNYDAY: 0.2,
    Weather.DESOLATELAND: 0.2,
    Weather.RAINDANCE: 0.4,
    Weather.PRIMORDIALSEA: 0.4,
    Weather.SANDSTORM: 0.6,
    Weather.HAIL: 0.8,
    Weather.SNOWSCAPE: 0.8,
    Weather.DELTASTREAM: 1.0,
}

TERRAIN_MAP = {
    Field.ELECTRIC_TERRAIN: 0.25,
    Field.GRASSY_TERRAIN: 0.5,
    Field.MISTY_TERRAIN: 0.75,
    Field.PSYCHIC_TERRAIN: 1.0,
}

_TYPE_LIST = [
    PokemonType.BUG, PokemonType.DARK, PokemonType.DRAGON, PokemonType.ELECTRIC,
    PokemonType.FAIRY, PokemonType.FIGHTING, PokemonType.FIRE, PokemonType.FLYING,
    PokemonType.GHOST, PokemonType.GRASS, PokemonType.GROUND, PokemonType.ICE,
    PokemonType.NORMAL, PokemonType.POISON, PokemonType.PSYCHIC, PokemonType.ROCK,
    PokemonType.STEEL, PokemonType.WATER,
]
TYPE_MAP = {t: (i + 1) / len(_TYPE_LIST) for i, t in enumerate(_TYPE_LIST)}

PHASE_NAMES = {
    1: "vs Random",
    2: "vs MaxBasePower",
    3: "70% MaxBase + 30% Heuristique",
    4: "40% MaxBase + 60% Heuristique",
    5: "vs Heuristique",
}

def _iter_recent_smogon_months(max_months=18):
    year = datetime.utcnow().year
    month = datetime.utcnow().month - 1
    if month <= 0:
        year -= 1
        month += 12
    for _ in range(max_months):
        yield f"{year:04d}-{month:02d}"
        month -= 1
        if month <= 0:
            year -= 1
            month = 12

def _load_smogon_cache():
    if SMOGON_CACHE_FILE.exists():
        try:
            raw = json.loads(SMOGON_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("formats", {})
                return raw
        except Exception:
            pass
    return {"formats": {}}

def _get_smogon_cache():
    global SMOGON_CACHE
    if SMOGON_CACHE is None:
        SMOGON_CACHE = _load_smogon_cache()
    return SMOGON_CACHE

def _save_smogon_cache():
    try:
        SMOGON_CACHE_FILE.write_text(json.dumps(_get_smogon_cache(), indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

def _format_supports_smogon_lookup(fmt):
    fmt = (fmt or "").lower()
    return bool(fmt) and not any(token in fmt for token in SMOGON_UNSUPPORTED_TOKENS)

def _parse_smogon_moveset_text(raw_text):
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    species_map = {}
    for block in SMOGON_BLOCK_RE.finditer(text):
        species_name = block.group("name").strip()
        sections = {}
        for section in SMOGON_SECTION_RE.finditer(block.group("body")):
            sections[section.group("section").strip().lower()] = section.group("body")
        moves = []
        for line in SMOGON_USAGE_RE.finditer(sections.get("moves", "")):
            move_name = line.group("label").strip()
            if move_name.lower() == "other":
                continue
            move_id = Move.retrieve_id(move_name)
            if not move_id:
                continue
            moves.append({
                "name": move_name,
                "id": move_id,
                "usage": float(line.group("pct")),
            })
        if moves:
            species_map[to_id_str(species_name)] = {
                "name": species_name,
                "moves": moves[:8],
            }
    return species_map

def _fetch_smogon_moveset_data(fmt):
    fmt = (fmt or "").lower().strip()
    if not _format_supports_smogon_lookup(fmt):
        return None
    cache = _get_smogon_cache()["formats"]
    if fmt in cache:
        return cache[fmt]
    if fmt in SMOGON_MISS_CACHE:
        return None

    for month in _iter_recent_smogon_months():
        for rating in SMOGON_RATINGS:
            url = f"https://www.smogon.com/stats/{month}/moveset/{fmt}-{rating}.txt"
            request = urllib_request.Request(url, headers={"User-Agent": "IAASUKA/1.0"})
            try:
                with urllib_request.urlopen(request, timeout=8) as response:
                    text = response.read().decode("utf-8", "replace")
            except (urllib_error.URLError, TimeoutError, ValueError):
                continue
            parsed = _parse_smogon_moveset_text(text)
            if not parsed:
                continue
            entry = {
                "source_url": url,
                "month": month,
                "rating": rating,
                "pokemon": parsed,
                "fetched_at": datetime.utcnow().isoformat(timespec="seconds"),
            }
            cache[fmt] = entry
            _save_smogon_cache()
            return entry

    SMOGON_MISS_CACHE.add(fmt)
    return None

# ══════════════════════════════════════════════════════════════
#  ETAT PARTAGE (ecrit dans training_state.json)
# ══════════════════════════════════════════════════════════════

TRAIN_STATE = {
    "running":       False,
    "phase":         1,
    "phase_name":    "vs Random",
    "total_battles": 0,
    "total_wins":    0,
    "wr_global":     0.0,
    "wr_recent":     0.0,
    "level":         0,
    "speed":         0,
    "last_result":   "",
    "started_at":    None,
    "checkpoint":    "",
    "stop_flag":     False,
}

def _compute_level(phase, wr_recent):
    """Calcule le niveau 0-100 basé sur la phase et le WR."""
    base = (phase - 1) * 20
    within = min(wr_recent / 100.0, 1.0) * 20
    return min(int(base + within), 100)

def _write_json_atomic(path, data):
    """Ecrit un JSON via un fichier temporaire pour ne jamais laisser un fichier a moitie ecrit."""
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)

def _save_state():
    try:
        _write_json_atomic(CONFIG["state_file"], TRAIN_STATE)
    except Exception:
        pass

def _default_bot_stats():
    return {
        "sessions": [],
        "total_battles": 0,
        "total_wins": 0,
        "by_opponent": {
            "random":      {"battles": 0, "wins": 0},
            "maxbasepower": {"battles": 0, "wins": 0},
            "heuristic":   {"battles": 0, "wins": 0},
        }
    }

def _load_bot_stats():
    stats = _default_bot_stats()
    if CONFIG["stats_file"].exists():
        try:
            loaded = json.loads(CONFIG["stats_file"].read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stats.update(loaded)
        except Exception:
            pass
    # Les anciens fichiers ne contiennent pas toujours ces cles.
    stats.setdefault("sessions", [])
    stats["total_battles"] = int(stats.get("total_battles", 0) or 0)
    stats["total_wins"] = int(stats.get("total_wins", 0) or 0)
    by_opp = stats.get("by_opponent") if isinstance(stats.get("by_opponent"), dict) else {}
    for key in ("random", "maxbasepower", "heuristic"):
        by_opp.setdefault(key, {"battles": 0, "wins": 0})
    stats["by_opponent"] = by_opp
    return stats

def _save_bot_stats(stats):
    try:
        _write_json_atomic(CONFIG["stats_file"], stats)
    except Exception:
        pass

# ══════════════════════════════════════════════════════════════
#  OBSERVATION
# ══════════════════════════════════════════════════════════════

def embed_battle(battle):
    obs = np.zeros(OBS_SIZE, dtype=np.float32)
    a = battle.active_pokemon
    o = battle.opponent_active_pokemon
    obs[0] = a.current_hp_fraction if a else 0.0
    obs[1] = o.current_hp_fraction if o else 0.0
    obs[2] = sum(1 for p in battle.team.values() if not p.fainted) / 6.0
    obs[3] = sum(1 for p in battle.opponent_team.values() if not p.fainted) / 6.0
    obs[4] = STATUS_MAP.get(a.status if a else None, 0.0)
    obs[5] = 1.0 if (o and o.status) else 0.0
    obs[6] = min(battle.turn / 50.0, 1.0)
    moves = list(battle.available_moves)
    for i, m in enumerate(moves[:4]):
        obs[8+i]  = min((m.base_power or 0) / 250.0, 1.0)
        obs[12+i] = (m.accuracy/100.0) if isinstance(m.accuracy,(int,float)) and m.accuracy>1 else 1.0
        if o:
            try:
                mult = float(m.type.damage_multiplier(*o.types))
                # Meilleur encoding: -1.0 = resist forte, -0.5 = resist, 0 = neutral, 0.5 = super eff, 1.0 = double super eff
                if mult >= 4.0:
                    obs[20+i] = 1.0  # Double super efficace
                elif mult >= 2.0:
                    obs[20+i] = 0.5  # Super efficace
                elif mult == 1.0:
                    obs[20+i] = 0.0  # Neutral
                elif mult >= 0.5:
                    obs[20+i] = -0.5  # Résistance (0.5x)
                else:  # mult == 0.25
                    obs[20+i] = -1.0  # Résistance forte (0.25x)
            except: obs[20+i] = 0.0
        else:
            obs[20+i] = 0.0
        try:    obs[28+i] = m.current_pp / max(m.max_pp, 1)
        except: obs[28+i] = 1.0
    allies = [p for p in battle.team.values() if p != a][:4]
    for i, p in enumerate(allies):
        obs[32+i] = p.current_hp_fraction if not p.fainted else 0.0
    enemies = [p for p in battle.opponent_team.values() if p != o][:4]
    for i, p in enumerate(enemies):
        obs[36+i] = p.current_hp_fraction if not p.fainted else 0.0
    obs[43] = len(battle.available_switches) / 5.0

    # obs[7]  : météo (0=aucune, 0.2=soleil, 0.4=pluie, 0.6=sable, 0.8=neige/grêle, 1.0=deltastream)
    # battle.weather est un Dict[Weather, int] — on prend la première clé
    obs[7] = WEATHER_MAP.get(next(iter(battle.weather), None), 0.0)

    # obs[16] : terrain (0=aucun, 0.25=électrique, 0.5=herbeux, 0.75=brumeux, 1.0=psychique)
    terrain_val = 0.0
    for field, val in TERRAIN_MAP.items():
        if field in battle.fields:
            terrain_val = val
            break
    obs[16] = terrain_val

    # obs[17] : salle des secrets (trick room)
    obs[17] = 1.0 if Field.TRICK_ROOM in battle.fields else 0.0

    # obs[18] : notre actif a térastallisé
    obs[18] = 1.0 if (a and a.is_terastallized) else 0.0

    # obs[19] : adversaire actif a térastallisé
    obs[19] = 1.0 if (o and o.is_terastallized) else 0.0

    # obs[24] : type téra de notre actif (0=inconnu)
    own_tera = (a.tera_type if a else None)
    obs[24] = TYPE_MAP.get(own_tera, 0.0)

    # obs[25] : type téra de l'adversaire (0=inconnu, révélé uniquement)
    opp_tera = (o.tera_type if o else None)
    obs[25] = TYPE_MAP.get(opp_tera, 0.0)

    obs[49] = (obs[2] - obs[3]) * 0.5 + 0.5
    return obs

# ══════════════════════════════════════════════════════════════
#  RESEAU DE NEURONES
# ══════════════════════════════════════════════════════════════

class PolicyNet(nn.Module):
    def __init__(self, obs_size, n_actions, hidden=[256,256,128]):
        super().__init__()
        layers = []
        in_size = obs_size
        for h in hidden:
            layers += [nn.Linear(in_size, h), nn.ReLU()]
            in_size = h
        self.shared = nn.Sequential(*layers)
        self.actor  = nn.Linear(in_size, n_actions)
        self.critic = nn.Linear(in_size, 1)

    def forward(self, x):
        h = self.shared(x)
        return self.actor(h), self.critic(h)

    def get_action(self, obs_np, action_bias=None):
        with torch.no_grad():
            obs_t = torch.FloatTensor(obs_np).unsqueeze(0)
            logits, value = self(obs_t)
            if action_bias is not None:
                bias_t = torch.FloatTensor(action_bias).unsqueeze(0)
                logits = logits + bias_t
            probs  = torch.softmax(logits, dim=-1)
            action = torch.multinomial(probs, 1).item()
            return action, probs[0, action].item(), value.item()

# ══════════════════════════════════════════════════════════════
#  PLAYER RL
# ══════════════════════════════════════════════════════════════

class RLPlayer(Player):
    def __init__(self, policy, *args, **kwargs):
        self.intro_message = kwargs.pop("intro_message", None)
        self.battle_format_hint = kwargs.get("battle_format", CONFIG["battle_format"])
        super().__init__(*args, **kwargs)
        self.policy     = policy
        self.trajectory = []
        self._announced_battles = set()
        self._chat_command_timestamps = {}
        self._call_rate = 0.22
        self._prev_ally_hp = 1.0
        self._prev_opp_hp  = 1.0
        self._prev_ally_ko = 0
        self._prev_opp_ko  = 0

    def reset_trajectory(self):
        self.trajectory    = []
        self._prev_ally_hp = 1.0
        self._prev_opp_hp  = 1.0
        self._prev_ally_ko = 0
        self._prev_opp_ko  = 0

    def finalize_trajectory(self, battle):
        """Ajoute la recompense de fin de combat a la derniere decision.

        choose_move() n'est plus appele une fois le combat termine : sans cette
        etape, la recompense de victoire/defaite (+/-15) n'etait jamais apprise.
        """
        if not self.trajectory or battle is None or not getattr(battle, "finished", False):
            return
        obs, action, reward, done = self.trajectory[-1]
        if done:
            return
        curr_opp_ko  = sum(1 for p in battle.opponent_team.values() if p.fainted)
        curr_ally_ko = sum(1 for p in battle.team.values() if p.fainted)
        reward += (curr_opp_ko  - self._prev_opp_ko)  * 2.0
        reward -= (curr_ally_ko - self._prev_ally_ko) * 1.5
        reward += 15.0 if battle.won else -15.0
        self.trajectory[-1] = (obs, action, reward, True)

    async def _maybe_send_intro_message(self, battle):
        if not self.intro_message or battle.battle_tag in self._announced_battles:
            return
        try:
            await self.ps_client.send_message(self.intro_message, battle.battle_tag)
            self._announced_battles.add(battle.battle_tag)
        except Exception:
            pass

    def _battle_finished_callback(self, battle: AbstractBattle):
        self._announced_battles.discard(battle.battle_tag)
        stale_prefix = f"{battle.battle_tag}|"
        self._chat_command_timestamps = {
            key: value for key, value in self._chat_command_timestamps.items()
            if not key.startswith(stale_prefix)
        }

    def _battle_format_for_lookup(self, battle):
        return (battle.format or self.battle_format_hint or CONFIG["battle_format"]).lower()

    def _can_share_team_in_chat(self, battle):
        fmt = self._battle_format_for_lookup(battle)
        if any(token in fmt for token in ("random", "battlefactory", "challengecup", "hackmonscup")):
            return False
        return True

    def _extract_chat_command(self, message):
        text = (message or "").strip()
        if not text:
            return None
        command = text.split()[0].lower()
        return command if command.startswith("$") else None

    def _format_team_summary(self, battle):
        if not self._can_share_team_in_chat(battle):
            return "Current team is private in this format. $team is available only in open team sheet formats."
        mons = list(battle.team.values()) or list(getattr(battle, "teampreview_team", []))
        active_group = battle.active_pokemon
        if isinstance(active_group, (list, tuple)):
            active_set = {mon for mon in active_group if mon is not None}
        else:
            active_set = {active_group} if active_group is not None else set()
        labels = []
        seen = set()
        for mon in mons:
            species_name = getattr(mon, "species", None)
            fallback_name = getattr(mon, "name", None)
            raw_name = species_name or fallback_name
            if not raw_name:
                continue
            key = to_id_str(raw_name)
            if key in seen:
                continue
            seen.add(key)
            label = raw_name
            if mon in active_set:
                label += " (active)"
            labels.append(label)
        if not labels:
            return "Current team: unavailable right now."
        text = "Current team: " + " / ".join(labels)
        return text if len(text) <= 260 else text[:257].rstrip(" /") + "..."

    def _extract_chat_payload(self, split_message):
        if len(split_message) < 4:
            return None, None
        if split_message[1] == "c":
            return split_message[2], "|".join(split_message[3:]).strip()
        if split_message[1] == "c:" and len(split_message) >= 5:
            return split_message[3], "|".join(split_message[4:]).strip()
        if split_message[1] == "chat":
            return split_message[2], "|".join(split_message[3:]).strip()
        return None, None

    def _build_chat_command_response(self, battle, message):
        command = self._extract_chat_command(message)
        if command in {"$help", "$commands"}:
            return "Available commands: $help, $discord, $twitter, $format, $team, $feedback, $forfeit"
        if command == "$discord":
            return "Discord: rei2027"
        if command == "$twitter":
            return "Twitter/X: @ismalav"
        if command == "$format":
            return f"Format: {self._battle_format_for_lookup(battle)}"
        if command == "$team":
            return self._format_team_summary(battle)
        if command == "$feedback":
            return "Feedback is appreciated on Discord: rei2027"
        return None

    def _is_opponent_chat_user(self, battle, username):
        opponent_username = getattr(battle, "opponent_username", None)
        if not opponent_username:
            return False
        return to_id_str(username) == to_id_str(opponent_username)

    async def _handle_chat_commands(self, battle, split_messages):
        for split_message in split_messages[1:]:
            username, message = self._extract_chat_payload(split_message)
            if not username or not message:
                continue
            command = self._extract_chat_command(message)
            if not command:
                continue
            is_self_user = to_id_str(username) == to_id_str(self.username)
            if command == "$forfeit":
                if not (self._is_opponent_chat_user(battle, username) or is_self_user):
                    continue
                cooldown_key = f"{battle.battle_tag}|{to_id_str(username)}|{command}"
                now = time.time()
                if now - self._chat_command_timestamps.get(cooldown_key, 0.0) < 8.0:
                    continue
                self._chat_command_timestamps[cooldown_key] = now
                try:
                    await self.ps_client.send_message("/forfeit", battle.battle_tag)
                except Exception:
                    pass
                continue
            response = self._build_chat_command_response(battle, message)
            if not response:
                continue
            cooldown_key = f"{battle.battle_tag}|{to_id_str(username)}|{command}"
            now = time.time()
            if now - self._chat_command_timestamps.get(cooldown_key, 0.0) < 8.0:
                continue
            self._chat_command_timestamps[cooldown_key] = now
            try:
                await self.ps_client.send_message(response, battle.battle_tag)
            except Exception:
                pass

    def _get_team_identifier(self, team, pokemon):
        identifier = next((ident for ident, mon in team.items() if mon is pokemon), None)
        if identifier:
            return identifier
        species_id = getattr(pokemon, "species", None)
        identifier = next(
            (ident for ident, mon in team.items() if mon.active and (species_id is None or mon.species == species_id)),
            None,
        )
        if identifier:
            return identifier
        if species_id is not None:
            return next((ident for ident, mon in team.items() if mon.species == species_id), None)
        return None

    def _get_active_identifiers(self, battle, active, opp):
        attacker_id = self._get_team_identifier(battle.team, active)
        defender_id = self._get_team_identifier(battle.opponent_team, opp)
        if attacker_id and defender_id:
            return attacker_id, defender_id
        # Fallback when the active object was recreated but still refers to the same mon.
        attacker_id = next((ident for ident, mon in battle.team.items() if mon.active), attacker_id)
        defender_id = next((ident for ident, mon in battle.opponent_team.items() if mon.active), defender_id)
        return attacker_id, defender_id

    def _is_double_battle(self, battle):
        return isinstance(battle, DoubleBattle) or isinstance(getattr(battle, "active_pokemon", None), (list, tuple))

    def _resolve_double_target_mon(self, battle, move_target):
        active = list(getattr(battle, "active_pokemon", []) or [])
        opponent = list(getattr(battle, "opponent_active_pokemon", []) or [])
        mapping = {
            getattr(battle, "OPPONENT_1_POSITION", 1): opponent[0] if len(opponent) > 0 else None,
            getattr(battle, "OPPONENT_2_POSITION", 2): opponent[1] if len(opponent) > 1 else None,
            getattr(battle, "POKEMON_1_POSITION", -1): active[0] if len(active) > 0 else None,
            getattr(battle, "POKEMON_2_POSITION", -2): active[1] if len(active) > 1 else None,
        }
        return mapping.get(move_target)

    def _estimate_double_incoming_threat_snapshot(self, battle, slot_index, target):
        target_id = self._get_team_identifier(battle.team, target)
        if not target or not target_id:
            return {"threat": 0.0, "ko_risk": 0.0}

        max_threat = 0.0
        ko_risk = 0.0
        total_threat = 0.0
        for opp_index, opp in enumerate(getattr(battle, "opponent_active_pokemon", []) or []):
            if not opp or opp.fainted:
                continue
            opp_id = self._get_team_identifier(battle.opponent_team, opp)
            if not opp_id:
                continue
            try:
                pseudo_battle = PseudoBattle(battle, slot_index, opp_index)
                threat = self._estimate_incoming_threat(
                    pseudo_battle, opp, target, opp_id, target_id
                )
            except Exception:
                continue
            max_threat = max(max_threat, threat["threat"])
            total_threat += threat["threat"] * 0.55
            ko_risk = max(ko_risk, threat["ko_risk"])

        return {"threat": max(max_threat, total_threat), "ko_risk": ko_risk}

    def _estimate_double_counter_pressure(self, battle, slot_index, attacker):
        attacker_id = self._get_team_identifier(battle.team, attacker)
        if not attacker or not attacker_id:
            return 0.0
        best_score = 0.0
        for opp_index, opp in enumerate(getattr(battle, "opponent_active_pokemon", []) or []):
            if not opp or opp.fainted:
                continue
            defender_id = self._get_team_identifier(battle.opponent_team, opp)
            if not defender_id:
                continue
            try:
                pseudo_battle = PseudoBattle(battle, slot_index, opp_index)
                best_score = max(
                    best_score,
                    self._estimate_counter_pressure(
                        pseudo_battle, attacker, opp, attacker_id, defender_id
                    ),
                )
            except Exception:
                continue
        return best_score

    def _score_double_support_order(self, battle, slot_index, order, active, target_mon):
        move = order.order
        move_id = getattr(move, "id", "")
        threat = self._estimate_double_incoming_threat_snapshot(battle, slot_index, active)
        other_index = 1 - slot_index
        allies = list(getattr(battle, "active_pokemon", []) or [])
        partner = allies[other_index] if other_index < len(allies) else None
        partner_pressure = (
            self._estimate_double_counter_pressure(battle, other_index, partner)
            if partner and not partner.fainted
            else 0.0
        )
        partner_threat = (
            self._estimate_double_incoming_threat_snapshot(battle, other_index, partner)
            if partner and not partner.fainted
            else {"threat": 0.0, "ko_risk": 0.0}
        )
        opponents_alive = sum(1 for mon in getattr(battle, "opponent_active_pokemon", []) or [] if mon and not mon.fainted)
        protect_moves = {
            "protect",
            "detect",
            "kingsshield",
            "spikyshield",
            "banefulbunker",
            "obstruct",
            "silktrap",
            "burningbulwark",
        }
        redirection_moves = {"followme", "ragepowder"}
        speed_control_moves = {"tailwind", "icywind", "electroweb", "trickroom"}
        guard_moves = {"wideguard", "quickguard"}

        score = -0.45
        if move_id in protect_moves:
            score = 0.2 + threat["threat"] * 0.55 + threat["ko_risk"] * 2.4
        elif move_id == "helpinghand":
            score = 0.65 + partner_pressure * 0.42
            if partner_threat["ko_risk"] >= 0.45:
                score += 0.3
        elif move_id in redirection_moves:
            score = 0.8 + partner_pressure * 0.22 + partner_threat["ko_risk"] * 1.7
            if threat["ko_risk"] >= 0.55:
                score -= 0.35
        elif move_id == "tailwind":
            score = 1.7 if battle.turn <= 4 else 0.95
        elif move_id == "trickroom":
            ally_speed = sum((getattr(mon, "stats", {}) or {}).get("spe", getattr(mon, "base_stats", {}).get("spe", 80)) for mon in allies if mon)
            opp_speed = sum((getattr(mon, "stats", {}) or {}).get("spe", getattr(mon, "base_stats", {}).get("spe", 80)) for mon in getattr(battle, "opponent_active_pokemon", []) or [] if mon)
            score = 1.6 if ally_speed <= opp_speed else 0.15
        elif move_id in speed_control_moves:
            score = 1.0 + 0.3 * opponents_alive
        elif move_id in guard_moves:
            score = 0.55 + threat["threat"] * 0.18
        elif move.heal > 0:
            score = move.heal * (1.1 + max(0.0, 0.75 - float(active.current_hp_fraction or 0.0)))
        elif move.self_boost:
            score = sum(v for v in move.self_boost.values() if v > 0) * 0.35
        elif target_mon is not None and target_mon not in allies and move.status is not None:
            score = 0.35
        elif move.category == MoveCategory.STATUS:
            score = -0.25

        return score

    def _score_double_switch_order(self, battle, slot_index, switch_mon):
        if switch_mon is None:
            return -5.0
        threat = self._estimate_double_incoming_threat_snapshot(battle, slot_index, switch_mon)
        pressure = self._estimate_double_counter_pressure(battle, slot_index, switch_mon)
        current_active = (getattr(battle, "active_pokemon", []) or [None, None])[slot_index]
        current_threat = (
            self._estimate_double_incoming_threat_snapshot(battle, slot_index, current_active)
            if current_active is not None
            else {"threat": 0.0, "ko_risk": 0.0}
        )
        score = pressure * 0.48 - threat["threat"] * 0.82 - threat["ko_risk"] * 1.7
        if current_threat["ko_risk"] >= 0.45 and threat["ko_risk"] < current_threat["ko_risk"]:
            score += 0.65
        if float(getattr(switch_mon, "current_hp_fraction", 1.0) or 0.0) < 0.3:
            score -= 0.5
        return score

    def _score_double_move_order(self, battle, slot_index, order):
        active = (getattr(battle, "active_pokemon", []) or [None, None])[slot_index]
        move = getattr(order, "order", None)
        if active is None or active.fainted or not isinstance(move, Move):
            return -5.0

        target_mon = self._resolve_double_target_mon(battle, getattr(order, "move_target", 0))
        if target_mon is None or target_mon in (getattr(battle, "active_pokemon", []) or []):
            return self._score_double_support_order(battle, slot_index, order, active, target_mon)

        opponents = list(getattr(battle, "opponent_active_pokemon", []) or [])
        try:
            opp_index = opponents.index(target_mon)
        except ValueError:
            opp_index = 0
        attacker_id = self._get_team_identifier(battle.team, active)
        defender_id = self._get_team_identifier(battle.opponent_team, target_mon)
        if not attacker_id or not defender_id:
            return -2.5

        try:
            pseudo_battle = PseudoBattle(battle, slot_index, opp_index)
            base_eval = self._estimate_move_value(
                pseudo_battle, move, active, target_mon, attacker_id, defender_id
            )
        except Exception:
            return -2.0

        best_eval = dict(base_eval)
        if getattr(order, "mega", False):
            mega_eval = self._estimate_mega_value(move, active, base_eval)
            if mega_eval:
                best_eval = mega_eval
        if getattr(order, "z_move", False):
            z_eval = self._estimate_z_value(move, base_eval)
            if z_eval:
                best_eval = z_eval
        if getattr(order, "terastallize", False):
            tera_eval = self._estimate_tera_value(
                pseudo_battle,
                move,
                active,
                target_mon,
                attacker_id,
                defender_id,
                base_eval,
                active_threat=self._estimate_double_incoming_threat_snapshot(battle, slot_index, active),
            )
            if tera_eval:
                best_eval = tera_eval

        score = best_eval["score"]
        move_id = move.id
        alive_targets = sum(1 for mon in opponents if mon and not mon.fainted)
        if move.target in {Target.ALL_ADJACENT_FOES, Target.ALL_ADJACENT, Target.ALL} and alive_targets >= 2:
            score += 0.8
        if move_id == "fakeout":
            score += 1.35 if battle.turn <= 2 else 0.2
        if move_id in {"icywind", "electroweb", "snarl", "breaking swipe"}:
            score += 0.55 + 0.15 * max(0, alive_targets - 1)
        if move.priority > 0 and best_eval["possible_ko"]:
            score += 0.2
        return score

    def _score_double_single_order(self, battle, slot_index, order):
        if isinstance(order, PassBattleOrder):
            return -0.35
        if isinstance(order, DefaultBattleOrder):
            return -1.5
        if isinstance(getattr(order, "order", None), Move):
            return self._score_double_move_order(battle, slot_index, order)
        return self._score_double_switch_order(battle, slot_index, getattr(order, "order", None))

    def _score_double_combo(self, battle, double_order):
        score = 0.0
        first = getattr(double_order, "first_order", None)
        second = getattr(double_order, "second_order", None)
        if first is None or second is None:
            return score

        first_move = getattr(first, "order", None)
        second_move = getattr(second, "order", None)
        first_target = getattr(first, "move_target", 0)
        second_target = getattr(second, "move_target", 0)
        protect_moves = {
            "protect",
            "detect",
            "kingsshield",
            "spikyshield",
            "banefulbunker",
            "obstruct",
            "silktrap",
            "burningbulwark",
        }

        if isinstance(first_move, Move) and isinstance(second_move, Move):
            if first_target > 0 and first_target == second_target:
                score += 0.3
            if first_move.id == "helpinghand" and second_target > 0 and second_move.category != MoveCategory.STATUS:
                score += 0.9
            if second_move.id == "helpinghand" and first_target > 0 and first_move.category != MoveCategory.STATUS:
                score += 0.9
            if first_move.id in {"followme", "ragepowder"} and second_target > 0:
                score += 0.35
            if second_move.id in {"followme", "ragepowder"} and first_target > 0:
                score += 0.35
            if first_move.id in protect_moves and second_move.id in protect_moves:
                score -= 0.9
        return score

    def _choose_double_battle_order(self, battle):
        try:
            slot_orders = battle.valid_orders
            if not slot_orders:
                return self.choose_random_doubles_move(battle)
            first_orders = slot_orders[0] if len(slot_orders) > 0 else []
            second_orders = slot_orders[1] if len(slot_orders) > 1 else []
            combined_orders = DoubleBattleOrder.join_orders(first_orders, second_orders)
            if not combined_orders:
                return self.choose_random_doubles_move(battle)
            first_scores = {order.message: self._score_double_single_order(battle, 0, order) for order in first_orders}
            second_scores = {order.message: self._score_double_single_order(battle, 1, order) for order in second_orders}
            best_order = max(
                combined_orders,
                key=lambda order: first_scores.get(order.first_order.message, -9.0)
                + second_scores.get(order.second_order.message, -9.0)
                + self._score_double_combo(battle, order),
            )
            return best_order
        except Exception:
            return self.choose_random_doubles_move(battle)

    def _get_smogon_profile(self, battle, pokemon):
        species_id = to_id_str(getattr(pokemon, "species", "") or getattr(pokemon, "name", ""))
        if not species_id:
            return None
        data = _fetch_smogon_moveset_data(self._battle_format_for_lookup(battle))
        if not data:
            return None
        return data["pokemon"].get(species_id)

    def _ensure_numeric_stats(self, pokemon):
        stats = dict(pokemon.stats)
        defaults = {"hp": pokemon.max_hp or 100, **pokemon.base_stats}
        changed = False
        for stat in ("hp", "atk", "def", "spa", "spd", "spe"):
            if not isinstance(stats.get(stat), (int, float)):
                stats[stat] = defaults.get(stat, 100)
                changed = True
        if changed:
            pokemon.stats = stats

    def _resolve_mega_species(self, active):
        try:
            species_id = active.species
            mega_species = species_id if species_id.endswith("mega") else f"{species_id}mega"
            if mega_species in active._data.pokedex:
                return mega_species
            stone = active.item or ""
            if stone and stone[-1] in "xy":
                mega_species_xy = mega_species + stone[-1].lower()
                if mega_species_xy in active._data.pokedex:
                    return mega_species_xy
        except Exception:
            return None
        return None

    def _score_damage_profile(self, dmg_min, dmg_max, current_hp, max_hp):
        avg_damage = (float(dmg_min) + float(dmg_max)) / 2.0
        damage_ratio_current = avg_damage / current_hp
        damage_ratio_max = avg_damage / max_hp
        guaranteed_ko = float(dmg_min) >= current_hp
        possible_ko = float(dmg_max) >= current_hp
        score = min(damage_ratio_current, 2.5) * 2.6 + min(damage_ratio_max, 1.5)
        if guaranteed_ko:
            score += 4.5
        elif possible_ko:
            score += 2.2
        return {
            "dmg_min": float(dmg_min),
            "dmg_max": float(dmg_max),
            "avg_damage": avg_damage,
            "current_hp": current_hp,
            "max_hp": max_hp,
            "damage_ratio_current": damage_ratio_current,
            "damage_ratio_max": damage_ratio_max,
            "guaranteed_ko": guaranteed_ko,
            "possible_ko": possible_ko,
            "score": score,
        }

    def _estimate_move_value(self, battle, move, active, opp, attacker_id, defender_id):
        try:
            self._ensure_numeric_stats(active)
            self._ensure_numeric_stats(opp)
            dmg_min, dmg_max = calculate_damage(attacker_id, defender_id, move, battle)
        except Exception:
            try:
                mult = float(move.type.damage_multiplier(*opp.types))
            except Exception:
                mult = 1.0
            stab = 1.5 if move.type in active.types else 1.0
            approx = (move.base_power or 0.0) * mult * stab * max(move.accuracy, 0.6) / 10.0
            dmg_min, dmg_max = approx * 0.85, approx

        current_hp = max(float(opp.current_hp or 0), 1.0)
        max_hp = max(float(opp.max_hp or current_hp), current_hp, 1.0)
        profile = self._score_damage_profile(dmg_min, dmg_max, current_hp, max_hp)
        avg_damage = profile["avg_damage"]
        damage_ratio_current = profile["damage_ratio_current"]
        possible_ko = profile["possible_ko"]
        score = profile["score"]

        if move.priority > 0:
            score += 0.35 * move.priority
        if move.drain > 0:
            score += move.drain * min(damage_ratio_current, 1.0)
        if move.heal > 0 and active.current_hp_fraction < 0.7:
            score += move.heal * 0.8
        if move.status is not None and not possible_ko:
            score += 0.3
        if move.force_switch:
            score += 0.25

        positive_self_boost = 0
        negative_self_boost = 0
        if move.self_boost:
            positive_self_boost = sum(v for v in move.self_boost.values() if v > 0)
            negative_self_boost = sum(-v for v in move.self_boost.values() if v < 0)
        if positive_self_boost and not possible_ko:
            score += positive_self_boost * 0.25

        penalty = 0.0
        if negative_self_boost:
            overkill = max(0.0, avg_damage - current_hp) / current_hp
            penalty += negative_self_boost * (0.8 + min(overkill, 1.0))
        if move.recoil > 0:
            penalty += move.recoil * min(damage_ratio_current, 1.25) * 1.2
        if move.self_destruct:
            penalty += 2.5
        if move.accuracy < 0.999:
            penalty += (1.0 - move.accuracy) * (1.6 if possible_ko else 0.8)
        if move.category == MoveCategory.STATUS and move.heal <= 0 and move.self_boost is None:
            penalty += 0.6

        score -= penalty
        return {
            **profile,
            "score": score,
            "mega": False,
            "z_move": False,
            "tera": False,
        }

    def _estimate_mega_value(self, move, active, base_eval):
        mega_species = self._resolve_mega_species(active)
        if not mega_species or move.category == MoveCategory.STATUS:
            return None

        mega_stats = active._data.pokedex[mega_species]["baseStats"]
        normal_stats = active.base_stats
        score = base_eval["score"]
        offensive_stat = "atk" if move.category == MoveCategory.PHYSICAL else "spa"
        offensive_gain = (mega_stats.get(offensive_stat, 0) - normal_stats.get(offensive_stat, 0)) / 35.0
        speed_gain = (mega_stats.get("spe", 0) - normal_stats.get("spe", 0)) / 45.0
        bulk_gain = (
            (mega_stats.get("def", 0) - normal_stats.get("def", 0))
            + (mega_stats.get("spd", 0) - normal_stats.get("spd", 0))
        ) / 90.0

        score += max(0.0, offensive_gain) * 0.65
        if move.priority == 0:
            score += max(0.0, speed_gain) * 0.35
        if active.current_hp_fraction < 0.55:
            score += max(0.0, bulk_gain) * 0.25
        if base_eval["guaranteed_ko"]:
            score += 0.1
        elif base_eval["possible_ko"]:
            score += 0.25
        if move.self_switch:
            score -= 0.35

        return {
            **base_eval,
            "score": score,
            "mega": True,
            "z_move": False,
            "tera": False,
        }

    def _estimate_z_value(self, move, base_eval):
        if move.z_move_power <= 0:
            score = base_eval["score"]
            if move.z_move_boost:
                score += sum(v for v in move.z_move_boost.values() if v > 0) * 0.35
            elif move.z_move_effect:
                score += 0.6
            else:
                return None
            return {
                **base_eval,
                "score": score - 0.25,
                "mega": False,
                "z_move": True,
                "tera": False,
            }

        ratio = move.z_move_power / max(float(move.base_power or 1.0), 1.0)
        ratio = float(np.clip(ratio, 1.0, 3.0))
        z_profile = self._score_damage_profile(
            base_eval["dmg_min"] * ratio,
            base_eval["dmg_max"] * ratio,
            base_eval["current_hp"],
            base_eval["max_hp"],
        )
        score = z_profile["score"]
        if z_profile["guaranteed_ko"] and not base_eval["guaranteed_ko"]:
            score += 1.3
        elif z_profile["possible_ko"] and not base_eval["possible_ko"]:
            score += 0.7
        if move.priority > 0:
            score += 0.2 * move.priority
        score -= 0.3
        return {
            **z_profile,
            "score": score,
            "mega": False,
            "z_move": True,
            "tera": False,
        }

    def _can_use_tera(self, battle, active):
        can_tera = getattr(battle, "can_tera", False)
        if isinstance(can_tera, (list, tuple)):
            try:
                active_group = list(getattr(battle, "active_pokemon", []) or [])
                slot_index = active_group.index(active)
                can_tera = can_tera[slot_index]
            except Exception:
                can_tera = any(can_tera)
        return bool(
            can_tera
            and active
            and not getattr(active, "is_terastallized", False)
            and getattr(active, "tera_type", None) is not None
        )

    @contextmanager
    def _temporary_tera_state(self, pokemon):
        if pokemon is None or pokemon.tera_type is None:
            yield False
            return
        prev_terastallized = pokemon._terastallized
        prev_terastallized_type = pokemon._terastallized_type
        prev_temporary_types = list(pokemon._temporary_types)
        pokemon._terastallized = True
        pokemon._terastallized_type = pokemon.tera_type
        pokemon._temporary_types = []
        try:
            yield True
        finally:
            pokemon._terastallized = prev_terastallized
            pokemon._terastallized_type = prev_terastallized_type
            pokemon._temporary_types = prev_temporary_types

    def _estimate_tera_value(
        self,
        battle,
        move,
        active,
        opp,
        attacker_id,
        defender_id,
        base_eval,
        move_pool=None,
        active_threat=None,
    ):
        if not self._can_use_tera(battle, active):
            return None

        with self._temporary_tera_state(active) as applied:
            if not applied:
                return None
            tera_eval = self._estimate_move_value(battle, move, active, opp, attacker_id, defender_id)
            tera_threat = None
            if move_pool is not None or opp is not None:
                tera_threat = self._estimate_incoming_threat(
                    battle,
                    opp,
                    active,
                    defender_id,
                    attacker_id,
                    move_pool=move_pool,
                )

        score = tera_eval["score"]
        if tera_eval["guaranteed_ko"] and not base_eval["guaranteed_ko"]:
            score += 1.15
        elif tera_eval["possible_ko"] and not base_eval["possible_ko"]:
            score += 0.55
        elif tera_eval["damage_ratio_current"] > base_eval["damage_ratio_current"] + 0.18:
            score += 0.25

        base_threat = active_threat
        if base_threat is None and opp is not None:
            base_threat = self._estimate_incoming_threat(
                battle,
                opp,
                active,
                defender_id,
                attacker_id,
                move_pool=move_pool,
            )
        if base_threat and tera_threat:
            risk_drop = max(0.0, base_threat["ko_risk"] - tera_threat["ko_risk"])
            threat_drop = base_threat["threat"] - tera_threat["threat"]
            if risk_drop > 0:
                score += risk_drop * (3.2 if active.current_hp_fraction < 0.55 else 2.4)
            if threat_drop > 0:
                score += min(threat_drop, 3.5) * 0.45
            elif threat_drop < -0.6:
                score += max(threat_drop, -2.0) * 0.5
            if base_threat["ko_risk"] >= 0.45 and tera_threat["ko_risk"] <= 0.2:
                score += 1.1

        if (
            tera_eval["guaranteed_ko"] == base_eval["guaranteed_ko"]
            and tera_eval["possible_ko"] == base_eval["possible_ko"]
            and (not base_threat or not tera_threat or tera_threat["threat"] >= base_threat["threat"] - 0.35)
        ):
            score -= 0.45

        return {
            **tera_eval,
            "score": score,
            "mega": False,
            "z_move": False,
            "tera": True,
        }

    def _build_opponent_move_pool(self, battle, opp):
        move_candidates = {}

        def register_move(move, weight, source):
            if move is None:
                return
            weight = max(float(weight or 0.0), 0.05)
            entry = move_candidates.get(move.id)
            if entry:
                entry["weight"] = max(entry["weight"], weight)
                if source not in entry["sources"]:
                    entry["sources"].append(source)
                return
            move_candidates[move.id] = {
                "move": move,
                "weight": weight,
                "sources": [source],
            }

        revealed_moves = list(getattr(opp, "moves", {}).values())
        for move in revealed_moves:
            register_move(move, 1.0, "revealed")

        profile = self._get_smogon_profile(battle, opp)
        remaining_slots = max(0, 4 - len(move_candidates))
        if profile and remaining_slots > 0:
            for move_info in profile.get("moves", []):
                if move_info["id"] in move_candidates:
                    continue
                try:
                    smogon_move = Move(move_info["id"], battle.gen)
                except Exception:
                    continue
                register_move(smogon_move, move_info.get("usage", 0.0) / 100.0, "smogon")
                remaining_slots -= 1
                if remaining_slots <= 0:
                    break

        candidates = sorted(move_candidates.values(), key=lambda item: item["weight"], reverse=True)[:4]
        total_weight = sum(item["weight"] for item in candidates) or 1.0
        for item in candidates:
            item["probability"] = item["weight"] / total_weight
        return candidates

    def _estimate_incoming_move_value(self, battle, move, attacker, target, attacker_id, defender_id):
        try:
            self._ensure_numeric_stats(attacker)
            self._ensure_numeric_stats(target)
            dmg_min, dmg_max = calculate_damage(attacker_id, defender_id, move, battle)
        except Exception:
            try:
                mult = float(move.type.damage_multiplier(*target.types))
            except Exception:
                mult = 1.0
            stab = 1.5 if move.type in attacker.types else 1.0
            approx = (move.base_power or 0.0) * mult * stab * max(move.accuracy, 0.6) / 10.0
            dmg_min, dmg_max = approx * 0.85, approx

        current_hp = max(float(target.current_hp or 0), 1.0)
        max_hp = max(float(target.max_hp or current_hp), current_hp, 1.0)
        profile = self._score_damage_profile(dmg_min, dmg_max, current_hp, max_hp)
        score = profile["score"]

        if move.priority > 0:
            score += 0.25 * move.priority
        if move.status is not None and not profile["possible_ko"]:
            score += 0.45
        if move.force_switch:
            score += 0.35
        if move.self_boost:
            score += sum(v for v in move.self_boost.values() if v > 0) * 0.2
        if move.heal > 0:
            score += move.heal * 0.5
        if move.category == MoveCategory.STATUS and move.status is None and move.self_boost is None and move.heal <= 0:
            score -= 0.35
        if move.accuracy < 0.9 and not profile["possible_ko"]:
            score -= (1.0 - move.accuracy) * 0.6

        return {
            **profile,
            "score": score,
        }

    def _estimate_incoming_threat(self, battle, opp, target, attacker_id, defender_id, move_pool=None):
        move_pool = move_pool or self._build_opponent_move_pool(battle, opp)
        if not move_pool:
            return {
                "threat": 0.0,
                "expected": 0.0,
                "max_score": 0.0,
                "ko_risk": 0.0,
                "top_move": None,
            }

        expected = 0.0
        max_score = 0.0
        ko_risk = 0.0
        top_move = None
        top_score = -999.0

        for item in move_pool:
            move_eval = self._estimate_incoming_move_value(
                battle, item["move"], opp, target, attacker_id, defender_id
            )
            expected += move_eval["score"] * item["probability"]
            max_score = max(max_score, move_eval["score"])
            if move_eval["score"] > top_score:
                top_score = move_eval["score"]
                top_move = item["move"].id
            if move_eval["guaranteed_ko"]:
                ko_risk += item["probability"]
            elif move_eval["possible_ko"]:
                ko_risk += item["probability"] * 0.6

        return {
            "threat": expected * 0.8 + max_score * 0.35,
            "expected": expected,
            "max_score": max_score,
            "ko_risk": min(1.0, ko_risk),
            "top_move": top_move,
        }

    def _estimate_counter_pressure(self, battle, attacker, defender, attacker_id, defender_id):
        moves = list(getattr(attacker, "moves", {}).values())
        if not moves:
            return 0.0
        best_score = 0.0
        for move in moves:
            try:
                move_eval = self._estimate_move_value(battle, move, attacker, defender, attacker_id, defender_id)
            except Exception:
                continue
            best_score = max(best_score, move_eval["score"])
        return best_score

    def _list_opponent_switch_targets(self, battle, opp):
        targets = []
        for ident, mon in battle.opponent_team.items():
            if mon is opp or mon.fainted:
                continue
            if not mon.revealed and not battle.teampreview:
                continue
            targets.append((ident, mon))
        return targets

    def _predict_opponent_switch(self, battle, active, opp, attacker_id, defender_id, move_plans):
        if not move_plans or battle.force_switch:
            return None

        current_best = max((plan["score"] for plan in move_plans), default=0.0)
        current_ko = any(plan["guaranteed_ko"] for plan in move_plans)
        current_possible_ko = any(plan["possible_ko"] for plan in move_plans)
        if current_best < 2.4 and not current_possible_ko:
            return None

        best_candidate = None
        for target_id, target in self._list_opponent_switch_targets(battle, opp):
            target_move_plans = self._build_move_plans(battle, active, target, attacker_id, target_id)
            if not target_move_plans:
                continue
            target_best = max(plan["score"] for plan in target_move_plans)
            defensive_relief = max(0.0, current_best - target_best)
            if current_ko and not any(plan["guaranteed_ko"] for plan in target_move_plans):
                defensive_relief += 1.6
            hp_buffer = min(float(target.current_hp_fraction or 0.0), 1.0) * 0.6
            switch_in_threat = self._estimate_incoming_threat(
                battle, target, active, target_id, attacker_id
            )
            switch_score = defensive_relief * 1.2 + switch_in_threat["threat"] * 0.35 + hp_buffer
            if best_candidate is None or switch_score > best_candidate["score"]:
                best_candidate = {
                    "target_id": target_id,
                    "target": target,
                    "score": switch_score,
                    "defensive_relief": defensive_relief,
                    "counter_threat": switch_in_threat["threat"],
                    "move_plans": target_move_plans,
                }

        if not best_candidate:
            return None

        switch_likelihood = 0.0
        if current_ko:
            switch_likelihood += 0.38
        elif current_possible_ko:
            switch_likelihood += 0.18
        switch_likelihood += min(best_candidate["defensive_relief"] / 4.0, 0.35)
        switch_likelihood += min(best_candidate["counter_threat"] / 8.0, 0.18)
        switch_likelihood += 0.06 if battle.turn >= 4 else 0.0
        switch_likelihood = float(np.clip(switch_likelihood, 0.0, 0.78))

        call_rate = min(self._call_rate + switch_likelihood * 0.25, 0.42)
        if switch_likelihood < 0.32 or np.random.random() >= call_rate:
            return None

        return {
            **best_candidate,
            "switch_likelihood": switch_likelihood,
            "call_rate": call_rate,
        }

    def _apply_switch_call_bias(self, bias, move_plans, switch_call):
        if not switch_call:
            return bias

        target_plans = switch_call["move_plans"]
        confidence = switch_call["switch_likelihood"]
        for i, current_plan in enumerate(move_plans[:len(target_plans)]):
            target_plan = target_plans[i]
            delta = target_plan["score"] - current_plan["score"]
            if delta > 0:
                bias[i] += min(delta, 3.0) * (0.28 + confidence * 0.35)
            else:
                penalty = min(abs(delta), 2.0) * (0.08 + confidence * 0.16)
                if current_plan["guaranteed_ko"] and not target_plan["guaranteed_ko"]:
                    penalty *= 0.45
                bias[i] -= penalty

            if target_plan["guaranteed_ko"] and not current_plan["guaranteed_ko"]:
                bias[i] += 0.85 * confidence
            elif current_plan["guaranteed_ko"] and not target_plan["guaranteed_ko"]:
                bias[i] -= 0.22 * confidence

        return bias

    def _build_move_plans(
        self,
        battle,
        active,
        opp,
        attacker_id,
        defender_id,
        move_pool=None,
        active_threat=None,
    ):
        plans = []
        z_move_ids = {move.id for move in getattr(active, "available_z_moves", [])}
        for move in list(battle.available_moves)[:4]:
            base_eval = self._estimate_move_value(battle, move, active, opp, attacker_id, defender_id)
            best_eval = dict(base_eval)
            if battle.can_mega_evolve:
                mega_eval = self._estimate_mega_value(move, active, base_eval)
                if mega_eval and mega_eval["score"] > best_eval["score"]:
                    best_eval = mega_eval
            if battle.can_z_move and move.id in z_move_ids:
                z_eval = self._estimate_z_value(move, base_eval)
                if z_eval and z_eval["score"] > best_eval["score"]:
                    best_eval = z_eval
            if self._can_use_tera(battle, active):
                tera_eval = self._estimate_tera_value(
                    battle,
                    move,
                    active,
                    opp,
                    attacker_id,
                    defender_id,
                    base_eval,
                    move_pool=move_pool,
                    active_threat=active_threat,
                )
                if tera_eval and tera_eval["score"] > best_eval["score"]:
                    best_eval = tera_eval
            plans.append(best_eval)
        return plans

    def _type_chart_action_bias(self, battle):
        bias = np.zeros(10, dtype=np.float32)
        active = battle.active_pokemon
        opp = battle.opponent_active_pokemon
        if not active or not opp or isinstance(active, (list, tuple)) or isinstance(opp, (list, tuple)):
            return bias, []

        attacker_id, defender_id = self._get_active_identifiers(battle, active, opp)
        if attacker_id and defender_id:
            opponent_pool = self._build_opponent_move_pool(battle, opp)
            active_threat = self._estimate_incoming_threat(
                battle, opp, active, defender_id, attacker_id, move_pool=opponent_pool
            )
            move_plans = self._build_move_plans(
                battle,
                active,
                opp,
                attacker_id,
                defender_id,
                move_pool=opponent_pool,
                active_threat=active_threat,
            )
            best_score = -999.0
            has_clean_ko = False
            for i, plan in enumerate(move_plans):
                bias[i] = plan["score"]
                best_score = max(best_score, plan["score"])
                has_clean_ko = has_clean_ko or plan["guaranteed_ko"]

            switch_call = self._predict_opponent_switch(
                battle, active, opp, attacker_id, defender_id, move_plans
            )
            bias = self._apply_switch_call_bias(bias, move_plans, switch_call)

            switches = list(battle.available_switches)
            if switches:
                for i, switch in enumerate(switches[:6]):
                    switch_id = self._get_team_identifier(battle.team, switch)
                    if not switch_id:
                        continue
                    switch_threat = self._estimate_incoming_threat(
                        battle, opp, switch, defender_id, switch_id, move_pool=opponent_pool
                    )
                    counter_pressure = self._estimate_counter_pressure(
                        battle, switch, opp, switch_id, defender_id
                    )
                    bias[4 + i] = counter_pressure * 0.45 - switch_threat["threat"] * 0.95
                    if switch_threat["ko_risk"] >= 0.5:
                        bias[4 + i] -= 0.8
                    elif switch_threat["threat"] <= active_threat["threat"] * 0.7:
                        bias[4 + i] += 0.35

                if has_clean_ko:
                    bias[4:10] -= 0.8
                elif best_score < 1.0:
                    bias[4:10] += 0.45
                if active_threat["ko_risk"] >= 0.45 and not has_clean_ko:
                    bias[4:10] += 0.8
                    for i, plan in enumerate(move_plans):
                        if not plan["guaranteed_ko"]:
                            bias[i] -= 0.55
                elif active_threat["threat"] >= 3.0 and best_score < active_threat["threat"]:
                    bias[4:10] += 0.4
                    for i, plan in enumerate(move_plans):
                        if plan["score"] < 4.0:
                            bias[i] -= 0.3
            return np.clip(bias, -4.0, 6.0), move_plans

        best_multiplier = 1.0
        for i, move in enumerate(list(battle.available_moves)[:4]):
            base_power = float(move.base_power or 0.0)
            if base_power <= 0:
                continue
            try:
                multiplier = float(move.type.damage_multiplier(*opp.types))
            except Exception:
                multiplier = 1.0
            best_multiplier = max(best_multiplier, multiplier)
            if multiplier <= 0:
                score = -3.0
            else:
                score = float(np.clip(np.log2(multiplier), -2.0, 2.0))
            try:
                if move.type in active.types:
                    score += 0.25
            except Exception:
                pass
            score += min(base_power / 180.0, 0.35)
            bias[i] = score * 0.9

        if list(battle.available_switches):
            if best_multiplier <= 0:
                bias[4:10] = 0.9
            elif best_multiplier <= 0.5:
                bias[4:10] = 0.35

        return bias, []

    def _tactical_override_action(self, battle, action_bias):
        move_count = min(4, len(list(battle.available_moves)))
        if move_count <= 0:
            return None
        ranked = sorted(((float(action_bias[i]), i) for i in range(move_count)), reverse=True)
        best_score, best_action = ranked[0]
        second_score = ranked[1][0] if len(ranked) > 1 else -999.0
        if best_score >= 4.0 and (best_score - second_score) >= 1.0:
            return best_action
        return None

    async def _handle_battle_message(self, split_messages):
        await super()._handle_battle_message(split_messages)
        battle_ref = split_messages[0][0][1:] if split_messages and split_messages[0] else ""
        battle = self.battles.get(battle_ref)
        if battle is None:
            return
        await self._handle_chat_commands(battle, split_messages)

    async def choose_move(self, battle):
        await self._maybe_send_intro_message(battle)
        if self._is_double_battle(battle):
            return self._choose_double_battle_order(battle)
        obs    = embed_battle(battle)
        action_bias, move_plans = self._type_chart_action_bias(battle)
        forced_action = self._tactical_override_action(battle, action_bias)
        if forced_action is not None:
            action = forced_action
        else:
            action, _, _ = self.policy.get_action(obs, action_bias=action_bias)
            opp_for_mult = battle.opponent_active_pokemon
            move_count = min(4, len(move_plans))
            if move_count > 0 and action < move_count:
                best_action = max(range(move_count), key=lambda i: move_plans[i]["score"])
                chosen_plan = move_plans[action]
                best_plan = move_plans[best_action]

                # Guardrail: avoid obviously bad sampled moves when a much stronger line exists.
                score_gap = best_plan["score"] - chosen_plan["score"]
                if score_gap >= 1.4 and not chosen_plan.get("guaranteed_ko", False):
                    chosen_mult = 1.0
                    best_mult = 1.0
                    moves_for_mult = list(battle.available_moves)
                    if opp_for_mult and action < len(moves_for_mult) and best_action < len(moves_for_mult):
                        try:
                            chosen_mult = float(moves_for_mult[action].type.damage_multiplier(*opp_for_mult.types))
                        except Exception:
                            chosen_mult = 1.0
                        try:
                            best_mult = float(moves_for_mult[best_action].type.damage_multiplier(*opp_for_mult.types))
                        except Exception:
                            best_mult = 1.0
                    if chosen_mult <= 0.5 and best_mult >= 1.5:
                        action = best_action
                    elif chosen_plan["score"] < 1.0 and best_plan["score"] >= 2.0:
                        action = best_action
        a = battle.active_pokemon
        o = battle.opponent_active_pokemon
        curr_ally_hp = a.current_hp_fraction if a else 0.0
        curr_opp_hp  = o.current_hp_fraction if o else 0.0
        curr_ally_ko = sum(1 for p in battle.team.values() if p.fainted)
        curr_opp_ko  = sum(1 for p in battle.opponent_team.values() if p.fainted)
        reward  = (self._prev_opp_hp  - curr_opp_hp)  * 3.0
        reward -= (self._prev_ally_hp - curr_ally_hp)  * 1.5
        reward += (curr_opp_ko  - self._prev_opp_ko)   * 2.0
        reward -= (curr_ally_ko - self._prev_ally_ko)   * 1.5
        if battle.finished:
            reward += 15.0 if battle.won else -15.0
        self._prev_ally_hp = curr_ally_hp
        self._prev_opp_hp  = curr_opp_hp
        self._prev_ally_ko = curr_ally_ko
        self._prev_opp_ko  = curr_opp_ko
        self.trajectory.append((obs, action, reward, battle.finished))
        moves    = list(battle.available_moves)
        switches = list(battle.available_switches)
        if action < 4 and action < len(moves):
            plan = move_plans[action] if action < len(move_plans) else {}
            return self.create_order(
                moves[action],
                mega=bool(plan.get("mega")),
                z_move=bool(plan.get("z_move")),
                terastallize=bool(plan.get("tera")),
            )
        if action >= 4 and (action-4) < len(switches):
            return self.create_order(switches[action-4])
        if moves:    return self.create_order(moves[0])
        if switches: return self.create_order(switches[0])
        return ForfeitBattleOrder()

# ══════════════════════════════════════════════════════════════
#  MISE A JOUR DU RESEAU
# ══════════════════════════════════════════════════════════════

def update_policy(policy, optimizer, trajectory, gamma=0.99):
    if not trajectory: return 0.0
    returns = []
    G = 0.0
    for _, _, r, done in reversed(trajectory):
        if done: G = 0.0
        G = r + gamma * G
        returns.insert(0, G)
    returns = torch.FloatTensor(returns)
    if returns.std() > 1e-6:
        returns = (returns - returns.mean()) / (returns.std() + 1e-8)
    obs_batch    = torch.FloatTensor(np.array([t[0] for t in trajectory]))
    action_batch = torch.LongTensor([t[1] for t in trajectory])
    logits, values = policy(obs_batch)
    probs     = torch.softmax(logits, dim=-1)
    log_probs = torch.log(probs.gather(1, action_batch.unsqueeze(1)).squeeze(1) + 1e-8)
    advantage = returns - values.squeeze(1).detach()
    actor_loss  = -(log_probs * advantage).mean()
    critic_loss = nn.MSELoss()(values.squeeze(1), returns)
    entropy     = -(probs * torch.log(probs + 1e-8)).sum(dim=1).mean()
    loss = actor_loss + 0.5 * critic_loss - 0.01 * entropy
    optimizer.zero_grad()
    loss.backward()
    nn.utils.clip_grad_norm_(policy.parameters(), 0.5)
    optimizer.step()
    return loss.item()

# ══════════════════════════════════════════════════════════════
#  SAUVEGARDE D'URGENCE
# ══════════════════════════════════════════════════════════════

_policy_ref = None

def _save_and_exit(sig=None, frame=None):
    print("\nArret - Sauvegarde...", flush=True)
    TRAIN_STATE["running"]   = False
    TRAIN_STATE["stop_flag"] = False
    _save_state()
    if _policy_ref:
        p = CONFIG["model_dir"] / "iaasuka_v2_local_FINAL.pt"
        torch.save(_policy_ref.state_dict(), str(p))
        print(f"Sauvegarde -> {p}", flush=True)
    sys.exit(0)

def _install_signal_handlers():
    signal.signal(signal.SIGINT,  _save_and_exit)
    signal.signal(signal.SIGTERM, _save_and_exit)
    if hasattr(signal, "SIGBREAK"):  # Windows : CTRL_BREAK_EVENT
        signal.signal(signal.SIGBREAK, _save_and_exit)

def _stop_requested():
    stop_file = CONFIG["stop_file"]
    if stop_file.exists():
        try:
            stop_file.unlink()
        except OSError:
            pass
        return True
    return False

# ══════════════════════════════════════════════════════════════
#  BOUCLE PRINCIPALE
# ══════════════════════════════════════════════════════════════

async def train(n_battles, checkpoint_every, fmt):
    global _policy_ref

    import random, string
    uid = ''.join(random.choices(string.digits, k=4))

    # Charge ou cree le reseau
    policy    = PolicyNet(OBS_SIZE, 10, CONFIG["net_arch"])
    optimizer = optim.Adam(policy.parameters(), lr=CONFIG["lr"])
    _policy_ref = policy

    checkpoints = sorted(CONFIG["model_dir"].glob("*.pt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if checkpoints:
        try:
            policy.load_state_dict(torch.load(str(checkpoints[0]), map_location="cpu", weights_only=True))
            print(f"Cerveau charge : {checkpoints[0].name}", flush=True)
            TRAIN_STATE["checkpoint"] = checkpoints[0].name
        except Exception as e:
            print(f"Nouveau cerveau ({e})")
    else:
        print("Nouveau cerveau cree (256-256-128)")

    # Players
    rl_player = RLPlayer(
        policy=policy,
        battle_format=fmt,
        server_configuration=LocalhostServerConfiguration,
        account_configuration=AccountConfiguration(f"IAASUKA{uid}", None),
        log_level=30,
    )
    opponent_p1 = RandomPlayer(
        battle_format=fmt,
        server_configuration=LocalhostServerConfiguration,
        account_configuration=AccountConfiguration(f"RandBot{uid}", None),
        log_level=30,
    )
    opponent_p2 = MaxBasePowerPlayer(
        battle_format=fmt,
        server_configuration=LocalhostServerConfiguration,
        account_configuration=AccountConfiguration(f"MaxBot{uid}", None),
        log_level=30,
    )
    opponent_p3 = SimpleHeuristicsPlayer(
        battle_format=fmt,
        server_configuration=LocalhostServerConfiguration,
        account_configuration=AccountConfiguration(f"HeurBot{uid}", None),
        log_level=30,
    )

    phase    = 1
    opponent = opponent_p1
    recent   = deque(maxlen=100)
    t0       = time.time()
    total    = 0
    wins     = 0
    all_players = (rl_player, opponent_p1, opponent_p2, opponent_p3)

    # Un ancien drapeau d'arret ne doit pas couper la nouvelle session.
    try:
        CONFIG["stop_file"].unlink()
    except OSError:
        pass

    bot_stats = _load_bot_stats()

    TRAIN_STATE.update({
        "running": True, "phase": 1,
        "phase_name": PHASE_NAMES[1],
        "started_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "stop_flag": False,
    })
    _save_state()

    print(f"\nDemarrage : {n_battles} combats | Ctrl+C = sauvegarde\n", flush=True)
    print("-" * 60, flush=True)

    for i in range(n_battles):
        if _stop_requested():
            print("\nArret demande depuis le site...", flush=True)
            break

        rl_player.reset_trajectory()
        await rl_player.battle_against(opponent, n_battles=1)

        # Resultat
        last = next(reversed(rl_player.battles.values()), None) if rl_player.battles else None
        won  = bool(last and last.won)
        rl_player.finalize_trajectory(last)

        recent.append(1 if won else 0)

        # Apprentissage
        update_policy(policy, optimizer, rl_player.trajectory)

        # Compteurs tenus ici : on vide ensuite l'historique des combats de
        # poke-env, sinon la memoire et le temps par combat augmentent sans fin.
        total += 1
        wins  += 1 if won else 0
        for pl in all_players:
            try:
                pl.reset_battles()
            except Exception:
                pass

        wr_total  = round(wins/total*100, 1) if total else 0
        wr_recent = round(sum(recent)/len(recent)*100, 1) if recent else 0
        elapsed   = int(time.time() - t0)
        speed     = round(total/(elapsed/3600), 0) if elapsed > 5 else 0
        level     = _compute_level(phase, wr_recent)

        # Mise a jour stats par adversaire
        opp_key = "random" if opponent is opponent_p1 else "maxbasepower" if opponent is opponent_p2 else "heuristic"
        bot_stats["by_opponent"][opp_key]["battles"] += 1
        if won: bot_stats["by_opponent"][opp_key]["wins"] += 1
        bot_stats["total_battles"] += 1
        if won: bot_stats["total_wins"] += 1

        # Mise a jour etat global
        TRAIN_STATE.update({
            "phase":         phase,
            "phase_name":    PHASE_NAMES[phase],
            "total_battles": total,
            "total_wins":    wins,
            "wr_global":     wr_total,
            "wr_recent":     wr_recent,
            "level":         level,
            "speed":         int(speed),
            "last_result":   "WIN" if won else "LOSE",
        })
        _save_state()

        print(
            f"[{total:>6}/{n_battles}] {'WIN ' if won else 'LOSE'} | "
            f"WR: {wr_total:5.1f}% | WR100: {wr_recent:5.1f}% | "
            f"Lvl: {level}/100 | vs {PHASE_NAMES[phase][:12]} | {speed:.0f} c/h",
            flush=True,
        )

        # Curriculum
        PHASES_THRESHOLDS = {1: 65, 2: 55, 3: 50, 4: 45}
        if phase in PHASES_THRESHOLDS and len(recent) >= 100:
            if wr_recent >= PHASES_THRESHOLDS[phase]:
                phase += 1
                recent.clear()
                opponent = [None, opponent_p1, opponent_p2, opponent_p2, opponent_p3, opponent_p3][phase]
                print(f"\n*** PHASE {phase} -> {PHASE_NAMES[phase]} ! ***\n", flush=True)
                TRAIN_STATE["phase"]      = phase
                TRAIN_STATE["phase_name"] = PHASE_NAMES[phase]
                _save_state()

        # Mix phases 3 et 4
        if phase == 3:
            opponent = opponent_p2 if (total % 10 < 7) else opponent_p3
        elif phase == 4:
            opponent = opponent_p2 if (total % 10 < 4) else opponent_p3

        # Checkpoint
        if total % checkpoint_every == 0 and total > 0:
            p = CONFIG["model_dir"] / f"iaasuka_v2_local_{total}combats_{wr_total}wr.pt"
            torch.save(policy.state_dict(), str(p))
            TRAIN_STATE["checkpoint"] = p.name
            _save_state()

            # Sauvegarde session puis stats (avant : la session etait ajoutee apres l'ecriture)
            bot_stats["sessions"].append({
                "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "battles": total, "wins": wins,
                "wr": wr_total, "level": level, "phase": phase,
            })
            bot_stats["sessions"] = bot_stats["sessions"][-200:]
            _save_bot_stats(bot_stats)
            print(f"\n  Checkpoint -> {p.name} | Niveau: {level}/100\n", flush=True)

    # Fin
    TRAIN_STATE["running"] = False
    _save_state()
    p = CONFIG["model_dir"] / f"iaasuka_v2_local_FINAL.pt"
    torch.save(policy.state_dict(), str(p))
    _save_bot_stats(bot_stats)
    print(f"\nTermine ! Niveau final : {TRAIN_STATE['level']}/100", flush=True)

# ══════════════════════════════════════════════════════════════
#  MAIN
# ══════════════════════════════════════════════════════════════

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--battles",    type=int, default=CONFIG["n_battles"])
    parser.add_argument("--checkpoint", type=int, default=CONFIG["checkpoint_every"])
    parser.add_argument("--format",     type=str, default=CONFIG["battle_format"])
    args = parser.parse_args()

    print("=" * 60)
    print("  IAASUKA - ENTRAINEMENT LOCAL")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60, flush=True)

    _install_signal_handlers()
    asyncio.run(train(args.battles, args.checkpoint, args.format))

if __name__ == "__main__":
    main()
