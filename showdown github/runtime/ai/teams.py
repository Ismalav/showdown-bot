"""Equipes pour les formats ou il faut en fournir une (BSS, OU...).

runtime/teams/<format>.txt : une equipe par ligne, au format compact de Showdown.
Chaque combat tire une equipe au hasard dans le fichier.
"""

import random
from pathlib import Path

from poke_env.teambuilder import Teambuilder

TEAMS_DIR = Path(__file__).resolve().parent.parent / "teams"


def team_file(fmt):
    return TEAMS_DIR / f"{fmt}.txt"


def needs_team(fmt):
    return "random" not in fmt


class PoolTeambuilder(Teambuilder):
    def __init__(self, teams):
        self.teams = [t.strip() for t in teams if t.strip()]
        if not self.teams:
            raise ValueError("aucune equipe")

    def yield_team(self):
        return random.choice(self.teams)


def pool_for(fmt):
    """Teambuilder pour ce format, ou None s'il n'en faut pas (random battle)."""
    if not needs_team(fmt):
        return None
    path = team_file(fmt)
    if not path.exists():
        raise FileNotFoundError(f"Pas d'equipes pour {fmt} : ajoute {path}")
    return PoolTeambuilder(path.read_text(encoding="utf-8").splitlines())
