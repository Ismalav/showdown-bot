"""Apercu d'equipe (BSS : amener 6, en choisir 3).

Chaque Pokemon recoit un score contre les 6 adverses montres a l'apercu :
degats estimes qu'il inflige, moins les menaces de type qu'il subit, plus un petit
bonus de vitesse. On garde les meilleurs, le premier mene le combat.
En entrainement (explore=True), un peu de hasard fait varier les choix.
"""

import random

from .features import effective_speed, move_damage_fraction, threat_from_types

NOT_MEGA_STONES = {"eviolite"}


def holds_mega_stone(mon):
    item = (mon.item or "").lower()
    return bool(item) and item not in NOT_MEGA_STONES and (item.endswith("ite") or item[:-1].endswith("ite"))


def matchup(mine, opp):
    moves = list((mine.moves or {}).values())
    offense = max([min(1.5, move_damage_fraction(m, mine, opp)) for m in moves] or [0.0])
    defense = min(2.0, threat_from_types(opp, mine))
    speed = 0.15 if effective_speed(mine) > effective_speed(opp) else 0.0
    return offense - 0.6 * defense + speed


def choose_team(battle, explore=False):
    team = list(battle.team.values())
    opps = list(battle.teampreview_opponent_team or [])
    size = battle.max_team_size or len(team)
    size = max(1, min(size, len(team)))
    scores = []
    for i, mon in enumerate(team):
        s = sum(matchup(mon, o) for o in opps) / len(opps) if opps else 0.0
        if explore:
            s += random.gauss(0.0, 0.12)
        scores.append([s, i])
    scores.sort(reverse=True)
    picked = [i for _, i in scores[:size]]
    # Une mega dans l'equipe choisie si possible (une seule mega-evolution par combat).
    megas = [i for i, m in enumerate(team) if holds_mega_stone(m)]
    if megas and not any(i in picked for i in megas) and size < len(team):
        best_mega = max(megas, key=lambda i: next(s for s, j in scores if j == i))
        picked[-1] = best_mega
    if explore and size < len(team) and random.random() < 0.15:
        rest = [i for i in range(len(team)) if i not in picked]
        picked[random.randrange(size)] = random.choice(rest)
    if explore and random.random() < 0.25 and len(picked) > 1:
        lead = random.randrange(len(picked))
        picked[0], picked[lead] = picked[lead], picked[0]
    order = picked + [i for i in range(len(team)) if i not in picked]
    for i in picked:
        team[i]._selected_in_teampreview = True
    return "/team " + "".join(str(i + 1) for i in order)


class PreviewMixin:
    """A placer avant une classe de joueur poke-env pour qu'elle choisisse ses 3 Pokemon."""

    preview_explore = True

    def teampreview(self, battle):
        return choose_team(battle, explore=self.preview_explore)
