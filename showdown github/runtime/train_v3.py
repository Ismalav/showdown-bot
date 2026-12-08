"""
IAASUKA v3 - entrainement local.

1. Imitation : le reseau apprend d'abord a jouer comme un bon joueur heuristique.
2. Renforcement (PPO) : il joue des milliers de combats en parallele contre un melange
   d'adversaires (heuristique, MaxBasePower, aleatoire, anciennes versions de lui-meme)
   et s'ameliore a partir des resultats.
3. Evaluation reguliere contre l'heuristique : le cerveau "best" n'est remplace que
   s'il gagne vraiment plus souvent.

Les lignes affichees sont lues par server.py (format a ne pas changer).
"""

import argparse
import asyncio
import copy
import json
import os
import random
import signal
import string
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import torch

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from ai.model import ActorCritic, load_brain, save_brain  # noqa: E402
from ai.player import NeuralPlayer  # noqa: E402
from ai.bots import PreviewHeuristic, PreviewMaxBasePower, PreviewRandom  # noqa: E402
from ai.teams import pool_for  # noqa: E402
from ai.ppo import imitation_update, ppo_update  # noqa: E402
from poke_env.ps_client.account_configuration import AccountConfiguration  # noqa: E402
from poke_env.ps_client.server_configuration import LocalhostServerConfiguration, ServerConfiguration  # noqa: E402

DATA_DIR = Path(os.environ.get("IAASUKA_DATA_DIR") or BASE_DIR)
MODELS_DIR = DATA_DIR / "models"
STOP_FILE = DATA_DIR / "stop_training.flag"
BEST = MODELS_DIR / "iaasuka_v3_best.pt"
LATEST = MODELS_DIR / "iaasuka_v3_latest.pt"


def brain_prefix(fmt):
    """Random Battle garde ses noms historiques ; les autres formats ont leurs propres cerveaux."""
    if fmt == "gen9randombattle":
        return "iaasuka_v3"
    return "iaasuka_v3_bss" if "bss" in fmt else f"iaasuka_v3_{fmt}"


