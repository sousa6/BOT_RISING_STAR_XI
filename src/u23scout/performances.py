"""Exibições de jogadores sub-23 logo após os jogos, a partir do FotMob.

Em cada execução:
1. uma vez por dia e por liga, lê o calendário e guarda os jogos de hoje;
2. ~2 horas depois do início, lê a página do jogo (estado, nota FotMob, estatísticas, idade, seleção, posição);
3. quando terminou, escolhe os jogadores até max_age com uma exibição de destaque e prepara a história, já com as
   linhas do post escolhidas (highlights.StatSelector).

A idade e a seleção vêm do próprio FotMob: não é preciso a Wikidata (que trava os IPs do GitHub Actions) para
decidir se o jogador é sub-23. As histórias que não couberem no limite de notificações de uma execução ficam
guardadas e seguem na execução seguinte (ver defer).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from .analyst import StoryFacts
from .countries import iso_code
from .fotmob import FotmobClient, FotmobError, MatchData, PlayerPerformance
from .highlights import StatSelector, mark_leads, stat_summary
from .sources import NewsItem

log = logging.getLogger(__name__)

UID_PREFIX = "fm"


@dataclass(frozen=True)
class TrackedLeague:
    """Liga acompanhada no FotMob (id da página /leagues/<id>)."""

    league_id: int
    name: str = ""


@dataclass(frozen=True)
class StandoutRules:
    """Critérios para uma exibição sub-23 ser candidata a post (ver match_stats em config.yaml).

    Attributes:
        max_age: Idade máxima (inclusive).
        min_minutes: Minutos mínimos jogados.
        min_rating: Nota FotMob mínima sem golo/assistência nem MOTM.
        exceptional_rating: Nota a partir da qual a exibição é excecional (frase de abertura no post).
        always_rating: Nota a partir da qual a exibição conta mesmo com menos de min_minutes (suplentes); None =
            os minutos mínimos valem para todos.
    """

    max_age: int = 23
    min_minutes: int = 30
    min_rating: float = 7.5
    exceptional_rating: float = 9.0
    always_rating: float | None = None

    def is_standout(self, player: PlayerPerformance) -> bool:
        """Sub-23 com nota >= always_rating (com quaisquer minutos), ou com minutos e nota alta, golo/assistência
        ou MOTM."""
        if player.age is None or player.age > self.max_age or player.minutes <= 0:
            return False
        rating = player.rating or 0
        if self.always_rating is not None and rating >= self.always_rating:
            return True
        if player.minutes < self.min_minutes:
            return False
        return rating >= self.min_rating or player.goals + player.assists > 0 or player.potm

    def score(self, player: PlayerPerformance) -> int:
        """Relevância 1-10 a partir de critérios objetivos.

        Base 4; +1 por cada degrau de nota (7.5, 8.0, 8.5, 9.0); até +2 por golos e assistências; +1 MOTM;
        +1 por ser o melhor do jogo em 2+ indicadores; +1 até aos 20 anos.
        """
        rating = player.rating or 0
        score = 4 + sum(rating >= step for step in (7.5, 8.0, 8.5, 9.0))
        score += min(2, player.goals + player.assists) + player.potm + (len(player.leads) >= 2)
        score += player.age is not None and player.age <= 20
        return max(1, min(10, score))

    def exceptional(self, player: PlayerPerformance) -> bool:
        """Nota excecional ou 3+ golos/assistências."""
        return (player.rating or 0) >= self.exceptional_rating or player.goals + player.assists >= 3


class FotmobStoryFactory:
    """Transforma uma exibição do FotMob numa StoryFacts pronta para o resto do pipeline."""

    def __init__(self, selector: StatSelector | None = None, rules: StandoutRules | None = None) -> None:
        """Cria a fábrica.

        Args:
            selector: Escolha das linhas do post.
            rules: Critérios (relevância e exibição excecional).
        """
        self.selector = selector or StatSelector()
        self.rules = rules or StandoutRules()

    def build(self, player: PlayerPerformance, match: MatchData, now: datetime) -> StoryFacts:
        """Cria a história de uma exibição."""
        conceded = match.conceded(player.team)
        bullets = [b.text for b in self.selector.select(player, conceded)]
        item = NewsItem(uid=f"{UID_PREFIX}{match.match_id}-p{player.player_id}",
                        title=f"{player.name} vs {player.opponent} ({match.league})", link=match.url, summary="",
                        source="FotMob", published=now)
        event = (match.kickoff or now).date()
        facts = [f"Final score: {match.result}", f"{player.minutes} minutes played"]
        if player.rating:
            facts.append(f"FotMob rating {player.rating:.1f}")
        if player.potm:
            facts.append("Player of the match")
        if conceded == 0 and "CLEAN SHEET" in bullets:
            facts.append("Clean sheet for his team")
        return StoryFacts(
            item=item, player_name=player.name, full_name=player.name, category="performance", facts=facts,
            stats=stat_summary(player), score=self.rules.score(player), club=player.team, position=player.position,
            nationality=player.country, nationality_code=iso_code(player.country_code), competition=match.league,
            opponent=player.opponent, requires_verified_age=True, verified_age=player.age, age_source="FotMob",
            event_date=event, bullets=bullets, rating=player.rating, exceptional=self.rules.exceptional(player),
            match_url=f"{match.url}#{match.match_id}",
        )


class FotmobMatchSource:
    """Descobre jogos terminados das ligas acompanhadas e devolve as exibições sub-23 de destaque."""

    def __init__(self, client: FotmobClient, meta: dict, leagues: list[TrackedLeague], rules: StandoutRules, *,
                 check_after_minutes: int = 115, max_attempts: int = 6, max_matches_per_run: int = 15,
                 factory: FotmobStoryFactory | None = None) -> None:
        """Cria a fonte.

        Args:
            client: Cliente do FotMob.
            meta: Secção "meta" do estado (calendário, jogos tratados e histórias adiadas).
            leagues: Ligas acompanhadas.
            rules: Critérios de destaque.
            check_after_minutes: Minutos depois do início em que se verifica se o jogo acabou.
            max_attempts: Verificações por jogo antes de desistir (prolongamentos, atrasos).
            max_matches_per_run: Páginas de jogos lidas por execução (o resto fica para a seguinte).
            factory: Construtor de histórias.
        """
        self.client = client
        state = meta.setdefault("fotmob", {})
        self.schedule: dict[str, str] = state.setdefault("schedule", {})     # liga → último dia lido
        self.fixtures: dict[str, dict] = state.setdefault("fixtures", {})    # jogo → estado
        self.deferred: dict[str, list[int]] = state.setdefault("deferred", {})  # jogo → jogadores por enviar
        self.leagues = leagues
        self.rules = rules
        self.check_after = timedelta(minutes=check_after_minutes)
        self.max_attempts = max_attempts
        self.max_matches = max_matches_per_run
        self.factory = factory or FotmobStoryFactory(rules=rules)

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Histórias dos jogos que terminaram desde a última execução e das que ficaram adiadas. Nunca lança."""
        self._ensure_schedule(now)
        stories: list[StoryFacts] = []
        budget = self.max_matches
        for match_id in list(self.deferred):
            if budget <= 0:
                break
            budget -= 1
            stories += self._deferred_stories(match_id, now)
        for match_id in self._due(now)[:max(0, budget)]:
            stories += self._process(match_id, now)
        self._prune(now)
        log.info("FotMob: %d exibições sub-23 de destaque", len(stories))
        return stories

    def defer(self, stories: list[StoryFacts]) -> None:
        """Guarda as exibições que não couberam nesta execução, para a seguinte."""
        for story in stories:
            ids = parse_uid(story.item.uid)
            if ids:
                players = self.deferred.setdefault(ids[0], [])
                if ids[1] not in players:
                    players.append(ids[1])
        if stories:
            log.info("FotMob: %d exibições adiadas para a próxima execução", len(stories))

    def _ensure_schedule(self, now: datetime) -> None:
        """Lê o calendário de cada liga uma vez por dia e guarda os jogos de hoje."""
        today = now.date().isoformat()
        for league in self.leagues:
            key = str(league.league_id)
            if self.schedule.get(key) == today:
                continue
            try:
                fixtures = self.client.league_fixtures(league.league_id)
            except FotmobError as exc:
                log.warning("Calendário FotMob da liga %s indisponível: %s", league.name or key, exc)
                continue
            todays = [f for f in fixtures if f.kickoff.date().isoformat() == today]
            for fx in todays:
                self.fixtures.setdefault(fx.match_id, {
                    "kickoff": fx.kickoff.isoformat(), "page_url": fx.page_url, "league": fx.league,
                    "match": f"{fx.home} v {fx.away}", "attempts": 0, "done": fx.cancelled,
                })
            self.schedule[key] = today
            log.info("Calendário FotMob de %s (%s): %d jogos hoje", league.name or key, today, len(todays))

    def _due(self, now: datetime) -> list[str]:
        """Jogos por tratar cuja hora provável de fim já passou, do mais antigo para o mais recente."""
        due = []
        for match_id, fx in self.fixtures.items():
            kickoff = datetime.fromisoformat(fx["kickoff"])
            if not fx["done"] and now >= kickoff + self.check_after:
                due.append((kickoff, match_id))
        return [match_id for _, match_id in sorted(due)]

    def _load(self, match_id: str) -> MatchData | None:
        """Lê o jogo, ou None se a página falhar."""
        fx = self.fixtures[match_id]
        try:
            match = self.client.match(fx["page_url"])
        except FotmobError as exc:
            log.warning("Jogo FotMob %s (%s) indisponível: %s", match_id, fx.get("match"), exc)
            return None
        mark_leads(match)
        return match

    def _process(self, match_id: str, now: datetime) -> list[StoryFacts]:
        """Verifica um jogo; se terminou, devolve as exibições de destaque."""
        fx = self.fixtures[match_id]
        match = self._load(match_id)
        if match is None or (not match.finished and not match.cancelled):
            fx["attempts"] = fx.get("attempts", 0) + 1
            fx["done"] = fx["attempts"] >= self.max_attempts
            return []
        fx["done"] = True
        if match.cancelled:
            return []
        standouts = [p for p in match.players if self.rules.is_standout(p)]
        log.info("%s terminado: %d exibições sub-23 de destaque", fx.get("match"), len(standouts))
        return [self.factory.build(p, match, now) for p in standouts]

    def _deferred_stories(self, match_id: str, now: datetime) -> list[StoryFacts]:
        """Volta a montar as histórias adiadas de um jogo (relê a página, que pode ter dados atualizados)."""
        wanted = set(self.deferred.pop(match_id, []))
        if match_id not in self.fixtures:
            return []
        match = self._load(match_id)
        if match is None:
            self.deferred[match_id] = sorted(wanted)
            return []
        return [self.factory.build(p, match, now) for p in match.players if p.player_id in wanted]

    def _prune(self, now: datetime) -> None:
        """Esquece jogos com mais de 2 dias e histórias adiadas de jogos com mais de 30 horas."""
        cutoff, stale = now - timedelta(days=2), now - timedelta(hours=30)
        for match_id in [k for k, v in self.fixtures.items() if datetime.fromisoformat(v["kickoff"]) < cutoff]:
            del self.fixtures[match_id]
        for match_id in list(self.deferred):
            fx = self.fixtures.get(match_id)
            if not fx or datetime.fromisoformat(fx["kickoff"]) < stale:
                del self.deferred[match_id]


def parse_uid(uid: str) -> tuple[str, int] | None:
    """(jogo, jogador) de um uid de exibição do FotMob ("fm5795557-p1520063"), ou None se não for um."""
    if not uid.startswith(UID_PREFIX) or "-p" not in uid:
        return None
    match_id, _, player = uid[len(UID_PREFIX):].partition("-p")
    return (match_id, int(player)) if match_id and player.isdigit() else None
