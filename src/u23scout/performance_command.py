"""Comando /performance do Telegram: copy do último jogo de um jogador, a pedido (ver player_command)."""

from __future__ import annotations

from datetime import datetime

from .analyst import StoryFacts
from .fotmob import FotmobClient, RecentMatch
from .highlights import mark_leads
from .notifier import Notifier
from .performances import FotmobStoryFactory
from .pipeline import AgeVerifier
from .player_command import NothingToSend, PlayerCommand
from .publisher import StoryPublisher
from .topics import PERFORMANCES

MAX_MATCHES = 3       # jogos lidos à procura de um terminado e com estatísticas


class PerformanceCommand(PlayerCommand):
    """Responde com a exibição do jogador no último jogo."""

    name = "performance"
    topic = PERFORMANCES

    def __init__(self, client: FotmobClient, factory: FotmobStoryFactory, verifier: AgeVerifier,
                 publisher: StoryPublisher, notifier: Notifier) -> None:
        """Cria o comando.

        Args:
            client: Cliente do FotMob.
            factory: Construtor da história a partir da exibição.
            verifier: Ver PlayerCommand.
            publisher: Ver PlayerCommand.
            notifier: Ver PlayerCommand.
        """
        super().__init__(client, verifier, publisher, notifier)
        self.factory = factory

    def _story(self, player_id: int, now: datetime) -> StoryFacts:
        """História do jogo mais recente já terminado e com estatísticas do jogador.

        Um jogo a decorrer ou sem estatísticas (ligas menos cobertas) é saltado, e os detalhes dizem-no.
        """
        skipped: list[str] = []
        for recent in self.client.recent_matches(player_id)[:MAX_MATCHES]:
            match = self.client.match(recent.page_url)
            if not match.finished:
                skipped.append(_skip_note(recent, "ainda não terminou"))
                continue
            mark_leads(match)
            player = next((p for p in match.players if p.player_id == player_id), None)
            story = self.factory.build(player, match, now) if player and player.minutes > 0 else None
            if story is None or not story.bullets:
                skipped.append(_skip_note(recent, "não tem estatísticas suficientes"))
                continue
            story.notes.extend(skipped)
            return story
        raise NothingToSend("Não encontrei um jogo recente deste jogador com estatísticas no FotMob.")


def _skip_note(match: RecentMatch, reason: str) -> str:
    """Aviso de que o jogo mais recente não foi o usado."""
    return f"⚠️ Há um jogo mais recente, {match.home} v {match.away} ({match.kickoff:%d/%m}), que {reason}"
