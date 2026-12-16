"""Números da época de um jogador (FotMob): jogos, golos, assistências e minutos por golo/assistência.

Os totais e a história (season_story) servem os posts automáticos dos sub-23 (SeasonStatsSource) e o comando /season.

O ranking completo de golos + assistências de cada liga traz os jogos e os minutos de cada jogador: um pedido por
liga chega para encontrar os candidatos. A idade, os golos e as assistências em separado vêm da página do jogador.

Regras dos posts automáticos (iguais para todas as ligas):

- pelo menos ``min_contributions`` golos + assistências, e um a cada ``max_minutes_per_contribution`` minutos ou menos;
- até ``max_age`` anos, pela data de nascimento;
- cada jogador sai uma vez por patamar de ``step`` golos + assistências a partir do mínimo
  (com 8 e 5: aos 8, 13, 18…) na mesma época;
- até ``posts_per_day`` por dia, um por execução, a partir de ``post_hour_utc``; primeiro quem precisa de menos
  minutos por golo/assistência.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .analyst import StoryFacts
from .backoff import CopyBackoff
from .countries import iso_code
from .fotmob import FotmobClient, FotmobError
from .players import age_on
from .sources import NewsItem

log = logging.getLogger(__name__)

RANKING = "_goals_and_goal_assist"
DEFENDERS = {"RB", "CB", "LB", "RWB", "LWB"}  # posições curtas do FotMob com jogos sem sofrer golos no post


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
    """Totais de um jogador numa liga, numa época.

    Attributes:
        league_id: Liga do FotMob.
        season: Época como o FotMob a escreve ("2026/2027"; "2026" nas ligas de ano civil).
        games: Jogos.
        goals: Golos.
        assists: Assistências.
        minutes: Minutos jogados (0 = desconhecidos).
        saves: Defesas (só guarda-redes).
        clean_sheets: Jogos sem sofrer golos (só guarda-redes e defesas; nos defesas, só jogos completos).
        keeper: Se é guarda-redes.
        league: Nome da liga no FotMob.
    """

    league_id: int
    season: str
    games: int
    goals: int
    assists: int
    minutes: int
    saves: int = 0
    clean_sheets: int = 0
    keeper: bool = False
    league: str = ""

    @property
    def contributions(self) -> int:
        """Golos + assistências."""
        return self.goals + self.assists

    def lines(self) -> list[tuple[str, str]]:
        """Linhas do post (rótulo, valor), sem os totais a zero; só com os jogos, juntam-se os minutos."""
        pairs = [("GAME" if self.games == 1 else "GAMES", self.games),
                 ("GOAL" if self.goals == 1 else "GOALS", self.goals),
                 ("ASSIST" if self.assists == 1 else "ASSISTS", self.assists)]
        if self.contributions and not self.keeper:
            pairs.append(("MINUTES PER G/A", round(self.minutes / self.contributions)))
        pairs += [("SAVE" if self.saves == 1 else "SAVES", self.saves),
                  ("CLEAN SHEET" if self.clean_sheets == 1 else "CLEAN SHEETS", self.clean_sheets)]
        shown = [(label, str(value)) for label, value in pairs if value]
        if len(shown) == 1 and self.minutes:
            shown.append(("MINUTE" if self.minutes == 1 else "MINUTES", str(self.minutes)))
        return shown


@dataclass(frozen=True)
class SeasonPlayer:
    """De quem são os totais.

    Attributes:
        player_id: Identificador do jogador no FotMob.
        name: Nome.
        team: Clube atual, se tiver.
        country_code: Trigrama da seleção ("GER").
        birth: Data de nascimento, se conhecida.
        position: Posição curta principal ("CB"), se conhecida.
    """

    player_id: int
    name: str
    team: str | None = None
    country_code: str | None = None
    birth: date | None = None
    position: str | None = None


def parse_season_totals(props: dict) -> SeasonTotals | None:
    """Totais na liga principal do jogador (pageProps de /players/<id>), ou None se faltar algum número.

    "mainLeague" não chega sempre: nos guarda-redes não traz golos nem assistências e, nas ligas com duas fases no
    mesmo ano (Argentina, México), só traz uma delas, que pode ter acabado há meses. O histórico da carreira tem a
    época toda: completa os guarda-redes e, quando tem mais jogos, é ele que conta.
    """
    data = props.get("data") or {}
    main = data.get("mainLeague") or {}
    league, season = main.get("leagueId"), str(main.get("season") or "")
    values = {s.get("localizedTitleId"): s.get("value") for s in main.get("stats") or []}
    if league is None or not season:
        return None
    career = _career_totals(data, league, season)
    keeper = "clean_sheet_title" in values
    if keeper:
        values = {"goals": career.goals, "assists": career.assists, **values}
    found = [values.get(k) for k in ("matches_uppercase", "goals", "assists", "minutes_played")]
    if not all(isinstance(v, int | float) for v in found):
        return None
    name = str(main.get("leagueName") or "")
    if career.games > found[0]:
        return replace(career, minutes=_recent_minutes(data, career), keeper=keeper, league=name)
    details = _league_details(data, league, season, int(found[0]))
    saves = clean_sheets = 0
    if keeper:
        saves, clean_sheets = details.get("saves", 0), _count(values["clean_sheet_title"])
    elif _main_position(data) in DEFENDERS:
        clean_sheets = details.get("clean_sheet_team_title", 0)
    return SeasonTotals(int(league), season, *(int(v) for v in found), saves=saves, clean_sheets=clean_sheets,
                        keeper=keeper, league=name)


def _count(value: object) -> int:
    """Contagem do JSON, que pode vir como texto ("15"); 0 se faltar ou não for um número."""
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _career_totals(data: dict, league: int, season: str) -> SeasonTotals:
    """Totais da época na liga segundo o histórico da carreira, somando os clubes; sem minutos, que não os tem."""
    senior = ((data.get("careerHistory") or {}).get("careerItems") or {}).get("senior") or {}
    rows = [row for entry in senior.get("seasonEntries") or [] for row in entry.get("tournamentStats") or []
            if row.get("leagueId") == league and row.get("seasonName") == season]
    games, goals, assists, clean_sheets = (sum(_count(row.get(key)) for row in rows)
                                           for key in ("appearances", "goals", "assists", "cleanSheets"))
    return SeasonTotals(int(league), season, games, goals, assists, 0, clean_sheets=clean_sheets)


def _recent_minutes(data: dict, totals: SeasonTotals) -> int:
    """Minutos somados jogo a jogo nos últimos jogos na liga; 0 se não baterem certo com os totais da época."""
    played = [m for m in data.get("recentMatches") or []
              if m.get("leagueId") == totals.league_id and _count(m.get("minutesPlayed"))]
    played.sort(key=lambda m: str((m.get("matchDate") or {}).get("utcTime")), reverse=True)
    games = played[: totals.games]
    minutes, goals, assists = (sum(_count(m.get(key)) for m in games) for key in ("minutesPlayed", "goals", "assists"))
    return minutes if (len(games), goals, assists) == (totals.games, totals.goals, totals.assists) else 0


def _league_details(data: dict, league: int, season: str, games: int) -> dict[str, int]:
    """Estatísticas detalhadas da página (defesas, jogos sem sofrer golos…), só se forem desta liga e época.

    A página traz as da primeira competição da lista: confirma-se a liga, a época e o número de jogos.
    """
    latest = next(iter(data.get("statSeasons") or []), {})
    tournament = next(iter(latest.get("tournaments") or []), {})
    if (tournament.get("tournamentId"), latest.get("seasonName")) != (league, season):
        return {}
    stats = data.get("firstSeasonStats") or {}
    sections = [stats.get("topStatCard") or {}, *((stats.get("statsSection") or {}).get("items") or [])]
    details = {i.get("localizedTitleId"): _count(i.get("statValue")) for s in sections for i in s.get("items") or []}
    return details if details.get("matches_uppercase") == games else {}


def _main_position(data: dict) -> str | None:
    """Posição curta principal do jogador ("CB"), ou None."""
    for position in (data.get("positionDescription") or {}).get("positions") or []:
        if position.get("isMainPosition"):
            return (position.get("strPosShort") or {}).get("label")
    return None


def parse_season_player(props: dict, player_id: int) -> SeasonPlayer | None:
    """Nome, clube, seleção, nascimento e posição (pageProps de /players/<id>), ou None se a página não os tiver."""
    data = props.get("data") or {}
    if not data.get("name"):
        return None
    country = next((i["countryCode"] for i in data.get("playerInformation") or [] if i.get("countryCode")), None)
    return SeasonPlayer(player_id, str(data["name"]), (data.get("primaryTeam") or {}).get("teamName") or None, country,
                        parse_birth_date(props), _main_position(data))


def is_current_season(season: str, today: date) -> bool:
    """Se «this season» é verdade para a época: o próprio ano ("2026") ou, em "2026/2027", de julho a junho."""
    years = re.findall(r"\d{4}", season)
    start = today.year if len(years) == 1 or today.month >= 7 else today.year - 1
    return bool(years) and int(years[0]) == start


def season_uid(league: int | str, player_id: int | str, today: date) -> str:
    """Identificador da história dos números da época de um jogador num dia."""
    return f"season-{league}-{player_id}-{today.isoformat()}"


def season_story(player: SeasonPlayer, totals: SeasonTotals, competition: str, now: datetime,
                 age_limit: int | None = None) -> StoryFacts:
    """História com os números da época de um jogador.

    Args:
        player: De quem são os totais.
        totals: Totais na liga.
        competition: Nome da liga no post.
        now: Momento de referência (idade e época atual).
        age_limit: Idade máxima da história (None = a de quem a verifica).
    """
    today, lines = now.date(), totals.lines()
    facts = [f"{competition} {totals.season}, league matches only"]
    if totals.minutes:
        facts.append(f"{totals.minutes} minutes played")
    item = NewsItem(uid=season_uid(totals.league_id, player.player_id, today),
                    title=f"{player.name}: {totals.season} {competition} totals",
                    link=f"https://www.fotmob.com/players/{player.player_id}", summary="", source="FotMob",
                    published=now)
    return StoryFacts(
        item=item, player_name=player.name, category="stats", facts=facts, stats=lines, score=8, club=player.team,
        nationality_code=iso_code(player.country_code), position=player.position, competition=competition,
        event_date=today, verified_age=age_on(player.birth, today) if player.birth else None, age_source="FotMob",
        age_limit=age_limit, season_totals=lines,
        past_season=None if is_current_season(totals.season, today) else totals.season,
    )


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
        due = [key for key in self._due(now.date())
               if not self.backoff.waiting(season_uid(*key.split("|"), now.date()), now)]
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
        birth = self.births.get(pid)
        player = SeasonPlayer(int(pid), known["name"], known.get("team"), known.get("cc"),
                              date.fromisoformat(birth) if birth else None)
        competition = dict(self.settings.league_names).get(totals.league_id) or totals.league
        story = season_story(player, totals, competition, now, self.settings.max_age)
        self._keys[story.item.uid] = (posted_key, level)
        return story
