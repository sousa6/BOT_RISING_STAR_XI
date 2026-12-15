"""Orquestração de uma execução: recolher → triar → extrair → verificar idade → escrever copy → notificar."""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime

from .analyst import StoryAnalyst, StoryFacts
from .article import Article, ArticleFetcher
from .copywriter import Copywriter
from .matchstats import MatchSource
from .media import MediaBuilder
from .notifier import Notification, Notifier
from .players import PlayerInfo, PlayerLookup, age_on
from .sources import NewsCollector
from .state import SeenStore, same_story, story_key
from .statleaders import StatLeaderSource
from .talents import TalentListSource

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

    def limit(self, story: StoryFacts) -> int:
        """Idade máxima da história: a própria (liderança de uma estatística, sub-24) ou a geral."""
        return story.age_limit if story.age_limit is not None else self.max_age

    def apply(self, story: StoryFacts, today: date) -> bool:
        """Preenche a idade verificada e a foto livre, e diz se a história deve seguir.

        Regras: idade da Wikidata quando existe; se a Wikidata contradiz o texto (possível homónimo),
        confia-se no texto e regista-se o conflito; sem nenhuma idade, segue marcada como não verificada.

        Args:
            story: História a verificar (é alterada).
            today: Data de referência.

        Returns:
            True se o jogador tem (ou pode ter) até max_age anos (ou até story.age_limit, numa liderança).
        """
        limit = self.limit(story)
        if story.ranking:  # ranking de uma fonte de dados: o escalão da fonte define a idade
            if story.ranking_age_limit is not None and story.ranking_age_limit <= limit:
                return True
            log.info("Rejeitado ranking %s: escalão %s", story.player_name, story.ranking_age_limit or "desconhecido")
            return False
        if story.talents:  # lista de talentos: as idades vêm da fonte, jogador a jogador
            return True
        if story.age_source and story.verified_age is not None:
            return self._structured_age(story, today)
        info = None
        for name in dict.fromkeys(n for n in (story.full_name, story.player_name) if n):
            info = self.lookup.lookup(name, story.club)
            if info:
                break
        if info and info.birth_date:
            wiki_age = age_on(info.birth_date, today)
            if wiki_age <= limit:
                self._adopt(story, info)
                story.verified_age = wiki_age
                return True
            young_in_text = any(a is not None and a <= limit for a in (story.age_in_text, story.age_group))
            if young_in_text:
                story.notes.append(f"Wikidata ({info.label}) indica {wiki_age} anos: possível homónimo")
                return True  # outra pessoa: não se usa a foto nem a nacionalidade dela
            log.info("Rejeitado %s: %d anos (Wikidata)", story.player_name, wiki_age)
            return False
        if info:
            self._adopt(story, info)
        if story.requires_verified_age:
            log.info("Rejeitado %s: idade não confirmada na Wikidata", story.player_name)
            return False
        if story.age_in_text is not None:
            if story.age_in_text > limit:
                return False
            story.notes.append("Idade só confirmada pelo texto da notícia")
            return True
        if story.age_group is not None and story.age_group <= limit:
            story.notes.append(f"Idade não confirmada: joga num escalão Sub-{story.age_group}")
            return True
        story.notes.append("⚠️ Idade não verificada: confirma antes de publicar")
        return True

    def _structured_age(self, story: StoryFacts, today: date) -> bool:
        """Idade de uma fonte estruturada (FotMob): decide sozinha; a Wikidata só dá a foto livre, se houver.

        A foto só é usada se a data de nascimento da Wikidata der a mesma idade (evita a foto de um homónimo). Uma
        falha da Wikidata (429 nos IPs do GitHub Actions) não impede a história de seguir.
        """
        if story.verified_age is None or story.verified_age > self.limit(story):
            log.info("Rejeitado %s: %s anos (%s)", story.player_name, story.verified_age, story.age_source)
            return False
        story.notes.append(f"Idade confirmada pelo {story.age_source}")
        info = self.lookup.lookup(story.full_name or story.player_name, story.club)
        same_person = info is not None and (info.birth_date is None
                                            or age_on(info.birth_date, today) == story.verified_age)
        if info and info.image_url and same_person:
            story.wikimedia_image = info.image_url
        return True

    @staticmethod
    def _adopt(story: StoryFacts, info: PlayerInfo) -> None:
        """Usa os dados da Wikidata do jogador confirmado: foto livre, nome completo e país (com o código da bandeira).

        O país da Wikidata (com código ISO verificado) prevalece sobre o que o LLM leu no texto.
        """
        story.wikimedia_image = info.image_url
        story.full_name = story.full_name or info.label
        if info.nationality_code:
            story.nationality, story.nationality_code = info.nationality or story.nationality, info.nationality_code
        else:
            story.nationality = story.nationality or info.nationality


