"""Orquestração de uma execução: recolher → triar → extrair → verificar idade → escrever copy → notificar."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime

from .analyst import StoryAnalyst, StoryFacts
from .article import ArticleFetcher
from .copywriter import Copywriter
from .media import MediaBuilder
from .notifier import Notification, Notifier
from .players import PlayerLookup, age_on
from .sources import NewsCollector
from .state import SeenStore, story_key

log = logging.getLogger(__name__)

CATEGORY_LABELS = {
    "performance": "Exibição", "stats": "Estatísticas", "record": "Recorde", "transfer": "Transferência",
    "quote": "Declarações", "callup": "Convocatória", "award": "Prémio", "debut": "Estreia", "injury": "Lesão",
    "news": "Notícia",
}


class AgeVerifier:
    """Confirma a idade com a Wikidata e decide se o jogador conta como sub-23."""

    def __init__(self, lookup: PlayerLookup, max_age: int) -> None:
        """Cria o verificador.

        Args:
            lookup: Pesquisa de jogadores.
            max_age: Idade máxima aceite (inclusive).
        """
        self.lookup = lookup
        self.max_age = max_age

    def apply(self, story: StoryFacts, today: date) -> bool:
        """Preenche a idade verificada e a foto livre, e diz se a história deve seguir.

        Regras: idade da Wikidata quando existe; se a Wikidata contradiz o texto (possível homónimo),
        confia-se no texto e regista-se o conflito; sem nenhuma idade, segue marcada como não verificada.

        Args:
            story: História a verificar (é alterada).
            today: Data de referência.

        Returns:
            True se o jogador tem (ou pode ter) até max_age anos.
        """
        info = None
        for name in dict.fromkeys(n for n in (story.full_name, story.player_name) if n):
            info = self.lookup.lookup(name, story.club)
            if info:
                break
        if info:
            story.wikimedia_image = info.image_url
        if info and info.birth_date:
            wiki_age = age_on(info.birth_date, today)
            if wiki_age <= self.max_age:
                story.verified_age = wiki_age
                return True
            if story.age_in_text is not None and story.age_in_text <= self.max_age:
                story.notes.append(f"Wikidata ({info.label}) indica {wiki_age} anos: possível homónimo")
                story.wikimedia_image = None
                return True
            log.info("Rejeitado %s: %d anos (Wikidata)", story.player_name, wiki_age)
            return False
        if story.age_in_text is not None:
            if story.age_in_text > self.max_age:
                return False
            story.notes.append("Idade só confirmada pelo texto da notícia")
            return True
        story.notes.append("⚠️ Idade não verificada: confirma antes de publicar")
        return True


class ScoutPipeline:
    """Executa um ciclo completo do monitor."""

    def __init__(self, collector: NewsCollector, analyst: StoryAnalyst, fetcher: ArticleFetcher,
                 verifier: AgeVerifier, copywriter: Copywriter, media: MediaBuilder, notifier: Notifier,
                 store: SeenStore, *, max_item_age_hours: int, min_score: int, max_notifications: int) -> None:
        """Liga todas as peças. Ver config.yaml para o significado dos parâmetros."""
        self.collector = collector
        self.analyst = analyst
        self.fetcher = fetcher
        self.verifier = verifier
        self.copywriter = copywriter
        self.media = media
        self.notifier = notifier
        self.store = store
        self.max_item_age_hours = max_item_age_hours
        self.min_score = min_score
        self.max_notifications = max_notifications

    def run(self, now: datetime | None = None) -> int:
        """Corre um ciclo.

        Args:
            now: Momento de referência (útil nos testes).

        Returns:
            Número de notificações enviadas.
        """
        now = now or datetime.now(UTC)
        try:
            return self._run(now)
        finally:
            self.store.save(now)  # grava mesmo se o LLM falhar a meio, para não repetir notificações

    def _run(self, now: datetime) -> int:
        """Corpo de run(), sem a gravação do estado."""
        fresh = [i for i in self.collector.collect(self.max_item_age_hours, now) if not self.store.has_item(i.uid)]
        if not fresh:
            log.info("Nada de novo")
            return 0
        candidates = self.analyst.prefilter(fresh)
        selected_uids = {c.uid for c in candidates}
        for item in fresh:
            if item.uid not in selected_uids:
                self.store.add_item(item.uid, now)

        stories = self._analyse(candidates, now)
        sent = 0
        for story in stories[: self.max_notifications]:
            if self._notify(story):
                self.store.add_story(story_key(story.player_name, story.category, now), now)
                sent += 1
        log.info("Enviadas %d notificações", sent)
        return sent

    def _analyse(self, candidates: list, now: datetime) -> list[StoryFacts]:
        """Extrai e verifica as histórias; devolve a melhor por jogador+categoria, ordenadas por relevância."""
        best: dict[str, StoryFacts] = {}
        for item in candidates:
            article = self.fetcher.fetch(item.link)
            story = self.analyst.extract(item, article.text, article.image_url)
            self.store.add_item(item.uid, now)
            if not story or story.score < self.min_score:
                continue
            key = story_key(story.player_name, story.category, now)
            if self.store.has_story(key) or not self.verifier.apply(story, now.date()):
                continue
            if key not in best or story.score > best[key].score:
                best[key] = story
        return sorted(best.values(), key=lambda s: s.score, reverse=True)

    def _notify(self, story: StoryFacts) -> bool:
        """Escreve o copy, prepara as imagens e envia a notificação de uma história."""
        result = self.copywriter.write(story)
        if not result.text:
            log.warning("Copy vazio para %s", story.player_name)
            return False
        story.notes.extend(result.warnings)
        return self.notifier.send(Notification(copy=result.text, details=self.details(story),
                                               photos=self.media.build(story), slug=story.player_name))

    @staticmethod
    def details(story: StoryFacts) -> str:
        """Texto de contexto enviado a seguir ao copy."""
        age = story.best_age
        if age is None:
            age_txt = "idade ?"
        else:
            age_txt = f"{age} anos" + (" ✅" if story.verified_age is not None else "")
        lines = [
            f"🏷 {CATEGORY_LABELS.get(story.category, story.category)} · relevância {story.score}/10",
            f"👤 {story.player_name} ({age_txt})" + (f" · {story.club}" if story.club else ""),
        ]
        if story.stats:
            lines.append("📊 " + " · ".join(f"{label}: {value}" for label, value in story.stats))
        lines += [f"• {fact}" for fact in story.facts]
        lines += story.notes
        if story.credit:
            lines.append(f"🔎 Fonte dos dados: {story.credit}")
        lines.append(f"📰 {story.item.source}: {story.item.title}")
        lines.append(story.item.link)
        return "\n".join(lines)
