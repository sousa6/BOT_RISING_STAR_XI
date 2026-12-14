"""Exibições de destaque em jogos terminados, a partir das estatísticas da API-Football.

Pensado para o plano gratuito (100 pedidos/dia):
- 1 pedido por dia para o calendário das competições acompanhadas;
- 1 pedido por jogo, depois da hora provável de fim (traz o estado e as estatísticas de todos os jogadores);
- um orçamento diário que nunca é ultrapassado.
A idade e a nacionalidade dos jogadores vêm depois da Wikidata (sem gastar pedidos da API).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

import requests

from .analyst import StoryFacts
from .http import DEFAULT_TIMEOUT, Throttle
from .players import strip_initials
from .sources import NewsItem

log = logging.getLogger(__name__)

BASE_URL = "https://v3.football.api-sports.io"
FINISHED = {"FT", "AET", "PEN"}
CANCELLED = {"PST", "CANC", "ABD", "AWD", "WO"}


class MatchSource(Protocol):
    """Fonte de exibições de jogos terminados (API-Football ou FotMob)."""

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Histórias das exibições de destaque desde a última execução."""

    def defer(self, stories: list[StoryFacts]) -> None:
        """Exibições que não couberam no limite de notificações desta execução."""


class ApiFootballError(RuntimeError):
    """A API respondeu com um erro (chave inválida, plano sem acesso, etc.)."""


class BudgetExhausted(RuntimeError):
    """O orçamento diário de pedidos acabou."""


class RateLimited(RuntimeError):
    """A API pediu para abrandar (429: o plano grátis também limita os pedidos por minuto)."""


class RequestBudget:
    """Contador diário de pedidos, guardado no estado entre execuções."""

    def __init__(self, meta: dict, daily_limit: int, today: date) -> None:
        """Cria o contador.

        Args:
            meta: Secção "meta" do estado (é alterada).
            daily_limit: Máximo de pedidos por dia (deixa margem em relação ao limite do plano).
            today: Dia atual (UTC); o contador recomeça quando o dia muda.
        """
        self.state = meta.setdefault("api_football_budget", {})
        if self.state.get("date") != today.isoformat():
            self.state.clear()
            self.state.update({"date": today.isoformat(), "used": 0, "server_remaining": None})
        self.daily_limit = daily_limit

    @property
    def used(self) -> int:
        """Pedidos feitos hoje."""
        return int(self.state["used"])

    def available(self) -> bool:
        """Indica se ainda se pode fazer um pedido hoje (pelo nosso limite e pelo que a API diz que resta)."""
        server = self.state.get("server_remaining")
        return self.used < self.daily_limit and (server is None or server > 0)

    def consume(self, server_remaining: int | None) -> None:
        """Regista um pedido feito.

        Args:
            server_remaining: Pedidos restantes segundo a API (cabeçalho), se vier.
        """
        self.state["used"] = self.used + 1
        if server_remaining is not None:
            self.state["server_remaining"] = server_remaining


