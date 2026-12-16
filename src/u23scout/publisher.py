"""Publicação de uma história: escreve o copy, prepara as imagens e envia a notificação.

Usado pelas execuções automáticas (pipeline) e pelo comando /performance do Telegram.
"""

from __future__ import annotations

import logging

from .analyst import StoryFacts
from .copywriter import Copywriter
from .health import COUNTERS, SENT
from .media import MediaBuilder
from .notifier import Notification, Notifier
from .topics import topic_of

log = logging.getLogger(__name__)

CATEGORY_LABELS = {
    "performance": "Exibição", "stats": "Estatísticas", "record": "Recorde", "transfer": "Transferência",
    "quote": "Declarações", "callup": "Convocatória", "award": "Prémio", "debut": "Estreia", "injury": "Lesão",
    "news": "Notícia",
}


class StoryPublisher:
    """Transforma uma história numa notificação e envia-a."""

    def __init__(self, copywriter: Copywriter, media: MediaBuilder, notifier: Notifier) -> None:
        """Cria o publicador.

        Args:
            copywriter: Redator do copy.
            media: Construtor das imagens.
            notifier: Canal de envio.
        """
        self.copywriter = copywriter
        self.media = media
        self.notifier = notifier

    def publish(self, story: StoryFacts) -> bool:
        """Escreve o copy, prepara as imagens e envia a notificação de uma história."""
        result = self.copywriter.write(story)
        if not result.text:
            log.warning("Copy vazio para %s", story.player_name)
            return False
        story.notes.extend(result.warnings)
        story.card_stats = result.card  # o cartão mostra só números que estão no tweet
        log.info("A enviar %s (%s, acontecimento %s, %s): %s", story.player_name, result.format,
                 story.event_date or "?", story.item.source, story.item.title[:90])
        topic = topic_of(story, result.format)
        sent = self.notifier.send(Notification(copy=result.text, details=self.details(story),
                                               photos=self.media.build(story), slug=story.player_name, topic=topic))
        if sent:
            COUNTERS[f"{SENT}{topic}"] += 1
        return sent

    @staticmethod
    def details(story: StoryFacts) -> str:
        """Texto de contexto enviado a seguir ao copy."""
        age = story.best_age
        if age is None:
            age_txt = "idade ?"
        else:
            age_txt = f"{age} anos" + (" ✅" if story.verified_age is not None else "")
        lines = [
            f"🏆 {story.competition}" if story.competition else "🏆 competição ?",
            f"🏷 {CATEGORY_LABELS.get(story.category, story.category)} · relevância {story.score}/10"
            + (f" · 📅 {story.event_date:%d/%m}" if story.event_date else ""),
            f"👤 {story.full_name or story.player_name} ({age_txt})" + (f" · {story.club}" if story.club else ""),
        ]
        if story.rating:
            lines.append(f"⭐ Nota FotMob {story.rating:.1f}")
        if story.stats:
            lines.append("📊 " + " · ".join(f"{label}: {value}" for label, value in story.stats))
        lines += [f"• {fact}" for fact in story.facts]
        lines += story.notes
        if story.credit:
            lines.append(f"🔎 Fonte dos dados: {story.credit}")
        lines.append(f"📰 {story.item.source}: {story.item.title}")
        if story.item.link:
            lines.append(story.item.link)
        return "\n".join(lines)
