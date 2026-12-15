"""Calcul de degats exact (moteur du calc Smogon, comme Calcdex) + reflexes de combat.

Un petit programme Node (runtime/calc/calc_server.cjs) fait les calculs ; ce module
lui envoie l'etat du combat et en tire des reflexes simples :
  - une attaque met KO a coup sur et on frappe en premier (vitesse ou priorite) -> on la joue.
Si Node manque ou plante, les reflexes se taisent et le reseau joue seul.
"""

import json
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from poke_env.battle.pokemon import Pokemon

CALC_DIR = Path(__file__).resolve().parent.parent / "calc"
SERVER = CALC_DIR / "calc_server.cjs"
TIMEOUT = 3.0
MIN_ACCURACY = 0.9
# Attaques prioritaires qui echouent si l'adversaire n'attaque pas.
NEEDS_TARGET_ATTACK = {"suckerpunch", "thunderclap"}
RECOVERY = {"roost", "recover", "slackoff", "softboiled", "moonlight", "morningsun", "synthesis", "shoreup",
            "protect", "detect", "spikyshield", "kingsshield", "banefulbunker", "silktrap", "burningbulwark"}


# poke-env garde l'espece de base apres une mega : on note la vraie forme.
_orig_forme_change = Pokemon.forme_change
_orig_mega_evolve = Pokemon.mega_evolve


# Pokemon a des __slots__ : on range ces infos a part (cle = id de l'objet, objet garde en vie).
_EXTRA = {}


def _extra(mon):
    entry = _EXTRA.get(id(mon))
    if entry is None or entry[0] is not mon:
        if len(_EXTRA) > 5000:
            _EXTRA.clear()
        entry = _EXTRA[id(mon)] = (mon, {})
    return entry[1]


def _forme_change(self, species):
    _extra(self)["forme"] = species.split(",")[0].strip()
    return _orig_forme_change(self, species)


def _mega_evolve(self, stone):
    _extra(self)["stone"] = stone
    return _orig_mega_evolve(self, stone)


Pokemon.forme_change = _forme_change
Pokemon.mega_evolve = _mega_evolve


def _name(enum_value):
    return str(getattr(enum_value, "name", enum_value)).lower().replace("_", "")


class CalcClient:
    """Dialogue avec calc_server.cjs (une ligne JSON par requete)."""

    def __init__(self, team_text=None, log=print):
        self.log = log
        self.proc = None
        self.lines = queue.Queue()
        self.lock = threading.Lock()
        self._start()
        if self.proc and team_text:
            res = self.request({"op": "team", "text": team_text})
            if res and res.get("ok"):
                self.log(f"[calc] calculateur pret ({res.get('n', 0)} sets de l'equipe charges)")

    def _node(self):
        cmd = os.environ.get("IAASUKA_NODE_CMD") or shutil.which("node")
        env = dict(os.environ)
        if os.environ.get("IAASUKA_NODE_ELECTRON"):
            env["ELECTRON_RUN_AS_NODE"] = "1"
        return cmd, env

    def _start(self):
        cmd, env = self._node()
        if not cmd or not SERVER.exists():
            self.log("[calc] Node introuvable : calculateur desactive")
            return
        try:
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self.proc = subprocess.Popen(
                [cmd, str(SERVER)], cwd=str(CALC_DIR), env=env, creationflags=flags,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", bufsize=1,
            )
        except OSError as exc:
            self.log(f"[calc] demarrage impossible ({exc}) : calculateur desactive")
            self.proc = None
            return
        threading.Thread(target=self._reader, daemon=True).start()
        if not (self.request({"op": "ping"}) or {}).get("ok"):
            self.log("[calc] pas de reponse : calculateur desactive")
            self.close()

    def _reader(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        except Exception:
            pass

    def request(self, payload):
        if not self.proc or self.proc.poll() is not None:
            return None
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(payload) + "\n")
                self.proc.stdin.flush()
                return json.loads(self.lines.get(timeout=TIMEOUT))
            except Exception:
                return None

    def close(self):
        if self.proc:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None


def _mon_state(mon):
    st = {
        "species": mon.species,
        "boosts": {k: v for k, v in (mon.boosts or {}).items() if v},
        "status": _name(mon.status) if mon.status else "",
        "level": mon.level or 50,
    }
    extra = _EXTRA.get(id(mon))
    extra = extra[1] if extra and extra[0] is mon else {}
    forme = extra.get("forme")
    if forme:
        st["forme"] = forme
    stone = extra.get("stone")
    if stone:
        st["mega"] = True
        st["megaItem"] = stone
    if mon.item and mon.item != "unknown_item":
        st["item"] = mon.item
    if mon.ability:
        st["ability"] = mon.ability
    return st