class ApiFootballClient:
    """Cliente mínimo da API-Football v3 com controlo de orçamento."""

    def __init__(self, key: str, session: requests.Session, budget: RequestBudget, min_interval: float = 0.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o cliente.

        Args:
            key: Chave da API (dashboard.api-football.com).
            session: Sessão HTTP partilhada.
            budget: Contador diário de pedidos.
            min_interval: Segundos mínimos entre pedidos (o plano grátis aceita ~10 por minuto).
            clock: Relógio monotónico (substituível nos testes).
            sleep: Função de espera (substituível nos testes).
        """
        self.key = key
        self.session = session
        self.budget = budget
        self.throttle = Throttle(min_interval, clock, sleep)

    def get(self, path: str, params: dict) -> list[dict]:
        """Faz um pedido e devolve o campo "response".

        Raises:
            BudgetExhausted: se o orçamento do dia acabou (nenhum pedido é feito).
            RateLimited: se a API recusou por excesso de pedidos por minuto.
            ApiFootballError: se a API devolver erros.
            requests.RequestException: em falhas de rede.
        """
        if not self.budget.available():
            raise BudgetExhausted(f"Orçamento diário esgotado ({self.budget.used} pedidos)")
        self.throttle.wait()
        response = self.session.get(f"{BASE_URL}{path}", params=params, timeout=DEFAULT_TIMEOUT,
                                    headers={"x-apisports-key": self.key})
        remaining = response.headers.get("x-ratelimit-requests-remaining", "")
        self.budget.consume(int(remaining) if remaining.isdigit() else None)
        if response.status_code == 429:
            raise RateLimited("API-Football: demasiados pedidos por minuto")
        response.raise_for_status()
        data = response.json()
        if data.get("errors"):
            raise ApiFootballError(str(data["errors"]))
        return data.get("response") or []



@dataclass(frozen=True)
class TrackedCompetition:
    """Competição acompanhada, identificada pelo nome e país tal como a API os escreve."""

    name: str
    country: str | None = None

    def matches(self, league: dict) -> bool:
        """Indica se a liga de um jogo é esta competição."""
        same_name = str(league.get("name", "")).strip().lower() == self.name.strip().lower()
        same_country = self.country is None or str(league.get("country", "")).lower() == self.country.lower()
        return same_name and same_country


# (secção, campo, rótulo) dos indicadores em que se procura "o melhor do jogo".
LEAD_METRICS = (
    ("passes", "key", "CHANCES CREATED"),
    ("shots", "total", "SHOTS"),
    ("dribbles", "success", "SUCCESSFUL DRIBBLES"),
    ("tackles", "total", "TACKLES"),
    ("tackles", "interceptions", "INTERCEPTIONS"),
    ("duels", "won", "DUELS WON"),
    ("goals", "saves", "SAVES"),
)


def _int(value: object) -> int:
    """Converte valores da API (None, "3", 3) em inteiro."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


@dataclass
class PlayerLine:
    """Linha de estatísticas de um jogador num jogo."""

    player_id: int
    name: str
    team: str
    opponent: str
    minutes: int
    rating: float | None
    goals: int
    assists: int
    position: str | None
    raw: dict
    leads: list[tuple[str, int]] = field(default_factory=list)
    top_rated: bool = False

    def metric(self, section: str, key: str) -> int:
        """Valor de um indicador (0 se não existir)."""
        return _int((self.raw.get(section) or {}).get(key))


def player_lines(fixture: dict) -> list[PlayerLine]:
    """Extrai as linhas de todos os jogadores de um jogo (resposta de /fixtures?id=...)."""
    teams = [t.get("team", {}).get("name", "") for t in fixture.get("players", [])]
    lines = []
    for team_block in fixture.get("players", []):
        team = team_block.get("team", {}).get("name", "")
        opponent = next((t for t in teams if t != team), "")
        for entry in team_block.get("players", []):
            stats = (entry.get("statistics") or [{}])[0]
            games = stats.get("games") or {}
            try:
                rating = float(games.get("rating")) if games.get("rating") else None
            except ValueError:
                rating = None
            lines.append(PlayerLine(
                player_id=_int(entry.get("player", {}).get("id")),
                name=str(entry.get("player", {}).get("name", "")),
                team=team, opponent=opponent, minutes=_int(games.get("minutes")), rating=rating,
                goals=_int((stats.get("goals") or {}).get("total")),
                assists=_int((stats.get("goals") or {}).get("assists")),
                position="GK" if games.get("position") == "G" else None,
                raw=stats,
            ))
    return lines


def mark_leaders(lines: list[PlayerLine], minimum: int = 2) -> None:
    """Marca quem foi o único melhor do jogo em cada indicador (com pelo menos `minimum`)."""
    for section, key, label in LEAD_METRICS:
        values = sorted(((line.metric(section, key), line) for line in lines), key=lambda v: v[0], reverse=True)
        if not values or values[0][0] < minimum or (len(values) > 1 and values[1][0] == values[0][0]):
            continue
        values[0][1].leads.append((label, values[0][0]))


def mark_top_rated(lines: list[PlayerLine]) -> None:
    """Marca o jogador com a nota mais alta do jogo, se for o único com essa nota."""
    rated = sorted((line for line in lines if line.rating), key=lambda line: line.rating or 0, reverse=True)
    if rated and (len(rated) == 1 or rated[0].rating != rated[1].rating):
        rated[0].top_rated = True


@dataclass(frozen=True)
class PerformanceRules:
    """Critérios para uma exibição merecer notificação (ver match_stats em config.yaml)."""

    min_minutes: int = 30
    min_rating: float = 7.5
    min_leads: int = 2

    def is_standout(self, line: PlayerLine) -> bool:
        """Golo/assistência, nota alta ou ser o melhor do jogo em vários indicadores."""
        if line.minutes < self.min_minutes:
            return False
        return (line.goals + line.assists > 0 or (line.rating or 0) >= self.min_rating
                or len(line.leads) >= self.min_leads)

    def score(self, line: PlayerLine) -> int:
        """Relevância 1-10 a partir de critérios objetivos."""
        rating = line.rating or 0
        score = 5 + sum(rating >= t for t in (self.min_rating, self.min_rating + 0.5, self.min_rating + 1.0))
        score += min(3, line.goals + line.assists) + (len(line.leads) >= self.min_leads)
        return max(1, min(10, score))


class PerformanceStoryFactory:
    """Transforma uma linha de estatísticas numa StoryFacts pronta para o resto do pipeline."""

    def build(self, line: PlayerLine, fixture: dict, score: int, now: datetime) -> StoryFacts:
        """Cria a história de uma exibição.

        Args:
            line: Estatísticas do jogador.
            fixture: Jogo completo (para o resultado e a competição).
            score: Relevância já calculada.
            now: Momento atual.
        """
        league = fixture.get("league", {}).get("name")
        fixture_id = fixture.get("fixture", {}).get("id")
        home, away = fixture.get("teams", {}).get("home", {}), fixture.get("teams", {}).get("away", {})
        goals = fixture.get("goals", {})
        result = f"{home.get('name')} {goals.get('home')}-{goals.get('away')} {away.get('name')}"
        name = strip_initials(line.name)
        item = NewsItem(uid=f"fx{fixture_id}-p{line.player_id}", title=f"{line.name} vs {line.opponent} ({league})",
                        link="", summary="", source="API-Football", published=now)
        return StoryFacts(
            item=item, player_name=name, category="performance", facts=self._facts(line, result, fixture),
            stats=self._stats(line), score=score, club=line.team, position=line.position,
            competition=league, opponent=line.opponent, requires_verified_age=True, event_date=now.date(),
        )

    @staticmethod
    def _facts(line: PlayerLine, result: str, fixture: dict) -> list[str]:
        """Factos em texto, com os números do jogo (resultado, minutos, nota, baliza a zero, destaques)."""
        facts = [f"Final score: {result}", f"{line.minutes} minutes played"]
        if line.rating:
            facts.append(f"Match rating {line.rating:.1f}")
        if line.top_rated:
            facts.append(f"Highest rating in the match ({line.rating:.1f})")
        if PerformanceStoryFactory._clean_sheet(line, fixture):
            facts.append("Clean sheet for his team")
        facts += [f"MOST {label} in the match ({value})" for label, value in line.leads]
        return facts

    @staticmethod
    def _clean_sheet(line: PlayerLine, fixture: dict) -> bool:
        """Guarda-redes ou defesa com 60+ minutos numa equipa que não sofreu golos."""
        teams, goals = fixture.get("teams") or {}, fixture.get("goals") or {}
        side = next((s for s in ("home", "away") if (teams.get(s) or {}).get("name") == line.team), None)
        if side is None or line.minutes < 60 or (line.raw.get("games") or {}).get("position") not in ("G", "D"):
            return False
        conceded = goals.get("away" if side == "home" else "home")
        return conceded is not None and _int(conceded) == 0

    @staticmethod
    def _passes(line: PlayerLine) -> list[tuple[str, str | int]]:
        """Passes certos e precisão.

        No jogo, a API-Football dá em "accuracy" o número de passes certos (na época dá uma percentagem); um valor
        acima do total de passes só pode ser uma percentagem e é tratado como tal.
        """
        total, accurate = line.metric("passes", "total"), line.metric("passes", "accuracy")
        if not total or not accurate:
            return []
        if accurate > total:
            return [("Pass accuracy", f"{accurate}%")]
        return [("Accurate passes", f"{accurate}/{total}"), ("Pass accuracy", f"{round(100 * accurate / total)}%")]

    @classmethod
    def _stats(cls, line: PlayerLine) -> list[tuple[str, str]]:
        """Todas as estatísticas do jogo que não são zero, por ordem de importância."""
        def ratio(section: str, done: str, tried: str) -> str | int:
            value = line.metric(section, done)
            return f"{value}/{line.metric(section, tried)}" if value else 0

        pairs: list[tuple[str, str | int]] = [
            ("Goals", line.goals), ("Assists", line.assists), ("Penalties won", line.metric("penalty", "won")),
            ("Chances created", line.metric("passes", "key")),
            ("Shots (on target)", f"{line.metric('shots', 'total')} ({line.metric('shots', 'on')})"
             if line.metric("shots", "total") else 0),
            *cls._passes(line),
            ("Successful dribbles", ratio("dribbles", "success", "attempts")),
            ("Duels won", ratio("duels", "won", "total")),
            ("Tackles", line.metric("tackles", "total")), ("Interceptions", line.metric("tackles", "interceptions")),
            ("Blocks", line.metric("tackles", "blocks")),
            ("Saves", line.metric("goals", "saves")), ("Penalties saved", line.metric("penalty", "saved")),
            ("Fouls won", line.metric("fouls", "drawn")),
        ]
        result = [(label, str(value)) for label, value in pairs if value]
        if line.rating:
            result.append(("Rating", f"{line.rating:.1f}"))
        return result



class MatchStatsSource:
    """Descobre jogos terminados das competições acompanhadas e devolve as exibições de destaque."""

    def __init__(self, client: ApiFootballClient, meta: dict, competitions: list[TrackedCompetition],
                 rules: PerformanceRules, *, check_after_minutes: int = 115, max_attempts: int = 4,
                 factory: PerformanceStoryFactory | None = None) -> None:
        """Cria a fonte.

        Args:
            client: Cliente da API-Football.
            meta: Secção "meta" do estado (calendário e jogos tratados).
            competitions: Competições acompanhadas.
            rules: Critérios de destaque.
            check_after_minutes: Minutos depois do início em que se verifica se o jogo acabou.
            max_attempts: Verificações por jogo antes de desistir (prolongamentos, atrasos).
            factory: Construtor de histórias.
        """
        self.client = client
        self.fixtures: dict[str, dict] = meta.setdefault("fixtures", {})
        self.schedule_days: list[str] = meta.setdefault("schedule_days", [])
        self.competitions = competitions
        self.rules = rules
        self.check_after = timedelta(minutes=check_after_minutes)
        self.max_attempts = max_attempts
        self.factory = factory or PerformanceStoryFactory()

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Devolve as histórias dos jogos que terminaram desde a última execução. Nunca lança exceção."""
        stories: list[StoryFacts] = []
        try:
            self._ensure_schedule(now.date())
            for fixture_id in self._due(now):
                stories += self._process(fixture_id, now)
        except BudgetExhausted as exc:
            log.warning("%s: o resto fica para amanhã", exc)
        except RateLimited as exc:  # o jogo não perde uma tentativa: é retomado na execução seguinte
            log.warning("%s: os jogos que faltam ficam para a próxima execução", exc)
        self._prune(now)
        log.info("Estatísticas: %d exibições de destaque (%d pedidos hoje)", len(stories), self.client.budget.used)
        return stories

    def defer(self, stories: list[StoryFacts]) -> None:
        """Exibições que não couberam no limite da execução: com a API-Football perdem-se (voltar a pedir o jogo
        gasta o orçamento diário), por isso só ficam registadas no log."""
        if stories:
            log.warning("API-Football: %d exibições ficaram de fora pelo limite de notificações", len(stories))

    def _ensure_schedule(self, day: date) -> None:
        """Lê o calendário do dia uma única vez (1 pedido)."""
        if day.isoformat() in self.schedule_days:
            return
        try:
            response = self.client.get("/fixtures", {"date": day.isoformat(), "timezone": "UTC"})
        except ApiFootballError as exc:
            log.error("API-Football recusou o calendário de %s: %s", day, exc)
            self.schedule_days.append(day.isoformat())  # não gastar pedidos a repetir o mesmo erro hoje
            return
        except requests.RequestException as exc:
            log.warning("Calendário indisponível (%s); nova tentativa na próxima execução", exc)
            return
        tracked = [f for f in response if any(c.matches(f.get("league", {})) for c in self.competitions)]
        for fx in tracked:
            info = fx.get("fixture", {})
            self.fixtures.setdefault(str(info.get("id")), {
                "kickoff": info.get("date"), "league": fx.get("league", {}).get("name"),
                "match": f"{fx.get('teams', {}).get('home', {}).get('name')} v "
                         f"{fx.get('teams', {}).get('away', {}).get('name')}",
                "attempts": 0, "done": info.get("status", {}).get("short") in CANCELLED,
            })
        self.schedule_days.append(day.isoformat())
        log.info("Calendário de %s: %d jogos acompanhados", day, len(tracked))

    def _due(self, now: datetime) -> list[str]:
        """Jogos por tratar cuja hora provável de fim já passou, do mais antigo para o mais recente."""
        due = []
        for fixture_id, fx in self.fixtures.items():
            kickoff = datetime.fromisoformat(fx["kickoff"]) if fx.get("kickoff") else None
            if not fx["done"] and kickoff and now >= kickoff + self.check_after:
                due.append((kickoff, fixture_id))
        return [fixture_id for _, fixture_id in sorted(due)]

    def _process(self, fixture_id: str, now: datetime) -> list[StoryFacts]:
        """Verifica um jogo (1 pedido); se terminou, devolve as exibições de destaque."""
        fx = self.fixtures[fixture_id]
        try:
            response = self.client.get("/fixtures", {"id": fixture_id})
        except (ApiFootballError, requests.RequestException) as exc:
            log.warning("Jogo %s (%s) indisponível: %s", fixture_id, fx.get("match"), exc)
            return self._retry_later(fx)
        fixture = response[0] if response else {}
        status = fixture.get("fixture", {}).get("status", {}).get("short")
        if status in CANCELLED:
            fx["done"] = True
            return []
        if status not in FINISHED:
            return self._retry_later(fx)
        fx["done"] = True
        lines = player_lines(fixture)
        mark_leaders(lines)
        mark_top_rated(lines)
        stories = [self.factory.build(line, fixture, self.rules.score(line), now)
                   for line in lines if self.rules.is_standout(line)]
        log.info("%s terminado: %d destaques (antes do filtro de idade)", fx.get("match"), len(stories))
        return stories

    def _retry_later(self, fx: dict) -> list[StoryFacts]:
        """Conta mais uma tentativa e desiste ao fim de max_attempts."""
        fx["attempts"] = fx.get("attempts", 0) + 1
        fx["done"] = fx["attempts"] >= self.max_attempts
        return []

    def _prune(self, now: datetime) -> None:
        """Esquece jogos e dias com mais de 3 dias."""
        cutoff = now - timedelta(days=3)
        for fixture_id in [k for k, v in self.fixtures.items()
                           if v.get("kickoff") and datetime.fromisoformat(v["kickoff"]) < cutoff]:
            del self.fixtures[fixture_id]
        self.schedule_days[:] = [d for d in self.schedule_days if d >= cutoff.date().isoformat()]