def keep_awake():
    """Empeche la mise en veille de Windows tant que l'entrainement tourne (rien a restaurer)."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED
        except Exception:
            pass

PHASE_NAMES = {1: "Imitation", 2: "Renforcement"}
LR = 2.5e-4          # imitation
PPO_LR = 5e-5        # affinage par renforcement
BC_START, BC_END, BC_DECAY = 0.5, 0.05, 60000  # ancrage vers le professeur, decroissant


def server_config():
    port = os.environ.get("IAASUKA_SHOWDOWN_PORT")
    if port:
        return ServerConfiguration(f"ws://localhost:{port}/showdown/websocket", "https://play.pokemonshowdown.com/action.php?")
    return LocalhostServerConfiguration


def tag(prefix):
    return f"{prefix}{''.join(random.choices(string.ascii_lowercase + string.digits, k=6))}"


def log(msg):
    print(msg, flush=True)


class Trainer:
    def __init__(self, fmt, concurrency):
        self.fmt = fmt
        self.conc = concurrency
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        global BEST, LATEST
        prefix = brain_prefix(fmt)
        BEST = MODELS_DIR / f"{prefix}_best.pt"
        LATEST = MODELS_DIR / f"{prefix}_latest.pt"
        team = pool_for(fmt)
        common = dict(battle_format=fmt, server_configuration=server_config(), log_level=40,
                      max_concurrent_battles=concurrency, team=team)

        self.meta = {"battles": 0, "best_wr": 0.0, "phase": 1, "imitation_done": 0}
        resume = os.environ.get("IAASUKA_RESUME", "latest")
        order = [BEST, LATEST] if resume == "best" else [LATEST, BEST]
        source = next((p for p in order if p.exists()), None)
        seed = MODELS_DIR / "iaasuka_v3_best.pt"
        if source is None and prefix != "iaasuka_v3" and seed.exists():
            # Nouveau format : on part du meilleur cerveau Random Battle (il sait deja jouer),
            # mais son record ne compte pas pour ce format.
            self.model, _ = load_brain(seed)
            self.meta.update({"imitation_done": 0, "phase": 1, "battles": 0, "best_wr": 0.0})
            log(f"Cerveau de depart : {seed.name} (format {fmt})")
        elif source:
            self.model, meta = load_brain(source)
            self.meta.update(meta or {})
            log(f"Cerveau charge : {source.name}")
        else:
            self.model = ActorCritic()
            log("Nouveau cerveau v3 cree")
        self.opt = torch.optim.Adam(self.model.parameters(), lr=LR, eps=1e-5)

        self.learner = NeuralPlayer(self.model, account_configuration=AccountConfiguration(tag("IAS"), None), mode="sample", **common)
        self.snapshot = copy.deepcopy(self.model)
        if BEST.exists():
            self.snapshot, _ = load_brain(BEST)
        self.opponents = {
            "Heuristique": PreviewHeuristic(account_configuration=AccountConfiguration(tag("Heu"), None), **common),
            "MaxBasePower": PreviewMaxBasePower(account_configuration=AccountConfiguration(tag("Max"), None), **common),
            "Random": PreviewRandom(account_configuration=AccountConfiguration(tag("Rnd"), None), **common),
            "Self-play": NeuralPlayer(self.snapshot, account_configuration=AccountConfiguration(tag("Snp"), None), mode="sample", **common),
        }
        self.eval_opp = PreviewHeuristic(account_configuration=AccountConfiguration(tag("Eva"), None), **common)
        self.evaluator = NeuralPlayer(self.model, account_configuration=AccountConfiguration(tag("Evl"), None), mode="greedy", **common)

        self.total = 0
        self.wins = 0
        self.recent = deque(maxlen=100)
        self.level = int(round(self.meta.get("best_wr", 0.0)))
        self.t0 = time.time()

    def pick_opponent(self):
        r = random.random()
        if r < 0.45:
            return "Heuristique"
        if r < 0.65:
            return "MaxBasePower"
        if r < 0.75:
            return "Random"
        return "Self-play"

    async def play_batch(self, n, opp_name, n_target):
        opp = self.opponents[opp_name]
        await self.learner.battle_against(opp, n_battles=n)
        episodes = self.learner.pop_episodes()
        for pl in (self.learner, opp):
            try:
                pl.reset_battles()
            except Exception:
                pass
        for ep in episodes:
            self.total += 1
            self.wins += int(ep["won"])
            self.recent.append(int(ep["won"]))
            elapsed = max(1.0, time.time() - self.t0)
            wr = self.wins / self.total * 100
            wr100 = sum(self.recent) / len(self.recent) * 100
            log(f"[{self.total:>6}/{n_target}] {'WIN ' if ep['won'] else 'LOSE'} | WR: {wr:5.1f}% | "
                f"WR100: {wr100:5.1f}% | Lvl: {self.level}/100 | vs {opp_name[:12]} | {self.total / elapsed * 3600:.0f} c/h")
        return episodes

    async def evaluate(self, n=400):
        self.evaluator.model = self.model
        await self.evaluator.battle_against(self.eval_opp, n_battles=n)
        won = self.evaluator.n_won_battles
        done = max(1, self.evaluator.n_finished_battles)
        self.evaluator.pop_episodes()
        for pl in (self.evaluator, self.eval_opp):
            try:
                pl.reset_battles()
            except Exception:
                pass
        return won / done * 100

    def save(self, path):
        self.meta["battles"] = self.meta.get("battles", 0)
        save_brain(self.model, path, {**self.meta, "format": self.fmt, "saved_at": datetime.now().isoformat(timespec="seconds")})

    async def checkpoint(self):
        wr = await self.evaluate()
        self.level = int(round(wr))
        self.meta["last_eval_wr"] = round(wr, 1)
        improved = wr > self.meta.get("best_wr", 0.0)
        self.save(LATEST)
        if improved or not BEST.exists():
            self.meta["best_wr"] = round(wr, 1)
            self.save(BEST)
            self.save(LATEST)
            self.snapshot.load_state_dict(self.model.state_dict())
            log(f"\n  Checkpoint -> {BEST.name} | Niveau: {self.level}/100 | Eval vs Heuristique: {wr:.1f}% (nouveau record)\n")
        else:
            log(f"\n  Checkpoint -> {LATEST.name} | Niveau: {self.level}/100 | Eval vs Heuristique: {wr:.1f}% "
                f"(record: {self.meta.get('best_wr', 0):.1f}%)\n")

    async def run(self, n_battles, eval_every, imitation_battles, batch):
        log(f"\nDemarrage : {n_battles} combats | {self.conc} en parallele | Ctrl+C = sauvegarde\n")
        log("-" * 60)
        phase = 1 if self.meta.get("imitation_done", 0) < imitation_battles else 2
        log(f"\n*** PHASE {phase} -> {PHASE_NAMES[phase]} ! ***\n")
        self.meta["phase"] = phase
        imitation_buffer = deque(maxlen=600)
        next_eval = eval_every

        while self.total < n_battles:
            if STOP_FILE.exists():
                try:
                    STOP_FILE.unlink()
                except OSError:
                    pass
                log("\nArret demande depuis le site...")
                break

            n = min(batch, n_battles - self.total)
            opp = self.pick_opponent()
            if phase == 1:
                self.learner.set_mode("imitate", imitate_explore=0.15)
                episodes = await self.play_batch(n, opp, n_battles)
                imitation_buffer.extend(episodes)
                stats = imitation_update(self.model, self.opt, list(imitation_buffer))
                self.meta["imitation_done"] = self.meta.get("imitation_done", 0) + len(episodes)
                if stats:
                    log(f"  Imitation : precision {stats['accuracy'] * 100:.1f}% | loss {stats['loss']:.3f}")
                if self.meta["imitation_done"] >= imitation_battles:
                    phase = 2
                    self.meta["phase"] = 2
                    log(f"\n*** PHASE 2 -> {PHASE_NAMES[2]} ! ***\n")
                    await self.checkpoint()
                    next_eval = self.total + eval_every
            else:
                if self.opt.param_groups[0]["lr"] != PPO_LR:
                    for g in self.opt.param_groups:
                        g["lr"] = PPO_LR
                ppo_done = self.meta.get("ppo_battles", 0)
                bc = BC_END + (BC_START - BC_END) * max(0.0, 1 - ppo_done / BC_DECAY)
                self.learner.set_mode("sample", record_teacher=True)
                episodes = await self.play_batch(n, opp, n_battles)
                stats = ppo_update(self.model, self.opt, episodes, epochs=3, bc_coef=bc)
                self.meta["ppo_battles"] = ppo_done + len(episodes)
                if stats:
                    log(f"  PPO : loss {stats['loss']:.3f} | entropie {stats['entropy']:.2f} | kl {stats['kl']:.4f} | ancrage {bc:.2f}")
            self.meta["battles"] = self.meta.get("battles", 0) + len(episodes)

            if self.total >= next_eval:
                await self.checkpoint()
                next_eval = self.total + eval_every

        self.save(LATEST)
        log(f"\nTermine ! Niveau final : {self.level}/100")


_trainer = None


def _save_and_exit(sig=None, frame=None):
    log("\nArret - Sauvegarde...")
    if _trainer is not None:
        try:
            _trainer.save(LATEST)
            log(f"Sauvegarde -> {LATEST}")
        except Exception as exc:
            log(f"Sauvegarde impossible : {exc}")
    sys.exit(0)


def main():
    global _trainer
    parser = argparse.ArgumentParser()
    parser.add_argument("--battles", type=int, default=20000)
    parser.add_argument("--checkpoint", type=int, default=5000, help="evaluation tous les N combats")
    parser.add_argument("--format", default="gen9randombattle")
    parser.add_argument("--imitation", type=int, default=3000, help="combats d'imitation au depart")
    parser.add_argument("--batch", type=int, default=256, help="combats par mise a jour")
    parser.add_argument("--concurrency", type=int, default=16)
    args = parser.parse_args()

    torch.set_num_threads(max(1, min(4, (os.cpu_count() or 2) // 2)))
    log("=" * 60)
    log("  IAASUKA v3 - ENTRAINEMENT LOCAL")
    log(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log("=" * 60)
    signal.signal(signal.SIGINT, _save_and_exit)
    signal.signal(signal.SIGTERM, _save_and_exit)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _save_and_exit)
    try:
        STOP_FILE.unlink()
    except OSError:
        pass
    keep_awake()

    async def go():
        global _trainer
        _trainer = Trainer(args.format, args.concurrency)
        await _trainer.run(args.battles, args.checkpoint, args.imitation, args.batch)

    asyncio.run(go())


if __name__ == "__main__":
    main()
