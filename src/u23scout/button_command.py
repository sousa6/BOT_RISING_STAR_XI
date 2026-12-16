"""Botões «Outra versão» e «Não interessa» das histórias enviadas pelas execuções automáticas.

O Telegram entrega o toque ao Cloudflare Worker (deploy/telegram-worker), que acorda o workflow buttons.yml; este
corre `python -m u23scout.main --button=<version|reject> --post=<id>`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from .buttons import REJECT
from .feedback import FeedbackStore
from .llm import LLMError
from .notifier import Notifier
from .poststore import RETENTION, PostStore, StoredPost, sent_at
from .publisher import StoryPublisher
from .statebranch import StateBranch

log = logging.getLogger(__name__)

SCOUT_RUN = timedelta(minutes=18)  # uma execução do scout.yml dura até 15 minutos e só grava as histórias no fim
POLL_SECONDS = 20
TITLE_CHARS = 150
EXPIRED = f"⌛ Esta história já expirou: só guardo as dos últimos {RETENTION.days} dias."


class ButtonCommand:
    """Trata o toque num botão de uma história guardada em state/posts.json."""

    def __init__(self, posts: PostStore, feedback: FeedbackStore, publisher: StoryPublisher, notifier: Notifier,
                 branch: StateBranch | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o comando.

        Args:
            posts: Histórias enviadas (só leitura).
            feedback: Histórias rejeitadas.
            publisher: Escreve a nova versão e envia-a com as imagens.
            notifier: Canal das respostas em texto (confirmação, erros).
            branch: Ramo do GitHub onde se grava a rejeição; None grava só o ficheiro local.
            clock: Hora atual (substituível nos testes).
            sleep: Função de espera (substituível nos testes).
        """
        self.posts = posts
        self.feedback = feedback
        self.publisher = publisher
        self.notifier = notifier
        self.branch = branch
        self.clock = clock
        self.sleep = sleep

    def run(self, action: str, post_id: str, previous: str = "") -> bool:
        """Trata um toque. Responde sempre no chat, também quando falha.

        Args:
            action: buttons.VERSION ou buttons.REJECT.
            post_id: Id da história.
            previous: Copy da mensagem em que se tocou, que pode já ser uma segunda versão.

        Returns:
            False se houve um erro (a execução fica marcada como falhada no GitHub).
        """
        topic = None
        try:
            post = self._find(post_id)
            if post is None:
                return self.notifier.send_text(EXPIRED)
            topic = post.topic
            return self._reject(post) if action == REJECT else self._rewrite(post, previous)
        except LLMError as exc:
            log.error("LLM: %s", exc)
            self.notifier.send_text("⚠️ O LLM falhou a escrever outra versão. Tenta outra vez daqui a pouco.", topic)
        except Exception:
            log.exception("Erro inesperado no botão %s", action)
            self.notifier.send_text("⚠️ O botão falhou. Tenta outra vez; os detalhes estão no log do GitHub Actions.",
                                    topic)
        return False

    def _find(self, post_id: str) -> StoredPost | None:
        """A história deste id, ou None se já expirou.

        As mensagens chegam ao chat antes de a execução que as enviou gravar o estado: uma história recente que
        ainda não está no ficheiro é esperada até essa execução ter tempo de acabar.
        """
        post, sent = self.posts.get(post_id), sent_at(post_id)
        while post is None and self.branch and sent and self.clock() < sent + SCOUT_RUN:
            if self.branch.refresh():
                self.posts.reload()
                post = self.posts.get(post_id)
            if post is None:
                log.info("História %s ainda não gravada: nova tentativa em %d s", post_id, POLL_SECONDS)
                self.sleep(POLL_SECONDS)
        return post

    def _rewrite(self, post: StoredPost, previous: str) -> bool:
        """Escreve e envia outra versão, diferente da primeira e da que tinha o botão."""
        story = post.story
        story.previous_copies = list(dict.fromkeys(c for c in (post.copy, previous.strip()) if c))
        if self.publisher.publish(story, post.topic):
            return True  # a nova versão no chat é a confirmação
        self.notifier.send_text(f"⚠️ Não consegui escrever ou enviar outra versão de {story.player_name}. "
                                "Tenta outra vez.", post.topic)
        return False

    def _reject(self, post: StoredPost) -> bool:
        """Grava a rejeição e confirma no chat."""
        def change() -> bool:
            return self.feedback.reject(post.story, self.clock().date())

        added = (self.branch.save(self.feedback.path, change, "chore: registar história rejeitada [skip ci]")
                 if self.branch else change())
        title = post.story.item.title[:TITLE_CHARS]
        return self.notifier.send_text(
            f"👎 Registado, o filtro das notícias vai ter isto em conta: «{title}»" if added
            else f"👎 Já estava registado: «{title}»", post.topic)
