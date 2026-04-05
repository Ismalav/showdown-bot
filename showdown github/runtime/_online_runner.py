
import asyncio, json, sys, time, torch
from pathlib import Path
import requests
sys.path.insert(0, 'C:\\Users\\Ismael\\Desktop\\showdown\\showdown\\IAASUKA_NEXT_WINDOWS\\runtime')
from train_local import RLPlayer, PolicyNet, OBS_SIZE, update_policy
from poke_env.ps_client.account_configuration import AccountConfiguration
from poke_env.ps_client.ps_client import PSClient
from poke_env.ps_client.server_configuration import ServerConfiguration
policy = PolicyNet(50, 10, [256, 256, 128])
MODEL_PATH = Path('C:\\Users\\Ismael\\Desktop\\showdown\\showdown\\IAASUKA_NEXT_WINDOWS\\runtime\\models\\iaasuka_online_FINAL.pt')
BASE_USERNAME = 'IAASUKA'
PASSWORD = 'Ismalav'
FORMAT = 'gen9randombattle'
TEAM = '' or None
INTRO_MESSAGE = 'GLHF, I am an AI created by Rei. My goal is to train by playing against players. If possible, please add me on Discord to give feedback: rei2027. Commands: $help'
N_BATTLES = 10
ONLINE_LR = 5e-5
ONLINE_RUN_ID = int(time.time())
ONLINE_FINAL_PATH = MODEL_PATH.parent / "iaasuka_online_FINAL.pt"
policy.load_state_dict(torch.load(MODEL_PATH, map_location='cpu'))
policy.eval()
optimizer = torch.optim.Adam(policy.parameters(), lr=ONLINE_LR)
server_cfg = ServerConfiguration('wss://sim3.psim.us/showdown/websocket', 'https://play.pokemonshowdown.com/action.php?')
account_cfg = AccountConfiguration(BASE_USERNAME, PASSWORD) if PASSWORD else AccountConfiguration.generate(BASE_USERNAME, rand=True)

def save_online_brain(total, wr):
    ckpt = MODEL_PATH.parent / f"iaasuka_online_{ONLINE_RUN_ID}_{total}combats_{wr:.1f}wr.pt"
    torch.save(policy.state_dict(), ckpt)
    torch.save(policy.state_dict(), ONLINE_FINAL_PATH)
    return ckpt

async def patched_log_in(self, split_message):
    if self.account_configuration.password:
        challstr = split_message[2] + "|" + split_message[3]
        try:
            response = requests.post(
                "https://play.pokemonshowdown.com/api/login",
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
    print(f'Connecte en tant que {player.username}', flush=True)
    print(f'Format: {FORMAT} | Cerveau: {MODEL_PATH.name}', flush=True)
    if TEAM:
        print('Equipe perso chargee', flush=True)
    print(f'Apprentissage online actif | lr={ONLINE_LR}', flush=True)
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
                    print(f'ROOM: {active_room}', flush=True)
                if _current_room and not active_room:
                    print('ROOM_END', flush=True)
                    _current_room = None
            except Exception:
                pass

    _monitor_task = asyncio.create_task(_room_monitor())

    try:
        for i in range(N_BATTLES):
            player.reset_trajectory()
            print(f'Recherche match {i+1}/{N_BATTLES}...', flush=True)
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
            print(f'Combat {total}: {result} | WR: {wr}% | WINS: {won}{_ff_tag}', flush=True)
            policy.train()
            loss = update_policy(policy, optimizer, player.trajectory)
            policy.eval()
            ckpt = save_online_brain(total, wr)
            print(f'Apprentissage online: loss={loss:.4f}', flush=True)
            print(f'Online checkpoint -> {ckpt.name} | Alias: {ONLINE_FINAL_PATH.name} | Niveau: {round(wr)}/100', flush=True)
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

    print(f'Session terminee ! {won}W/{total-won}L ({round(won/total*100,1) if total else 0}%)', flush=True)

asyncio.run(play())
