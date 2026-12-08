"""
IAASUKA - session en ligne sur Pokemon Showdown (ladder officiel).

Lance par server.py. La configuration arrive par variables d'environnement
pour ne jamais ecrire le mot de passe sur le disque :
  IAASUKA_ONLINE_CONFIG       JSON : username, format, team, intro_message,
                              n_battles, model_path, backend_url,
                              mode (ladder|duel), opponent
  IAASUKA_SHOWDOWN_PASSWORD   mot de passe du compte (optionnel)
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import requests
import torch

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from train_local import RLPlayer, PolicyNet, OBS_SIZE, CONFIG, update_policy  # noqa: E402
from ai.model import ARCH as V3_ARCH, load_brain, save_brain  # noqa: E402
from ai.calc import CalcReflexMixin  # noqa: E402
from ai.chat import ChatCommandsMixin  # noqa: E402
from ai.player import NeuralPlayer  # noqa: E402


class OnlineNeuralPlayer(ChatCommandsMixin, CalcReflexMixin, NeuralPlayer):
    """Cerveau v3 + calculateur de degats (reflexes KO) + commandes de chat ($help...)."""
from ai.ppo import ppo_update  # noqa: E402
from poke_env.ps_client.account_configuration import AccountConfiguration  # noqa: E402
from poke_env.ps_client.ps_client import PSClient  # noqa: E402
from poke_env.ps_client.server_configuration import ServerConfiguration  # noqa: E402

ONLINE_LR = 5e-5
V3_ONLINE_LR = 1e-5
V3_UPDATE_EVERY = 4  # combats entre deux mises a jour du cerveau v3
# Modifiables pour tester contre le serveur local (ws://localhost:8000/showdown/websocket).
SHOWDOWN_WS = os.environ.get("IAASUKA_SHOWDOWN_WS", "wss://sim3.psim.us/showdown/websocket")
SHOWDOWN_AUTH = os.environ.get("IAASUKA_SHOWDOWN_AUTH", "https://play.pokemonshowdown.com/action.php?")
SHOWDOWN_LOGIN = "https://play.pokemonshowdown.com/api/login"


def load_config():
    raw = os.environ.get("IAASUKA_ONLINE_CONFIG", "")
    if not raw:
        raise SystemExit("IAASUKA_ONLINE_CONFIG manquant : ce script est lance par server.py")
    cfg = json.loads(raw)
    cfg["password"] = os.environ.get("IAASUKA_SHOWDOWN_PASSWORD", "")
    cfg["n_battles"] = max(1, int(cfg.get("n_battles", 10)))
    cfg["backend_url"] = str(cfg.get("backend_url") or "http://127.0.0.1:50562").rstrip("/")
    return cfg


async def patched_log_in(self, split_message):
    """Connexion via l'API de login actuelle de Showdown (celle de poke-env est obsolete)."""
    if self.account_configuration.password:
        challstr = split_message[2] + "|" + split_message[3]
        try:
            response = await asyncio.to_thread(
                requests.post,
                SHOWDOWN_LOGIN,
                data={
                    "name": self.account_configuration.username,
                    "pass": self.account_configuration.password,
                    "challstr": challstr,
                },
                timeout=20,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(f"Impossible de contacter le login Showdown: {exc}") from exc
        self.logger.info("Sending authentication request")
        raw = response.text[1:] if response.text.startswith("]") else response.text
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            snippet = response.text[:240].replace("\n", " ")
            raise RuntimeError(f"Reponse login Showdown invalide: {snippet}") from exc
        assertion = payload.get("assertion")
        if not assertion:
            message = payload.get("message") or payload.get("actionerror") or payload.get("error") or response.text[:240]
            print(f"Erreur d'authentification Showdown: {message}", flush=True)
            raise RuntimeError(message)
    else:
        self.logger.info("Bypassing authentication request")
        assertion = ""
    await self.send_message(f"/trn {self.username},0,{assertion}")
    await self.change_avatar(self._avatar)


def stop_requested(backend_url):
    try:
        return bool(requests.get(f"{backend_url}/api/online/should_stop", timeout=2).json().get("stop"))
    except Exception:
        return False


async def play(cfg):
    model_path = Path(cfg["model_path"])
    run_id = int(time.time())
    learn = bool(cfg.get("learn", True))

    raw = torch.load(model_path, map_location="cpu", weights_only=False)
    is_v3 = isinstance(raw, dict) and raw.get("arch") == V3_ARCH
    if is_v3:
        model, meta = load_brain(model_path)
        optimizer = torch.optim.Adam(model.parameters(), lr=V3_ONLINE_LR)
        # Le cerveau "best" n'est jamais modifie en ligne : on apprend dans une copie.
        final_path = model_path.parent / ("iaasuka_v3_bss_online.pt" if "_bss_" in model_path.name else "iaasuka_v3_online.pt")
        policy = None
    else:
        final_path = model_path.parent / "iaasuka_online_FINAL.pt"
        policy = PolicyNet(OBS_SIZE, 10, CONFIG["net_arch"])
        policy.load_state_dict(raw)
        policy.eval()
        optimizer = torch.optim.Adam(policy.parameters(), lr=ONLINE_LR)

    PSClient.log_in = patched_log_in
    username = cfg.get("username") or "IAASUKA"
    account_cfg = (
        AccountConfiguration(username, cfg["password"])
        if cfg["password"]
        else AccountConfiguration.generate(username, rand=True)
    )
    common = dict(
        battle_format=cfg.get("format") or "gen9randombattle",
        server_configuration=ServerConfiguration(SHOWDOWN_WS, SHOWDOWN_AUTH),
        account_configuration=account_cfg,
        log_level=20,
        team=cfg.get("team") or None,
        intro_message=cfg.get("intro_message") or None,
    )
    if is_v3:
        player = OnlineNeuralPlayer(model, mode="greedy", calc_team=cfg.get("team") or None, **common)
    else:
        player = RLPlayer(policy=policy, **common)

    print(f"Connecte en tant que {player.username}", flush=True)
    print(f"Format: {cfg.get('format') or 'gen9randombattle'} | Cerveau: {model_path.name}", flush=True)
    if cfg.get("team"):
        print("Equipe perso chargee", flush=True)
    if is_v3:
        print(f"Cerveau v3 | niveau d'evaluation {meta.get('best_wr', '?')}% vs heuristique", flush=True)
    print(f"Apprentissage online {'actif' if learn else 'desactive'}", flush=True)
    print("En attente de matchs...", flush=True)

    # Signale au serveur la room du combat en cours (pour l'onglet "Combat").
    current_room = None

    async def room_monitor():
        nonlocal current_room
        while True:
            await asyncio.sleep(0.4)
            try:
                active = [tag for tag, b in list(player.battles.items()) if not getattr(b, "finished", False)]
                room = active[-1] if active else None
                if room and room != current_room:
                    current_room = room
                    print(f"ROOM: {room}", flush=True)
                if current_room and not room:
                    print("ROOM_END", flush=True)
                    current_room = None
            except Exception:
                pass

    duel_opponent = (cfg.get("opponent") or "").strip() if cfg.get("mode") == "duel" else ""
    if duel_opponent:
        print(f"Mode duel : defis envoyes a {duel_opponent}", flush=True)

    monitor = asyncio.create_task(room_monitor())
    total = won = 0
    last_ckpt = None
    pending_episodes = []
    try:
        for i in range(cfg["n_battles"]):
            if not is_v3:
                player.reset_trajectory()
            known = set(player.battles)
            if duel_opponent:
                print(f"Recherche match {i + 1}/{cfg['n_battles']} : defi envoye a {duel_opponent}...", flush=True)
                await player.send_challenges(duel_opponent, 1)
            else:
                print(f"Recherche match {i + 1}/{cfg['n_battles']}...", flush=True)
                await player.ladder(1)
            await asyncio.sleep(0.5)

            finished = [b for tag, b in player.battles.items() if tag not in known and b.finished]
            if not finished:
                print("Aucun combat termine, apprentissage online ignore", flush=True)
                continue
            battle = finished[-1]
            is_win = battle.won is True
            total += 1
            won += 1 if is_win else 0
            wr = round(won / total * 100, 1)

            # Aucune decision prise : le combat s'est fini par un forfait.
            episodes = player.pop_episodes() if is_v3 else []
            decided = bool(episodes and episodes[-1]["steps"]) if is_v3 else bool(player.trajectory)
            ff_tag = ""
            if not decided:
                ff_tag = " | FF: BOT" if not is_win else " | FF: OPP"
            print(f"Combat {total}: {'WIN' if is_win else 'LOSE'} | WR: {wr}% | WINS: {won}{ff_tag}", flush=True)

            if is_v3:
                pending_episodes.extend(episodes)
                if learn and len(pending_episodes) >= V3_UPDATE_EVERY:
                    stats = ppo_update(model, optimizer, pending_episodes, epochs=2, minibatch=128)
                    pending_episodes = []
                    save_brain(model, final_path, {**meta, "online_battles": meta.get("online_battles", 0) + total})
                    print(f"Apprentissage online: loss={stats.get('loss', 0):.4f}", flush=True)
                    print(f"Online checkpoint -> {final_path.name} | Alias: {final_path.name} | Niveau: {round(wr)}/100", flush=True)
            elif learn:
                player.finalize_trajectory(battle)
                policy.train()
                loss = update_policy(policy, optimizer, player.trajectory)
                policy.eval()

                # Un seul checkpoint par session (le plus recent) + l'alias FINAL.
                ckpt = model_path.parent / f"iaasuka_online_{run_id}_{total}combats_{wr:.1f}wr.pt"
                torch.save(policy.state_dict(), ckpt)
                torch.save(policy.state_dict(), final_path)
                if last_ckpt and last_ckpt != ckpt:
                    try:
                        last_ckpt.unlink()
                    except OSError:
                        pass
                last_ckpt = ckpt
                print(f"Apprentissage online: loss={loss:.4f}", flush=True)
                print(f"Online checkpoint -> {ckpt.name} | Alias: {final_path.name} | Niveau: {round(wr)}/100", flush=True)

            # Libere la memoire des combats termines.
            try:
                player.reset_battles()
            except Exception:
                pass

            if await asyncio.to_thread(stop_requested, cfg["backend_url"]):
                print("Arret demande par l'utilisateur", flush=True)
                break
    finally:
        monitor.cancel()
        try:
            await monitor
        except asyncio.CancelledError:
            pass

    print(f"Session terminee ! {won}W/{total - won}L ({round(won / total * 100, 1) if total else 0}%)", flush=True)


def main():
    asyncio.run(play(load_config()))


if __name__ == "__main__":
    main()
