"""Encodage d'un combat (simple, gen 9) en vecteur pour le reseau IAASUKA v3.

Actions (13) :
  0-3   attaque i
  4-7   attaque i + gimmick (teracristal, ou mega-evolution en Champions)
  8-12  changer vers le remplacant i
"""

import math

import numpy as np

from poke_env.battle.move_category import MoveCategory
from poke_env.battle.pokemon_type import PokemonType
from poke_env.battle.side_condition import SideCondition
from poke_env.battle.status import Status
from poke_env.battle.weather import Weather
from poke_env.battle.field import Field

N_ACTIONS = 13
MOVE_ACTIONS = range(0, 4)
TERA_ACTIONS = range(4, 8)
SWITCH_ACTIONS = range(8, 13)

TYPES = [t for t in PokemonType if t.name not in ("THREE_QUESTION_MARKS", "STELLAR")]
TYPE_INDEX = {t: i for i, t in enumerate(TYPES)}
N_TYPES = len(TYPES)

STATUSES = [Status.BRN, Status.FRZ, Status.PAR, Status.PSN, Status.SLP, Status.TOX]
WEATHERS = [
    (Weather.SUNNYDAY, Weather.DESOLATELAND),
    (Weather.RAINDANCE, Weather.PRIMORDIALSEA),
    (Weather.SANDSTORM,),
    (Weather.HAIL, Weather.SNOWSCAPE),
]
TERRAINS = [Field.ELECTRIC_TERRAIN, Field.GRASSY_TERRAIN, Field.MISTY_TERRAIN, Field.PSYCHIC_TERRAIN]
BOOST_KEYS = ["atk", "def", "spa", "spd", "spe", "accuracy", "evasion"]
SIDE_KEYS = [
    SideCondition.STEALTH_ROCK, SideCondition.SPIKES, SideCondition.TOXIC_SPIKES,
    SideCondition.STICKY_WEB, SideCondition.REFLECT, SideCondition.LIGHT_SCREEN,
    SideCondition.AURORA_VEIL, SideCondition.TAILWIND,
]
SIDE_MAX = {SideCondition.SPIKES: 3, SideCondition.TOXIC_SPIKES: 2}

PIVOT_MOVES = {"uturn", "voltswitch", "flipturn", "partingshot", "teleport", "chillyreception", "shedtail"}
PROTECT_MOVES = {"protect", "detect", "kingsshield", "spikyshield", "banefulbunker", "silktrap", "burningbulwark", "obstruct"}
HAZARD_MOVES = {"stealthrock", "spikes", "toxicspikes", "stickyweb"}
REMOVAL_MOVES = {"rapidspin", "defog", "tidyup", "mortalspin", "courtchange"}

# Valeurs moyennes des sets "random battle" (IV 31, EV 84).
_RB_IV, _RB_EV = 31, 84


def mv(move, attr, default=None):
    """Lecture tolerante d'un attribut d'attaque (certaines entrees de poke-env sont incompletes)."""
    try:
        value = getattr(move, attr)
    except Exception:
        return default
    return default if value is None else value


def _boost_mult(stage):
    stage = max(-6, min(6, int(stage or 0)))
    return (2 + stage) / 2 if stage >= 0 else 2 / (2 - stage)