class CompetitionPriority:
    """Dá um bónus de relevância às histórias das competições prioritárias."""

    def __init__(self, competitions: list[list[str]], bonus: int) -> None:
        """Cria a regra.

        Args:
            competitions: Para cada competição, os seus nomes alternativos.
            bonus: Pontos a somar à relevância (máximo 10).
        """
        self.aliases = [[a.lower() for a in names] for names in competitions]
        self.bonus = bonus

    def matches(self, competition: str | None) -> bool:
        """Indica se a competição é prioritária (comparação sem maiúsculas e por inclusão)."""
        if not competition:
            return False
        name = competition.lower()
        return any(alias in name for names in self.aliases for alias in names)

    def apply(self, story: StoryFacts) -> None:
        """Soma o bónus à relevância da história, se a competição for prioritária."""
        if self.matches(story.competition):
            story.score = min(10, story.score + self.bonus)
            story.notes.append(f"⭐ Competição prioritária: {story.competition}")


_MATCH_UID = re.compile(r"^(fm|fx)\d+-p\d+$")  # exibições do FotMob ("fm…") e da API-Football ("fx…")


def is_match_performance(story: StoryFacts) -> bool:
    """Se é uma exibição lida de uma fonte de estatísticas logo após o jogo (FotMob ou API-Football)."""
    return bool(_MATCH_UID.match(story.item.uid))


def story_kind(story: StoryFacts) -> str:
    """Tipo de história para evitar repetições: o mesmo jogador pode ter uma de cada tipo por dia."""
    if story.talents:
        return "talents"
    if story.category in ("performance", "record"):  # um recorde é quase sempre batido no próprio jogo
        return "performance"
    if story.leads or story.category == "stats":
        return "stats"
    return "news"


def urgency(story: StoryFacts) -> int:
    """Ordem de envio: 0 exibições do FotMob, 1 notícias, 2 o que pode esperar (líderes, listas de talentos)."""
    if is_match_performance(story):
        return 0
    return 2 if story.leads or story.talents else 1


