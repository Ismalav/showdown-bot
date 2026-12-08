"""Commandes de chat en combat ($help, $discord, ...), pour le joueur en ligne."""

import time

from poke_env.data.normalize import to_id_str

HELP = "Available commands: $help, $discord, $twitter, $format, $team, $feedback, $forfeit"
COOLDOWN = 8.0


def parse_chat(split_message):
    """Renvoie (utilisateur, message) pour une ligne de chat Showdown, sinon (None, None)."""
    if len(split_message) < 4:
        return None, None
    kind = split_message[1]
    if kind in ("c", "chat"):
        return split_message[2], "|".join(split_message[3:]).strip()
    if kind == "c:" and len(split_message) >= 5:
        return split_message[3], "|".join(split_message[4:]).strip()
    return None, None


def command_of(message):
    text = (message or "").strip()
    if not text:
        return None
    cmd = text.split()[0].lower()
    return cmd if cmd.startswith("$") and len(cmd) > 1 else None


def team_summary(battle):
    fmt = (battle.format or "").lower()
    if any(k in fmt for k in ("random", "battlefactory", "challengecup", "hackmonscup")):
        return "My team is private in this format."
    # Seulement les 6 especes deja visibles a l'apercu : rien sur les 3 choisis.
    names = []
    for mon in battle.team.values():
        name = getattr(mon, "species", None) or getattr(mon, "name", None)
        if name and name not in names:
            names.append(name)
    if not names:
        return "Team: unavailable right now."
    text = "Team: " + " / ".join(names)
    return text if len(text) <= 260 else text[:257] + "..."


def reply_for(battle, command):
    if command in ("$help", "$commands"):
        return HELP
    if command == "$discord":
        return "Discord: rei2027"
    if command == "$twitter":
        return "Twitter/X: @ismalav"
    if command == "$format":
        return f"Format: {battle.format}"
    if command == "$team":
        return team_summary(battle)
    if command == "$feedback":
        return "Feedback is appreciated on Discord: rei2027"
    return None


class ChatCommandsMixin:
    """A placer avant la classe du joueur : repond aux commandes $ dans le chat du combat."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cmd_times = {}

    async def _handle_battle_message(self, split_messages):
        await super()._handle_battle_message(split_messages)
        try:
            tag = split_messages[0][0][1:] if split_messages and split_messages[0] else ""
            battle = self.battles.get(tag)
            if battle is not None:
                await self._handle_chat_commands(battle, split_messages)
        except Exception as exc:  # le chat ne doit jamais casser un combat
            print(f"[chat] erreur ignoree ({type(exc).__name__}: {exc})", flush=True)

    async def _handle_chat_commands(self, battle, split_messages):
        for line in split_messages[1:]:
            user, message = parse_chat(line)
            if not user or not message:
                continue
            cmd = command_of(message)
            if not cmd:
                continue
            key = f"{battle.battle_tag}|{to_id_str(user)}|{cmd}"
            now = time.time()
            if now - self._cmd_times.get(key, 0.0) < COOLDOWN:
                continue
            if cmd == "$forfeit":
                # Seulement l'adversaire (ou le compte du bot lui-meme).
                allowed = {to_id_str(self.username), to_id_str(getattr(battle, "opponent_username", "") or "")}
                if to_id_str(user) not in allowed:
                    continue
                self._cmd_times[key] = now
                await self.ps_client.send_message("/forfeit", battle.battle_tag)
                continue
            reply = reply_for(battle, cmd)
            if reply:
                self._cmd_times[key] = now
                await self.ps_client.send_message(reply, battle.battle_tag)
