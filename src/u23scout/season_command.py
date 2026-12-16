"""Comando /season do Telegram: números da época de um jogador na sua liga, a pedido (ver player_command)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from .analyst import StoryFacts
from .fotmob import FotmobClient
from .notifier import Notifier
from .pipeline import AgeVerifier
from .player_command import NothingToSend, PlayerCommand
from .publisher import StoryPublisher
from .seasonstats import parse_season_player, parse_season_totals, season_story
from .topics import SEASON


class SeasonCommand(PlayerCommand):
    """Responde com os totais da época na liga principal do jogador, sem mínimos."""

    name = "season"
    topic = SEASON

    def __init__(self, client: FotmobClient, league_names: Mapping[int, str], verifier: AgeVerifier,
                 publisher: StoryPublisher, notifier: Notifier) -> None:
        """Cria o comando.

        Args:
            client: Cliente do FotMob.
            league_names: Nome de cada liga nos posts (id → nome); sem nome, fica o do FotMob.
            verifier: Ver PlayerCommand.
            publisher: Ver PlayerCommand.
            notifier: Ver PlayerCommand.
        """
        super().__init__(client, verifier, publisher, notifier)
        self.league_names = league_names

    def _story(self, player_id: int, now: datetime) -> StoryFacts:
        """História com os totais da página do jogador."""
        props = self.client.props(f"/players/{player_id}/x")
        player = parse_season_player(props, player_id)
        if player is None:
            raise NothingToSend("Não encontrei este jogador no FotMob.")
        totals = parse_season_totals(props)
        if totals is None:
            raise NothingToSend(f"O FotMob não tem números de {player.name} numa liga. Pode estar sem clube, ter "
                                "terminado a carreira ou a época ainda não ter começado.")
        competition = self.league_names.get(totals.league_id) or totals.league
        if not totals.games:
            raise NothingToSend(f"{player.name} ainda não jogou em {competition} {totals.season}.")
        story = season_story(player, totals, competition, now)
        if story.past_season:
            story.notes.append(f"⚠️ Números de {totals.season}: o FotMob ainda não tem uma época mais recente")
        if totals.contributions and not totals.minutes and not totals.keeper:
            story.notes.append("⚠️ Sem os minutos por G/A: o FotMob só dá os minutos de uma fase da época")
        return story
