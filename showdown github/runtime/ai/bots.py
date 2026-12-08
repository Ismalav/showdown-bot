"""Adversaires d'entrainement : bots poke-env qui savent aussi choisir 3 Pokemon
a l'apercu d'equipe (BSS) et mega-evoluer (Champions)."""

from poke_env.player.baselines import MaxBasePowerPlayer, RandomPlayer, SimpleHeuristicsPlayer

from .teampreview import PreviewMixin


def _with_mega(battle, order):
    if getattr(battle, "can_mega_evolve", False) and getattr(order, "order", None) is not None \
            and not hasattr(order.order, "species"):
        order.mega = True
    return order


class PreviewHeuristic(PreviewMixin, SimpleHeuristicsPlayer):
    def choose_move(self, battle):
        return _with_mega(battle, super().choose_move(battle))


class PreviewMaxBasePower(PreviewMixin, MaxBasePowerPlayer):
    def choose_move(self, battle):
        return _with_mega(battle, super().choose_move(battle))


class PreviewRandom(PreviewMixin, RandomPlayer):
    pass