def estimate_stat(mon, stat):
    """Stat reelle si connue (nos Pokemon), sinon estimation depuis les stats de base."""
    stats = getattr(mon, "stats", None) or {}
    real = stats.get(stat)
    if real:
        return float(real)
    base = (mon.base_stats or {}).get(stat, 80)
    level = mon.level or 80
    if stat == "hp":
        return math.floor((2 * base + _RB_IV + _RB_EV // 4) * level / 100) + level + 10
    return math.floor((2 * base + _RB_IV + _RB_EV // 4) * level / 100) + 5


def effective_speed(mon, battle=None, side_tailwind=False):
    spe = estimate_stat(mon, "spe") * _boost_mult((mon.boosts or {}).get("spe", 0))
    if mon.status == Status.PAR:
        spe *= 0.5
    if side_tailwind:
        spe *= 2
    return spe


def type_mult(defender, move_type):
    if defender is None or move_type is None:
        return 1.0
    try:
        return float(defender.damage_multiplier(move_type))
    except Exception:
        return 1.0


def move_damage_fraction(move, attacker, defender, tera=False):
    """Fraction (0..~2) des PV max du defenseur retiree en moyenne par l'attaque."""
    if attacker is None or defender is None or move is None:
        return 0.0
    category = mv(move, "category")
    if category is None or category == MoveCategory.STATUS:
        return 0.0
    bp = mv(move, "base_power", 0)
    if bp <= 1:  # attaques a puissance variable, approximation
        bp = 60 if move.id not in ("seismictoss", "nightshade") else 0
        if move.id in ("seismictoss", "nightshade"):
            return min(2.0, (attacker.level or 80) / max(1.0, estimate_stat(defender, "hp")))
    physical = category == MoveCategory.PHYSICAL
    a_key, d_key = ("atk", "def") if physical else ("spa", "spd")
    atk = estimate_stat(attacker, a_key) * _boost_mult((attacker.boosts or {}).get(a_key, 0))
    dfn = estimate_stat(defender, d_key) * _boost_mult((defender.boosts or {}).get(d_key, 0))
    level = attacker.level or 80
    base = ((2 * level / 5 + 2) * bp * atk / max(1.0, dfn)) / 50 + 2
    mtype = mv(move, "type")
    attacker_types = set(attacker.types or [])
    stab = 1.0
    if mtype in attacker_types:
        stab = 1.5
    if tera and attacker.tera_type is not None:
        if mtype == attacker.tera_type:
            stab = 2.0 if mtype in attacker_types else 1.5
    elif attacker.is_terastallized and mtype == attacker.tera_type and mtype in set(attacker.base_types or []):
        stab = 2.0
    mult = type_mult(defender, mtype)
    burn = 0.5 if (physical and attacker.status == Status.BRN and move.id != "facade") else 1.0
    hits = 1.0
    try:
        n_hit = move.n_hit
        if isinstance(n_hit, tuple) and n_hit[1] > 1:
            hits = (n_hit[0] + n_hit[1]) / 2
    except Exception:
        pass
    dmg = base * stab * mult * burn * hits * 0.925 * mv(move, "accuracy", 1.0)
    return float(min(2.0, dmg / max(1.0, estimate_stat(defender, "hp"))))


def threat_from_types(attacker, defender):
    """Degats estimes d'une attaque STAB 90 BP de l'attaquant (coups adverses souvent inconnus)."""
    if attacker is None or defender is None:
        return 0.0
    best = 0.0
    known = [m for m in (attacker.moves or {}).values() if mv(m, "category") not in (None, MoveCategory.STATUS)]
    for m in known:
        best = max(best, move_damage_fraction(m, attacker, defender))
    for t in attacker.types or []:
        best = max(best, _stab_probe(attacker, defender, t))
    return best


def _stab_probe(attacker, defender, mtype):
    atk = max(estimate_stat(attacker, "atk") * _boost_mult((attacker.boosts or {}).get("atk", 0)),
              estimate_stat(attacker, "spa") * _boost_mult((attacker.boosts or {}).get("spa", 0)))
    dfn = min(estimate_stat(defender, "def") * _boost_mult((defender.boosts or {}).get("def", 0)),
              estimate_stat(defender, "spd") * _boost_mult((defender.boosts or {}).get("spd", 0)))
    level = attacker.level or 80
    base = ((2 * level / 5 + 2) * 90 * atk / max(1.0, dfn)) / 50 + 2
    dmg = base * 1.5 * type_mult(defender, mtype) * 0.925
    return float(min(2.0, dmg / max(1.0, estimate_stat(defender, "hp"))))


def _types_onehot(mon, out, offset):
    if mon is None:
        return
    for t in mon.types or []:
        idx = TYPE_INDEX.get(t)
        if idx is not None:
            out[offset + idx] = 1.0


def _mon_block(mon, out, offset):
    """hp, 6 statuts, 7 boosts, types, tera -> 1+6+7+N_TYPES+1"""
    if mon is None:
        return offset + 15 + N_TYPES
    out[offset] = mon.current_hp_fraction or 0.0
    if mon.status in STATUSES:
        out[offset + 1 + STATUSES.index(mon.status)] = 1.0
    for i, k in enumerate(BOOST_KEYS):
        out[offset + 7 + i] = (mon.boosts or {}).get(k, 0) / 6.0
    _types_onehot(mon, out, offset + 14)
    out[offset + 14 + N_TYPES] = 1.0 if mon.is_terastallized else 0.0
    return offset + 15 + N_TYPES


def _side_block(conds, out, offset):
    for i, k in enumerate(SIDE_KEYS):
        v = conds.get(k, 0) if conds else 0
        out[offset + i] = min(1.0, v / SIDE_MAX.get(k, 1)) if v else 0.0
    return offset + len(SIDE_KEYS)


MOVE_FEATS = 16
SWITCH_FEATS = 8
OBS_SIZE = (
    6                      # global
    + 4 + 5                # meteo + terrains/trick room
    + 2 * len(SIDE_KEYS)   # cotes
    + 2 * (15 + N_TYPES)   # actifs
    + 6                    # duel des actifs
    + 4 * MOVE_FEATS
    + 5 * SWITCH_FEATS
)


def can_gimmick(battle):
    """Teracristal (gen 9) ou mega-evolution (Champions) : meme emplacement d'actions."""
    return bool(battle.can_tera or getattr(battle, "can_mega_evolve", False))


def my_mons(battle):
    """Pokemon reellement amenes au combat (BSS : 3 sur 6 apres l'apercu d'equipe)."""
    req = getattr(battle, "_last_request", None) or {}
    idents = {p.get("ident", "") for p in (req.get("side") or {}).get("pokemon", [])}
    mons = list(battle.team.values())
    if idents and not getattr(battle, "teampreview", False):
        picked = [m for k, m in battle.team.items() if k in idents]
        if picked:
            return picked
    return mons


def opp_team_size(battle):
    """Taille de l'equipe adverse au combat (6 en random, 3 en BSS)."""
    role = getattr(battle, "player_role", None)
    sizes = getattr(battle, "_team_size", {}) or {}
    opp = "p2" if role == "p1" else "p1"
    n = sizes.get(opp) or 6
    return max(n, len(battle.opponent_team))


def opp_used_gimmick(battle):
    if getattr(battle, "_opponent_used_mega_evolve", False):
        return True
    return any(m.is_terastallized for m in battle.opponent_team.values())


def embed(battle):
    obs = np.zeros(OBS_SIZE, dtype=np.float32)
    me = battle.active_pokemon
    opp = battle.opponent_active_pokemon
    o = 0

    mine = my_mons(battle)
    n_opp = opp_team_size(battle)
    my_alive = sum(1 for m in mine if not m.fainted)
    opp_known = len(battle.opponent_team)
    opp_fainted = sum(1 for m in battle.opponent_team.values() if m.fainted)
    opp_alive = n_opp - opp_fainted
    my_hp = sum((m.current_hp_fraction or 0) for m in mine)
    opp_hp = sum((m.current_hp_fraction or 0) for m in battle.opponent_team.values()) + max(0, n_opp - opp_known)
    obs[o:o + 6] = [
        min(1.0, battle.turn / 40.0), my_alive / 6, opp_alive / 6,
        (my_hp - opp_hp) / 6, 1.0 if can_gimmick(battle) else 0.0,
        1.0 if opp_used_gimmick(battle) else 0.0,
    ]
    o += 6

    for i, group in enumerate(WEATHERS):
        if any(w in battle.weather for w in group):
            obs[o + i] = 1.0
    o += 4
    for i, t in enumerate(TERRAINS):
        if t in battle.fields:
            obs[o + i] = 1.0
    obs[o + 4] = 1.0 if Field.TRICK_ROOM in battle.fields else 0.0
    o += 5
    o = _side_block(battle.side_conditions, obs, o)
    o = _side_block(battle.opponent_side_conditions, obs, o)
    o = _mon_block(me, obs, o)
    o = _mon_block(opp, obs, o)

    # Duel des actifs
    my_tw = SideCondition.TAILWIND in (battle.side_conditions or {})
    opp_tw = SideCondition.TAILWIND in (battle.opponent_side_conditions or {})
    if me is not None and opp is not None:
        s_me, s_opp = effective_speed(me, side_tailwind=my_tw), effective_speed(opp, side_tailwind=opp_tw)
        faster = s_me > s_opp
        if Field.TRICK_ROOM in battle.fields:
            faster = not faster
        incoming = threat_from_types(opp, me)
        obs[o:o + 6] = [
            1.0 if faster else 0.0,
            math.tanh(math.log(max(1.0, s_me) / max(1.0, s_opp))),
            min(2.0, incoming) / 2,
            1.0 if incoming >= (me.current_hp_fraction or 0) else 0.0,  # risque d'etre KO
            ((me.level or 80) - (opp.level or 80)) / 20,
            min(1.0, (me.protect_counter or 0) / 2),
        ]
    o += 6

    moves = list(battle.available_moves)[:4]
    for i in range(4):
        base = o + i * MOVE_FEATS
        if i >= len(moves):
            continue
        m = moves[i]
        dmg = move_damage_fraction(m, me, opp)
        dmg_tera = move_damage_fraction(m, me, opp, tera=True) if battle.can_tera else dmg
        opp_hp_frac = (opp.current_hp_fraction or 0) if opp else 1.0
        self_boost = sum(mv(m, "self_boost", {}).values())
        boosts = sum(mv(m, "boosts", {}).values()) if mv(m, "target") == "self" else 0
        cat = mv(m, "category")
        mid = mv(m, "id", "")
        obs[base:base + MOVE_FEATS] = [
            1.0,
            min(2.0, dmg) / 2,
            1.0 if opp and dmg >= opp_hp_frac else 0.0,
            min(2.0, dmg_tera) / 2,
            math.log2(max(0.125, type_mult(opp, mv(m, "type")))) / 2 if cat not in (None, MoveCategory.STATUS) else 0.0,
            1.0 if cat == MoveCategory.PHYSICAL else 0.0,
            1.0 if cat == MoveCategory.SPECIAL else 0.0,
            1.0 if cat == MoveCategory.STATUS else 0.0,
            max(-1.0, min(1.0, mv(m, "priority", 0) / 3)),
            mv(m, "accuracy", 1.0),
            (mv(m, "current_pp", 1) / max(1, mv(m, "max_pp", 1))),
            max(-1.0, min(1.0, (self_boost + boosts) / 2)),
            1.0 if mv(m, "heal", 0) > 0 or mv(m, "drain", 0) > 0 else 0.0,
            1.0 if (mv(m, "status") is not None and opp is not None and opp.status is None) else 0.0,
            1.0 if mid in HAZARD_MOVES or mid in REMOVAL_MOVES else 0.0,
            1.0 if mid in PIVOT_MOVES else (0.5 if mid in PROTECT_MOVES else 0.0),
        ]
    o += 4 * MOVE_FEATS

    switches = list(battle.available_switches)[:5]
    for i in range(5):
        base = o + i * SWITCH_FEATS
        if i >= len(switches):
            continue
        s = switches[i]
        best_out = max([move_damage_fraction(m, s, opp) for m in (s.moves or {}).values()] or [0.0]) if opp else 0.0
        threat_in = threat_from_types(opp, s) if opp else 0.0
        faster = 0.0
        if opp is not None:
            faster = 1.0 if effective_speed(s, side_tailwind=my_tw) > effective_speed(opp, side_tailwind=opp_tw) else 0.0
        obs[base:base + SWITCH_FEATS] = [
            1.0,
            s.current_hp_fraction or 0.0,
            1.0 if s.status is not None else 0.0,
            min(2.0, best_out) / 2,
            min(2.0, threat_in) / 2,
            faster,
            1.0 if opp and best_out >= (opp.current_hp_fraction or 0) else 0.0,
            1.0 if threat_in >= (s.current_hp_fraction or 0) else 0.0,
        ]
    o += 5 * SWITCH_FEATS
    assert o == OBS_SIZE, (o, OBS_SIZE)
    return obs


def action_mask(battle):
    mask = np.zeros(N_ACTIONS, dtype=bool)
    n_moves = min(4, len(battle.available_moves))
    for i in range(n_moves):
        mask[i] = True
        if can_gimmick(battle):
            mask[4 + i] = True
    if getattr(battle, "can_mega_evolve", False) and n_moves:
        # Champions : on mega-evolue toujours en attaquant (attaque seule masquee).
        mask[:n_moves] = False
    for i in range(min(5, len(battle.available_switches))):
        mask[8 + i] = True
    return mask


def action_to_order(player, battle, action):
    moves = list(battle.available_moves)
    switches = list(battle.available_switches)
    if action < 4 and action < len(moves):
        return player.create_order(moves[action])
    if 4 <= action < 8 and action - 4 < len(moves):
        if getattr(battle, "can_mega_evolve", False):
            return player.create_order(moves[action - 4], mega=True)
        return player.create_order(moves[action - 4], terastallize=bool(battle.can_tera))
    if action >= 8 and action - 8 < len(switches):
        return player.create_order(switches[action - 8])
    return player.choose_random_move(battle)


def order_to_action(battle, order):
    """Inverse de action_to_order (pour imiter un autre joueur)."""
    target = getattr(order, "order", None)
    if target is None:
        return None
    moves = list(battle.available_moves)
    switches = list(battle.available_switches)
    is_move = not hasattr(target, "species")
    for i, m in enumerate(moves[:4]):
        if m is target or (is_move and getattr(target, "id", None) == m.id):
            return 4 + i if (getattr(order, "terastallize", False) or getattr(order, "mega", False)) else i
    for i, s in enumerate(switches[:5]):
        if s is target:
            return 8 + i
    return None