class ScoutPipeline:
    """Executa um ciclo completo do monitor."""

    def __init__(self, collector: NewsCollector, analyst: StoryAnalyst, fetcher: ArticleFetcher,
                 verifier: AgeVerifier, copywriter: Copywriter, media: MediaBuilder, notifier: Notifier,
                 store: SeenStore, *, max_item_age_hours: int, min_score: int, max_notifications: int,
                 priority: CompetitionPriority | None = None, match_source: MatchSource | None = None,
                 match_min_score: int = 7, max_extractions: int = 20,
                 talent_source: TalentListSource | None = None,
                 stat_leader_source: StatLeaderSource | None = None,
                 match_always_rating: float | None = None, max_match_notifications: int = 25) -> None:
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
        self.priority = priority or CompetitionPriority([], 0)
        self.match_source = match_source
        self.match_min_score = match_min_score
        self.max_extractions = max_extractions
        self.talent_source = talent_source
        self.stat_leader_source = stat_leader_source
        self.match_always_rating = match_always_rating
        self.max_match_notifications = max_match_notifications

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
        candidates: list[tuple[StoryFacts, int]] = []
        if self.talent_source:  # lista de talentos do dia (relevância 10: sai primeiro)
            candidates += [(s, 0) for s in self.talent_source.collect(now)]
        if self.stat_leader_source:  # lideranças de estatísticas sub-24 por publicar (sem limiar próprio)
            candidates += [(s, 0) for s in self.stat_leader_source.collect(now)]
        if self.match_source:  # exibições logo após o jogo; com nota >= match_always_rating saem sempre
            candidates += [(s, self._match_threshold(s)) for s in self.match_source.collect(now)]
        candidates += [(s, self.min_score) for s in self._news_stories(now)]
        if not candidates:
            log.info("Nada de novo")
            return 0
        sent = 0
        chosen, overflow = self._select(candidates, now)
        if self.match_source:  # exibições que não couberam nesta execução seguem na próxima
            self.match_source.defer([s for s in overflow if s.category == "performance"])
        for story in chosen:
            if self._notify(story):
                self.store.add_story(story_key(story.player_name, now, story_kind(story)), now)
                if story.talents and self.talent_source:
                    self.talent_source.mark_posted(story, now)
                if story.leads and self.stat_leader_source:
                    self.stat_leader_source.mark_posted(story, now)
                sent += 1
        log.info("Enviadas %d notificações", sent)
        return sent

    def _match_threshold(self, story: StoryFacts) -> int:
        """Relevância mínima de uma exibição: nenhuma se a nota chega a match_always_rating."""
        if self.match_always_rating is not None and (story.rating or 0) >= self.match_always_rating:
            return 0
        return self.match_min_score

    def _news_stories(self, now: datetime) -> list[StoryFacts]:
        """Notícias novas → triagem → extração (com bónus das competições prioritárias)."""
        fresh = [i for i in self.collector.collect(self.max_item_age_hours, now) if not self.store.has_item(i.uid)]
        if not fresh:
            return []
        selected = self.analyst.prefilter(fresh)
        selected_uids = {c.uid for c in selected}
        for item in fresh:
            if item.uid not in selected_uids:
                self.store.add_item(item.uid, now)
        if len(selected) > self.max_extractions:  # as restantes não ficam vistas: seguem na próxima execução
            log.info("Extração limitada a %d de %d notícias; as restantes ficam para a próxima execução",
                     self.max_extractions, len(selected))
            selected = selected[: self.max_extractions]
        stories = []
        for item in selected:
            article = self.fetcher.fetch(item.page_to_read) if item.page_to_read else Article("", None)
            text = "\n\n".join(t for t in (item.body, article.text) if t)  # publicação + artigo partilhado
            story = self.analyst.extract(item, text, article.image_url or item.image_url, now=now)
            self.store.add_item(item.uid, now)
            if story:
                self.priority.apply(story)
                stories.append(story)
        return stories

    def _select(self, candidates: list[tuple[StoryFacts, int]],
                now: datetime) -> tuple[list[StoryFacts], list[StoryFacts]]:
        """Aplica o limiar, evita repetições e verifica a idade; a melhor por jogador, dia e tipo de história.

        Ordem: primeiro as exibições logo após o jogo, depois as notícias, por fim o que pode esperar (líderes de
        estatísticas e listas de talentos, que voltam na execução seguinte); dentro de cada grupo, por relevância.
        As exibições do FotMob têm um limite próprio (max_match_notifications); o resto partilha max_notifications.
        A verificação da idade só é feita às que cabem no limite: cada verificação custa pedidos à Wikidata (que
        trava os IPs partilhados do GitHub Actions).

        Returns:
            (histórias a enviar, por relevância; histórias acima do limiar que não couberam nesta execução).
        """
        best: dict[str, StoryFacts] = {}
        overflow: list[StoryFacts] = []
        used = {True: 0, False: 0}  # exibições do FotMob / restantes
        for story, threshold in sorted(candidates, key=lambda c: (urgency(c[0]), -c[0].score)):
            key = story_key(story.player_name, now, story_kind(story))
            if story.score < threshold:
                log.info("Abaixo da relevância mínima (%d < %d): %s — %s", story.score, threshold,
                         story.player_name, story.item.title[:80])
                continue
            if self.store.has_story(key) or any(same_story(key, known) for known in best):
                log.info("Já enviado hoje: %s", story.player_name)
                continue
            is_match = is_match_performance(story)
            if used[is_match] >= (self.max_match_notifications if is_match else self.max_notifications):
                overflow.append(story)
                continue
            if self.verifier.apply(story, now.date()):
                best[key] = story
                used[is_match] += 1
        return sorted(best.values(), key=lambda s: (urgency(s), -s.score)), overflow

    def _notify(self, story: StoryFacts) -> bool:
        """Escreve o copy, prepara as imagens e envia a notificação de uma história."""
        result = self.copywriter.write(story)
        if not result.text:
            log.warning("Copy vazio para %s", story.player_name)
            return False
        story.notes.extend(result.warnings)
        story.card_stats = result.card  # o cartão mostra só números que estão no tweet
        log.info("A enviar %s (%s, acontecimento %s, %s): %s", story.player_name, result.format,
                 story.event_date or "?", story.item.source, story.item.title[:90])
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
