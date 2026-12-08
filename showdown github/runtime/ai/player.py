"""Joueur poke-env pilote par le reseau v3.

Gere plusieurs combats en parallele : chaque combat a sa propre trajectoire.
"""

import random

import numpy as np

from poke_env.player.player import Player
from poke_env.player.baselines import SimpleHeuristicsPlayer
from poke_env.player.battle_order import DefaultBattleOrder

from .features import action_mask, action_to_order, embed, my_mons, opp_team_size, order_to_action
from .teampreview import choose_team

# Recompense : PV et KO a chaque tour, gros bonus a la victoire.
HP_VALUE = 0.5
FAINT_VALUE = 1.0
VICTORY_VALUE = 5.0


def battle_score(battle):
    mine = my_mons(battle)
    my_hp = sum((m.current_hp_fraction or 0) for m in mine)
    opp_hp = sum((m.current_hp_fraction or 0) for m in battle.opponent_team.values())
    opp_hp += max(0, opp_team_size(battle) - len(battle.opponent_team))
    my_ko = sum(1 for m in mine if m.fainted)
    opp_ko = sum(1 for m in battle.opponent_team.values() if m.fainted)
    score = HP_VALUE * (my_hp - opp_hp) + FAINT_VALUE * (opp_ko - my_ko)
    if battle.finished:
        score += VICTORY_VALUE if battle.won else -VICTORY_VALUE
    return score


class _Teacher(SimpleHeuristicsPlayer):
    """Heuristique de poke-env utilisee comme professeur (sans connexion)."""

    def __init__(self):
        super().__init__(start_listening=False)

    def choose_move(self, battle):
        order = super().choose_move(battle)
        # En Champions, la mega-evolution est presque toujours le bon choix.
        if getattr(battle, "can_mega_evolve", False) and getattr(order, "order", None) is not None                 and not hasattr(order.order, "species"):
            order.mega = True
        return order


class NeuralPlayer(Player):
    """mode : 'sample' (entrainement), 'greedy' (meilleur coup), 'imitate' (joue comme le professeur et enregistre)."""

    def __init__(self, model, *args, mode="greedy", imitate_explore=0.0, intro_message=None, record_teacher=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.model = model
        self.mode = mode
        self.imitate_explore = imitate_explore
        self.intro_message = intro_message
        self._announced = set()
        self.trajectories = {}      # battle_tag -> liste de pas
        self.finished_episodes = []  # trajectoires terminees, pretes pour l'apprentissage
        self._last_score = {}
        self.record_teacher = record_teacher
        self._teacher = _Teacher() if (mode == "imitate" or record_teacher) else None

    def set_mode(self, mode, imitate_explore=0.0, record_teacher=None):
        self.mode = mode
        self.imitate_explore = imitate_explore
        if record_teacher is not None:
            self.record_teacher = record_teacher
        if (mode == "imitate" or self.record_teacher) and self._teacher is None:
            self._teacher = _Teacher()

    def teampreview(self, battle):
        return choose_team(battle, explore=(self.mode != "greedy"))

    def pop_episodes(self):
        eps, self.finished_episodes = self.finished_episodes, []
        return eps

    async def _intro(self, battle):
        if self.intro_message and battle.battle_tag not in self._announced:
            self._announced.add(battle.battle_tag)
            try:
                await self.ps_client.send_message(self.intro_message, battle.battle_tag)
            except Exception:
                pass

    def choose_move(self, battle):
        try:
            return self._choose(battle)
        except Exception as exc:  # ne jamais bloquer un combat
            print(f"[IA] erreur ignoree ({type(exc).__name__}: {exc}), coup de secours", flush=True)
            return self.choose_random_move(battle)

    def _choose(self, battle):
        if self.intro_message and battle.battle_tag not in self._announced:
            # Envoi non bloquant du message d'intro.
            import asyncio
            asyncio.ensure_future(self._intro(battle))
        if not hasattr(battle, "available_switches") or isinstance(battle.active_pokemon, list):
            return self.choose_random_move(battle)  # combats doubles : non gere par v3

        mask = action_mask(battle)
        if not mask.any():
            return DefaultBattleOrder()
        obs = embed(battle)

        tag = battle.battle_tag
        traj = self.trajectories.setdefault(tag, [])
        score = battle_score(battle)
        if traj:
            traj[-1]["reward"] = score - self._last_score.get(tag, 0.0)
        self._last_score[tag] = score

        teacher_action = None
        if self.mode == "imitate" or self.record_teacher:
            try:
                teacher_action = order_to_action(battle, self._teacher.choose_move(battle))
            except Exception:
                teacher_action = None
            if teacher_action is not None and not mask[teacher_action]:
                teacher_action = None

        if self.mode == "imitate" and teacher_action is not None and random.random() >= self.imitate_explore:
            action, logp, value = teacher_action, 0.0, 0.0
        else:
            action, logp, value = self.model.act(obs, mask, greedy=(self.mode == "greedy"))
            forced = self.reflex_action(battle, mask, action)
            if forced is not None and forced != action and mask[forced]:
                action = forced
                logp = self.model.logp_of(obs, mask, action)

        traj.append({
            "obs": obs, "mask": mask, "action": action, "logp": logp, "value": value,
            "reward": 0.0, "teacher": teacher_action,
        })
        return action_to_order(self, battle, action)

    def reflex_action(self, battle, mask, action):
        """Point d'accroche : renvoyer une action pour remplacer celle du reseau (sinon None)."""
        return None

    def _battle_finished_callback(self, battle):
        tag = battle.battle_tag
        traj = self.trajectories.pop(tag, None)
        last = self._last_score.pop(tag, 0.0)
        self._announced.discard(tag)
        if traj:
            traj[-1]["reward"] = battle_score(battle) - last
            self.finished_episodes.append({"steps": traj, "won": bool(battle.won)})
