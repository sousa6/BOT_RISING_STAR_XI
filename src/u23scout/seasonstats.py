"""Números da época de jogadores sub-23 (FotMob): jogos, golos, assistências e minutos por golo/assistência.

O ranking completo de golos + assistências de cada liga traz os jogos e os minutos de cada jogador: um pedido por
liga chega para encontrar os candidatos. A idade, os golos e as assistências em separado vêm da página do jogador.

Regras (iguais para todas as ligas):

- pelo menos ``min_contributions`` golos + assistências, e um a cada ``max_minutes_per_contribution`` minutos ou menos;
- até ``max_age`` anos, pela data de nascimento;
- cada jogador sai uma vez por patamar de ``step`` golos + assistências a partir do mínimo
  (com 8 e 5: aos 8, 13, 18…) na mesma época;
- até ``posts_per_day`` por dia, um por execução, a partir de ``post_hour_utc``; primeiro quem precisa de menos
  minutos por golo/assistência.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .analyst import StoryFacts
from .backoff import CopyBackoff
from .countries import iso_code
from .fotmob import FotmobClient, FotmobError
from .players import age_on
from .sources import NewsItem

log = logging.getLogger(__name__)

RANKING = "_goals_and_goal_assist"


@dataclass(frozen=True)
class SeasonStatsSettings:
    """Configuração dos números da época (secção season_stats do config.yaml).

    Attributes:
        leagues: Ligas do FotMob a seguir.
        league_names: Nome de cada liga nos posts (id → nome); sem nome, fica o do FotMob.
        max_age: Idade máxima (inclusive).
        min_contributions: Golos + assistências mínimos na liga.
        max_minutes_per_contribution: Máximo de minutos por golo/assistência.
        step: Golos + assistências entre dois posts do mesmo jogador.
        posts_per_day: Posts por dia.
        post_hour_utc: Hora (UTC) a partir da qual saem.
        refresh_hours: Horas até voltar a ler o ranking de uma liga.
        leagues_per_run: Rankings lidos por execução.
        players_per_run: Páginas de jogadores lidas por execução para saber a idade.
    """

    leagues: tuple[int, ...] = ()
    league_names: tuple[tuple[int, str], ...] = ()
    max_age: int = 23
    min_contributions: int = 8
    max_minutes_per_contribution: int = 120
    step: int = 5
    posts_per_day: int = 3
    post_hour_utc: int = 9
    refresh_hours: int = 24
    leagues_per_run: int = 2
    players_per_run: int = 8


@dataclass(frozen=True)
class SeasonTotals:
    """Totais de um jogador numa liga, nesta época."""

    league_id: int
    season: str
    games: int
    goals: int
    assists: int
    minutes: int

    @property
    def contributions(self) -> int:
        """Golos + assistências."""
        return self.goals + self.assists

    def lines(self) -> list[tuple[str, str]]:
        """Linhas do post (rótulo, valor), sem os totais a zero."""
        pairs = [("GAME" if self.games == 1 else "GAMES", self.games),
                 ("GOAL" if self.goals == 1 else "GOALS", self.goals),
                 ("ASSIST" if self.assists == 1 else "ASSISTS", self.assists)]
        if self.contributions:
            pairs.append(("MINUTES PER G/A", round(self.minutes / self.contributions)))
        return [(label, str(value)) for label, value in pairs if value]


def parse_season_totals(props: dict) -> SeasonTotals | None:
    """Totais na liga principal do jogador (pageProps de /players/<id>), ou None se faltar algum número."""
    main = (props.get("data") or {}).get("mainLeague") or {}
    values = {s.get("localizedTitleId"): s.get("value") for s in main.get("stats") or []}
    found = [values.get(k) for k in ("matches_uppercase", "goals", "assists", "minutes_played")]
    if main.get("leagueId") is None or not all(isinstance(v, int | float) for v in found):
        return None
    return SeasonTotals(int(main["leagueId"]), str(main.get("season") or ""), *(int(v) for v in found))


def parse_birth_date(props: dict) -> date | None:
    """Data de nascimento (pageProps de /players/<id>), ou None."""
    value = str(((props.get("data") or {}).get("birthDate") or {}).get("utcTime") or "")
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def ranking_url(props: dict) -> str | None:
    """Endereço do ranking completo de golos + assistências (pageProps de /leagues/<id>/stats)."""
    for entry in (props.get("stats") or {}).get("players") or []:
        if entry.get("name") == RANKING:
            return entry.get("fetchAllUrl")
    return None


class SeasonStatsSource:
    """Descobre jovens com muitos golos e assistências e devolve os números da época, no máximo um por execução."""

    def __init__(self, client: FotmobClient, meta: dict, settings: SeasonStatsSettings) -> None:
        """Cria a fonte.

        Args:
            client: Cliente do FotMob.
            meta: Secção "meta" do estado (tudo fica em meta["season_stats"]).
            settings: Configuração.
        """
        self.client = client
        self.settings = settings
        self.backoff = CopyBackoff(meta)
        state = meta.setdefault("season_stats", {})
        self.checked: dict[str, str] = state.setdefault("checked", {})        # liga → última leitura (ISO)
        self.candidates: dict[str, dict] = state.setdefault("candidates", {})  # "liga|jogador" → totais do ranking
        self.births: dict[str, str] = state.setdefault("births", {})          # jogador → nascimento ("" = sem data)
        self.posted: dict[str, int] = state.setdefault("posted", {})          # "liga|época|jogador" → patamar
        self.skipped: dict[str, str] = state.setdefault("skipped", {})        # "liga|jogador" → dia (dados em falta)
        self.days: dict[str, int] = state.setdefault("days", {})              # dia → posts enviados
        self._keys: dict[str, tuple[str, int]] = {}                           # história → patamar que publica

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Atualiza alguns rankings e idades e devolve o próximo post do dia, se houver. Nunca lança."""
        self._refresh_leagues(now)
        self._refresh_births()
        today = now.date().isoformat()
        if now.hour < self.settings.post_hour_utc or self.days.get(today, 0) >= self.settings.posts_per_day:
            return []
        # Só sai uma história por execução: a que espera depois de um copy falhado não pode travar as outras.
        due = [key for key in self._due(now.date()) if not self.backoff.waiting(self._uid(key, now.date()), now)]
        for key in due[: self.settings.players_per_run]:
            story = self._story(key, now)
            if story:
                return [story]
            self.skipped[key] = today
        return []

    def mark_posted(self, story: StoryFacts, now: datetime) -> None:
        """Regista o patamar publicado e conta o post do dia."""
        entry = self._keys.get(story.item.uid)
        if not entry:
            return
        self.posted[entry[0]] = entry[1]
        today = now.date().isoformat()
        count = self.days.get(today, 0) + 1
        self.days.clear()
        self.days[today] = count

    def _refresh_leagues(self, now: datetime) -> None:
        """Relê os rankings mais antigos (até leagues_per_run) e guarda os jogadores que cumprem os mínimos."""
        stale = (now - timedelta(hours=self.settings.refresh_hours)).isoformat()
        due = sorted((self.checked.get(str(lg), ""), lg) for lg in self.settings.leagues
                     if self.checked.get(str(lg), "") <= stale)
        for _, league in due[: self.settings.leagues_per_run]:
            try:
                url = ranking_url(self.client.props(f"/leagues/{league}/stats/x"))
                rows = self.client.ranking(url) if url else []
            except FotmobError as exc:
                log.warning("Ranking de golos e assistências da liga %s indisponível: %s", league, exc)
                continue
            self.checked[str(league)] = now.isoformat()
            for key in [k for k in self.candidates if k.startswith(f"{league}|")]:
                del self.candidates[key]
            for row in rows:
                total = row.value
                if total >= self.settings.min_contributions \
                        and 0 < row.minutes <= total * self.settings.max_minutes_per_contribution:
                    self.candidates[f"{league}|{row.player_id}"] = {
                        "name": row.name, "team": row.team, "cc": row.country_code, "ga": int(total),
                        "min": row.minutes}

    def _refresh_births(self) -> None:
        """Lê a data de nascimento dos candidatos ainda sem ela (até players_per_run páginas)."""
        unknown = list(dict.fromkeys(k.split("|")[1] for k in self._ranked() if k.split("|")[1] not in self.births))
        for pid in unknown[: self.settings.players_per_run]:
            try:
                birth = parse_birth_date(self.client.props(f"/players/{pid}/x"))
            except FotmobError as exc:
                log.warning("Página do jogador %s indisponível: %s", pid, exc)
                continue
            self.births[pid] = birth.isoformat() if birth else ""

    def _ranked(self) -> list[str]:
        """Candidatos, de quem precisa de menos minutos por golo/assistência para quem precisa de mais."""
        return sorted(self.candidates, key=lambda k: self.candidates[k]["min"] / self.candidates[k]["ga"])

    def _age(self, player_id: str, today: date) -> int | None:
        """Idade do jogador, se a data de nascimento é conhecida."""
        birth = self.births.get(player_id)
        return age_on(date.fromisoformat(birth), today) if birth else None

    def _due(self, today: date) -> list[str]:
        """Candidatos jovens com um patamar por publicar."""
        due = []
        for key in self._ranked():
            league, pid = key.split("|")
            age = self._age(pid, today)
            if age is None or age > self.settings.max_age or self.skipped.get(key) == today.isoformat():
                continue
            # A época só se confirma na página do jogador: aqui basta o patamar mais recente conhecido na liga.
            last = self.candidates[key].get("posted")
            if last is None or self._level(self.candidates[key]["ga"]) > last:
                due.append(key)
        return due

    def _level(self, contributions: int) -> int:
        """Patamar de golos + assistências, a contar do mínimo (com mínimo 8 e step 5: 8-12 → 0, 13-17 → 1)."""
        return (contributions - self.settings.min_contributions) // self.settings.step

    @staticmethod
    def _uid(key: str, today: date) -> str:
        """Identificador da história de um candidato ("liga|jogador") num dia."""
        return f"season-{key.replace('|', '-')}-{today.isoformat()}"

    def _story(self, key: str, now: datetime) -> StoryFacts | None:
        """História com os totais atuais da página do jogador, ou None se não servir ou já tiver saído."""
        league, pid = key.split("|")
        known = self.candidates[key]
        try:
            props = self.client.props(f"/players/{pid}/x")
        except FotmobError as exc:
            log.warning("Página do jogador %s indisponível: %s", pid, exc)
            return None
        totals = parse_season_totals(props)
        if totals is None or str(totals.league_id) != league or totals.contributions < self.settings.min_contributions:
            log.info("Números da época de %s não confirmados na página do jogador", known["name"])
            return None
        posted_key, level = f"{league}|{totals.season}|{pid}", self._level(totals.contributions)
        if self.posted.get(posted_key, -1) >= level:
            known["posted"] = level  # evita reler a página enquanto não houver um patamar novo
            return None
        competition = dict(self.settings.league_names).get(int(league)) or str(
            ((props.get("data") or {}).get("mainLeague") or {}).get("leagueName") or "")
        lines = totals.lines()
        uid = self._uid(key, now.date())
        self._keys[uid] = (posted_key, level)
        item = NewsItem(uid=uid, title=f"{known['name']}: {totals.season} {competition} totals",
                        link=f"https://www.fotmob.com/players/{pid}", summary="", source="FotMob", published=now)
        facts = [f"{competition} {totals.season}, league matches only", f"{totals.minutes} minutes played"]
        return StoryFacts(
            item=item, player_name=known["name"], category="stats", facts=facts, stats=lines, score=8,
            club=known.get("team"), nationality_code=iso_code(known.get("cc")), competition=competition,
            event_date=now.date(), verified_age=self._age(pid, now.date()), age_source="FotMob",
            age_limit=self.settings.max_age, season_totals=lines,
        )
