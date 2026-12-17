"""Comandos /last3games, /last4games e /last5games do Telegram: golos e assistências por jogo (ver player_command)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta

from .analyst import StoryFacts
from .fotmob import FotmobClient, FotmobError
from .lastgames import (
    LeagueGame,
    command_name,
    last_games_story,
    parse_league_games,
    parse_main_league,
    possessive,
)
from .notifier import Notifier
from .pipeline import AgeVerifier
from .player_command import NothingToSend, PlayerCommand
from .publisher import StoryPublisher
from .seasonstats import parse_season_player
from .topics import PERFORMANCES

log = logging.getLogger(__name__)

MAX_GAME_TIME = timedelta(hours=3)  # um jogo começado há menos tempo pode ainda estar a decorrer


class LastGamesCommand(PlayerCommand):
    """Responde com os últimos jogos do jogador na sua liga."""

    topic = PERFORMANCES

    def __init__(self, count: int, client: FotmobClient, league_names: Mapping[int, str], verifier: AgeVerifier,
                 publisher: StoryPublisher, notifier: Notifier) -> None:
        """Cria o comando.

        Args:
            count: Número de jogos pedidos (ver lastgames.GAME_COUNTS).
            client: Cliente do FotMob.
            league_names: Nome de cada liga nos posts (id → nome); sem nome, fica o do FotMob.
            verifier: Ver PlayerCommand.
            publisher: Ver PlayerCommand.
            notifier: Ver PlayerCommand.
        """
        super().__init__(client, verifier, publisher, notifier)
        self.name = command_name(count)
        self.count = count
        self.league_names = league_names

    def _story(self, player_id: int, now: datetime) -> StoryFacts:
        """História com os jogos da página do jogador."""
        props = self.client.props(f"/players/{player_id}/x")
        player = parse_season_player(props, player_id)
        if player is None:
            raise NothingToSend("Não encontrei este jogador no FotMob.")
        league = parse_main_league(props)
        if league is None:
            raise NothingToSend(f"O FotMob não indica a liga de {player.name}. Pode estar sem clube ou ter terminado a "
                                "carreira.")
        league_id, league_name = league
        competition = self.league_names.get(league_id) or league_name
        games = parse_league_games(props, league_id)
        notes = []
        if games and self._in_progress(games[0], now):
            notes.append(f"⚠️ O jogo com {games[0].opponent} ainda não terminou e não conta")
            games = games[1:]
        games = games[: self.count]
        if not games:
            raise NothingToSend(f"Não encontrei jogos recentes de {player.name} em {competition}.")
        if len(games) < self.count:
            notes.append(f"⚠️ Pediste {self.count} jogos, mas o FotMob só tem {len(games)} em {competition} por "
                         f"{games[0].team}")
        if player.team and player.team != games[0].team:
            notes.append(f"⚠️ Jogos por {games[0].team}: o clube atual é {player.team}")
        story = last_games_story(player, games, league_id, competition, possessive(props),
                                 self._short_names(league_id), self.count, now)
        story.notes.extend(notes)
        return story

    def _in_progress(self, game: LeagueGame, now: datetime) -> bool:
        """Se o jogo ainda decorre; só lê a página do jogo quando começou há pouco tempo."""
        return now - game.kickoff < MAX_GAME_TIME and not self.client.match(game.page_url).finished

    def _short_names(self, league_id: int) -> dict[int, str]:
        """Nomes curtos das equipas da liga; sem a classificação, o post sai com os nomes completos."""
        try:
            return self.client.league_short_names(league_id)
        except FotmobError as exc:
            log.info("Sem nomes curtos da liga %s: %s", league_id, exc)
            return {}
