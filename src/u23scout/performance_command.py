"""Comando /performance do Telegram: copy do último jogo de um jogador, a pedido.

O Telegram entrega o comando a um Cloudflare Worker (deploy/telegram-worker), que acorda o workflow
performance.yml; este corre `python -m u23scout.main --performance=<nome ou id>`. Ao contrário das notificações
automáticas, não há limite de idade, de nota nem de repetições: quem pede decide.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from .analyst import StoryFacts
from .fotmob import FotmobClient, FotmobError, PlayerRef, RecentMatch
from .highlights import mark_leads
from .llm import LLMError
from .performances import FotmobStoryFactory
from .pipeline import AgeVerifier
from .players import fold
from .publisher import StoryPublisher
from .topics import PERFORMANCES

log = logging.getLogger(__name__)

ANY_AGE = 99          # o comando aceita jogadores de qualquer idade
MAX_OPTIONS = 8       # jogadores mostrados quando o nome é ambíguo
MAX_MATCHES = 3       # jogos lidos à procura de um terminado e com estatísticas
USAGE = "Escreve o nome do jogador a seguir ao comando. Exemplo: /performance Lamine Yamal"


class PerformanceCommand:
    """Responde a um pedido de exibição: encontra o jogador, lê o último jogo e envia o copy."""

    def __init__(self, client: FotmobClient, factory: FotmobStoryFactory, verifier: AgeVerifier,
                 publisher: StoryPublisher, notifier) -> None:
        """Cria o comando.

        Args:
            client: Cliente do FotMob.
            factory: Construtor da história a partir da exibição.
            verifier: Preenche a idade e a foto livre (com ANY_AGE, para não excluir ninguém).
            publisher: Escreve o copy e envia-o com as imagens.
            notifier: Canal das respostas em texto (escolha do jogador, erros).
        """
        self.client = client
        self.factory = factory
        self.verifier = verifier
        self.publisher = publisher
        self.notifier = notifier

    def run(self, query: str, now: datetime | None = None, previous: str = "") -> bool:
        """Trata um pedido. Responde sempre no chat, também quando falha.

        Args:
            query: Nome do jogador ou o seu id do FotMob (só algarismos).
            now: Momento de referência (útil nos testes).
            previous: Copy já enviado, quando o pedido vem do botão «Outra versão».

        Returns:
            False se houve um erro (a execução fica marcada como falhada no GitHub).
        """
        try:
            return self._answer(" ".join(query.split()), now or datetime.now(UTC), previous.strip())
        except FotmobError as exc:
            log.error("FotMob: %s", exc)
            self._reply("⚠️ O FotMob não respondeu como esperado. Tenta outra vez daqui a pouco.")
        except LLMError as exc:
            log.error("LLM: %s", exc)
            self._reply("⚠️ O LLM falhou a escrever o copy. Tenta outra vez daqui a pouco.")
        except Exception:
            log.exception("Erro inesperado no comando")
            self._reply("⚠️ Erro inesperado. Os detalhes estão no log do GitHub Actions.")
        return False

    def _reply(self, text: str) -> bool:
        """Responde em texto no tópico das exibições."""
        return self.notifier.send_text(text, PERFORMANCES)

    def _answer(self, query: str, now: datetime, previous: str) -> bool:
        """Corpo de run(), sem o tratamento de erros."""
        if not query:
            return self._reply(USAGE)
        player_id = int(query) if query.isdecimal() else self._find(query)
        if player_id is None:
            return True  # a resposta (lista ou "não encontrei") já seguiu
        story = self._latest_story(player_id, now)
        if story is None:
            return self._reply("Não encontrei um jogo recente deste jogador com estatísticas no FotMob.")
        if not self.verifier.apply(story, now.date()):
            story.notes.append("⚠️ Idade não confirmada: confirma antes de publicar")
        story.previous_copies = [previous] if previous else []
        if self.publisher.publish(story):
            return True
        self._reply(f"⚠️ Não consegui escrever ou enviar o copy de {story.player_name}. Tenta outra vez.")
        return False

    def _find(self, name: str) -> int | None:
        """Id do jogador com este nome; se não for claro qual é, responde com as opções e devolve None."""
        players = self.client.search_players(name)
        if not players:
            self._reply(f"Não encontrei nenhum jogador chamado «{name}» no FotMob.")
            return None
        chosen = choose(players, name)
        if chosen is None:
            lines = [f"{p.name} ({p.team or 'sem clube'})\n/performance_{p.player_id}" for p in players[:MAX_OPTIONS]]
            self._reply("Há vários jogadores com esse nome. Toca no que queres:\n\n" + "\n\n".join(lines))
            return None
        return chosen.player_id

    def _latest_story(self, player_id: int, now: datetime) -> StoryFacts | None:
        """História do jogo mais recente já terminado e com estatísticas do jogador, ou None.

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
        return None


def choose(players: list[PlayerRef], name: str) -> PlayerRef | None:
    """O jogador pedido: o único resultado ou o único com exatamente esse nome; None se houver dúvida."""
    if len(players) == 1:
        return players[0]
    exact = [p for p in players if fold(p.name) == fold(name)]
    return exact[0] if len(exact) == 1 else None


def _skip_note(match: RecentMatch, reason: str) -> str:
    """Aviso de que o jogo mais recente não foi o usado."""
    return f"⚠️ Há um jogo mais recente, {match.home} v {match.away} ({match.kickoff:%d/%m}), que {reason}"
