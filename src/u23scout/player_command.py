"""Base dos comandos do Telegram que pedem um jogador (/performance, /season, /last4games…).

O Telegram entrega o comando a um Cloudflare Worker (deploy/telegram-worker), que acorda o workflow do comando; este
corre `python -m u23scout.main --<comando>=<nome ou id>`. Ao contrário das notificações automáticas, não há limite de
idade, de números nem de repetições: quem pede decide.

Padrão Template Method: a base encontra o jogador, escolhe entre homónimos, publica e responde às falhas; cada comando
só sabe construir a sua história.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import UTC, datetime

from .analyst import StoryFacts
from .fotmob import FotmobClient, FotmobError, PlayerRef
from .llm import LLMError
from .notifier import Notifier
from .pipeline import AgeVerifier
from .players import fold
from .publisher import StoryPublisher

log = logging.getLogger(__name__)

ANY_AGE = 99          # os comandos aceitam jogadores de qualquer idade
MAX_OPTIONS = 8       # jogadores mostrados quando o nome é ambíguo


class NothingToSend(Exception):
    """Não há história para este jogador; a mensagem é a resposta dada no chat."""


class PlayerCommand(ABC):
    """Responde a um pedido sobre um jogador: encontra-o, constrói a história e envia o copy."""

    #: Nome do comando, sem a barra (também o das opções tocáveis: /<nome>_<id>).
    name: str
    #: Tópico do chat onde seguem as respostas (ver topics).
    topic: str

    def __init__(self, client: FotmobClient, verifier: AgeVerifier, publisher: StoryPublisher,
                 notifier: Notifier) -> None:
        """Cria o comando.

        Args:
            client: Cliente do FotMob.
            verifier: Preenche a idade e a foto livre (com ANY_AGE, para não excluir ninguém).
            publisher: Escreve o copy e envia-o com as imagens.
            notifier: Canal das respostas em texto (escolha do jogador, erros).
        """
        self.client = client
        self.verifier = verifier
        self.publisher = publisher
        self.notifier = notifier

    @property
    def usage(self) -> str:
        """Resposta a um comando sem nome."""
        return f"Escreve o nome do jogador a seguir ao comando. Exemplo: /{self.name} Lamine Yamal"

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
        except NothingToSend as exc:
            return self._reply(str(exc))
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

    @abstractmethod
    def _story(self, player_id: int, now: datetime) -> StoryFacts:
        """História a enviar sobre o jogador.

        Raises:
            NothingToSend: se não houver o que enviar (a mensagem segue para o chat).
            FotmobError: se o FotMob falhar.
        """

    def _reply(self, text: str) -> bool:
        """Responde em texto no tópico do comando."""
        return self.notifier.send_text(text, self.topic)

    def _answer(self, query: str, now: datetime, previous: str) -> bool:
        """Corpo de run(), sem o tratamento de erros."""
        if not query:
            return self._reply(self.usage)
        player_id = int(query) if query.isdecimal() else self._find(query)
        if player_id is None:
            return True  # a lista de jogadores já seguiu
        story = self._story(player_id, now)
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
            raise NothingToSend(f"Não encontrei nenhum jogador chamado «{name}» no FotMob.")
        chosen = choose(players, name)
        if chosen is None:
            lines = [f"{p.name} ({p.team or 'sem clube'})\n/{self.name}_{p.player_id}" for p in players[:MAX_OPTIONS]]
            self._reply("Há vários jogadores com esse nome. Toca no que queres:\n\n" + "\n\n".join(lines))
            return None
        return chosen.player_id


def choose(players: list[PlayerRef], name: str) -> PlayerRef | None:
    """O jogador pedido: o único resultado ou o único com exatamente esse nome; None se houver dúvida."""
    if len(players) == 1:
        return players[0]
    exact = [p for p in players if fold(p.name) == fold(name)]
    return exact[0] if len(exact) == 1 else None