def turn_request(battle):
    me, opp = battle.active_pokemon, battle.opponent_active_pokemon
    if me is None or opp is None:
        return None
    from .features import my_mons
    m = _mon_state(me)
    m["moves"] = [mv.id for mv in battle.available_moves]
    if me.current_hp:
        m["curHP"] = me.current_hp
    m["willMega"] = bool(getattr(battle, "can_mega_evolve", False))
    m["alliesFainted"] = sum(1 for x in my_mons(battle) if x.fainted)
    o = _mon_state(opp)
    o["hpFrac"] = opp.current_hp_fraction or 0.0
    o["moves"] = list((opp.moves or {}).keys())
    o["alliesFainted"] = sum(1 for x in battle.opponent_team.values() if x.fainted)
    weather = next(iter(battle.weather), None) if battle.weather else None
    fields = [_name(f) for f in (battle.fields or {})]
    terrain = next((f for f in fields if f.endswith("terrain")), "")
    sides = lambda conds: {_name(c): True for c in (conds or {})}  # noqa: E731
    return {
        "op": "turn", "me": m, "opp": o,
        "field": {
            "weather": _name(weather) if weather else "",
            "terrain": terrain,
            "trickroom": "trickroom" in fields,
            "mySide": sides(battle.side_conditions),
            "oppSide": sides(battle.opponent_side_conditions),
        },
    }


def reflex(battle, res, req=None):
    """Renvoie (index de l'attaque dans available_moves, raison) ou None."""
    if not res or not res.get("ok"):
        return None
    moves = list(battle.available_moves)[:4]
    opp_hp, opp_max = res["opp"]["hp"], res["opp"]["maxHP"]
    my_hp, my_max = res["me"]["hp"], res["me"]["maxHP"]
    if opp_hp <= 0 or my_hp <= 0:
        return None
    my_spe, opp_spe = res["me"]["spe"], res["opp"]["spe"]
    if res["opp"].get("maybeScarf"):
        opp_spe = opp_spe * 1.5
    faster = my_spe > opp_spe
    req = req or {}
    if (req.get("field") or {}).get("trickroom"):
        faster = my_spe < opp_spe

    opp_moves = res.get("oppMoves") or {}
    opp_threat = max((d["max"] for d in opp_moves.values()), default=0.0) * my_max
    opp_prio = max((d["priority"] for d in opp_moves.values() if d["max"] * my_max >= my_hp), default=-9)
    known_opp = set((battle.opponent_active_pokemon.moves or {}).keys())

    candidates = []
    for i, mv in enumerate(moves):
        d = (res.get("myMoves") or {}).get(mv.id)
        if not d or d["min"] * opp_max < opp_hp:
            continue  # pas un KO sur
        acc = mv.accuracy if isinstance(mv.accuracy, (int, float)) else 1.0
        if acc is True:
            acc = 1.0
        if acc < MIN_ACCURACY:
            continue
        prio = d["priority"]
        if prio <= 0 and not faster:
            continue  # l'adversaire frappe avant
        if prio > 0 and opp_prio >= prio:
            continue  # sa priorite nous met KO avant
        if mv.id in NEEDS_TARGET_ATTACK:
            # Coup Bas echoue si l'adversaire se soigne / se protege / se booste.
            if known_opp & RECOVERY or opp_threat < 0.25 * my_hp:
                continue
        risk = 1 if mv.id in NEEDS_TARGET_ATTACK else 0
        candidates.append((risk, -acc, -prio, -d["min"], i, mv.id, prio))
    if not candidates:
        return None
    candidates.sort()
    _, _, _, _, i, mid, prio = candidates[0]
    why = "priorite" if prio > 0 and not faster else "plus rapide"
    return i, f"{mid} met KO a coup sur ({why})"


def useless_switch(battle, res, action):
    """Si aucune attaque possible ne fait de degats (ex. Colere bloquee contre un Fee),
    renvoie (index du remplacant, raison) ; sinon None."""
    if not res or not res.get("ok") or action >= 8:
        return None
    moves = list(battle.available_moves)[:4]
    switches = list(battle.available_switches)[:5]
    if not moves or not switches:
        return None
    dmg = res.get("myMoves") or {}
    for mv in moves:
        d = dmg.get(mv.id)
        if d is None or d["max"] > 0:
            return None  # attaque de statut ou qui fait des degats : on laisse le reseau
    from .teampreview import matchup
    opp = battle.opponent_active_pokemon
    best = max(range(len(switches)), key=lambda j: matchup(switches[j], opp))
    names = "/".join(mv.id for mv in moves)
    return best, f"{names} ne fait aucun degat -> changement vers {switches[best].species}"


class CalcReflexMixin:
    """A placer avant NeuralPlayer : impose l'attaque qui met KO a coup sur."""

    def __init__(self, *args, calc_team=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Le calcul utilise les regles Champions (niveau 50, points de stats) : formats Champions seulement.
        fmt = str(kwargs.get("battle_format") or "")
        self.calc = CalcClient(team_text=calc_team) if "champions" in fmt else None

    def reflex_action(self, battle, mask, action):
        try:
            if not self.calc or not self.calc.proc:
                return None
            req = turn_request(battle)
            if req is None or not battle.available_moves:
                return None
            res = self.calc.request(req)
            sw = useless_switch(battle, res, action)
            if sw is not None:
                forced = 8 + sw[0]
                if forced < len(mask) and mask[forced]:
                    print(f"[calc] reflexe : {sw[1]}", flush=True)
                    return forced
            pick = reflex(battle, res, req)
            if pick is None:
                return None
            i, why = pick
            forced = 4 + i if getattr(battle, "can_mega_evolve", False) else i
            if forced < len(mask) and mask[forced] and forced != action:
                print(f"[calc] reflexe : {why}", flush=True)
                return forced
            return None
        except Exception as exc:  # un reflexe ne doit jamais casser un combat
            print(f"[calc] erreur ignoree ({type(exc).__name__}: {exc})", flush=True)
            return None
