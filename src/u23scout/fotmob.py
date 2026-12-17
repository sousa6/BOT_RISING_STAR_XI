"""Dados do FotMob lidos das páginas públicas (o JSON que a própria página traz em __NEXT_DATA__).

Páginas usadas:
- calendário de uma liga (/leagues/<id>/fixtures/x): jogos, hora, estado e endereço de cada jogo;
- jogo (/matches/...): nota FotMob, estatísticas de todos os jogadores, idade, seleção, posição, eventos e o
  melhor em campo;
- plantel de uma equipa (/teams/<id>/squad/x): idade, posição, seleção e valor de mercado de cada jogador;
- jogador (/players/<id>/x): os jogos recentes, do mais novo para o mais antigo.

A pesquisa de jogadores pelo nome usa o serviço de sugestões do FotMob (SEARCH_URL), que devolve JSON simples.

As estatísticas são as mesmas que a conta usa nos posts ("Touches in opposition box", "Ground duels won"…) e a
nota é a que aparece no print do FotMob.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

import requests

from .http import DEFAULT_TIMEOUT, Throttle

log = logging.getLogger(__name__)

BASE_URL = "https://www.fotmob.com"
SEARCH_URL = "https://apigw.fotmob.com/searchapi/suggest"
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

GOALKEEPER, DEFENDER, MIDFIELDER, FORWARD = "GK", "DEF", "MID", "FWD"
_GROUP_BY_USUAL = {0: GOALKEEPER, 1: DEFENDER, 2: MIDFIELDER, 3: FORWARD}
_SQUAD_POSITION_ALIASES = {"CDM": "DM", "CAM": "AM", "LWB": "LB", "RWB": "RB", "CF": "ST", "LM": "LW", "RM": "RW"}


class FotmobError(RuntimeError):
    """A página não respondeu ou não trouxe os dados esperados."""


def position_code(position_id: int | None) -> str | None:
    """Posição curta (GK, RB, CB, LB, DM, CM, AM, RW, LW, ST) a partir do código de posição do FotMob.

    O código do FotMob indica a linha do campo nas dezenas (3x defesas, 6x médios defensivos, 7x médios, 8x
    médios ofensivos e extremos, 10x/11x avançados) e o corredor nas unidades (1-2 direita, 8-9 esquerda).

    Args:
        position_id: Código de posição do onze ("positionId").
    """
    if not position_id:
        return None
    if position_id == 11:
        return "GK"
    if position_id >= 100:
        return "ST"
    row, lane = divmod(position_id, 10)
    right, left = lane <= 2, lane >= 8
    if row in (2, 3, 4, 5):
        return "RB" if right else "LB" if left else "CB"
    if row == 6:
        return "DM"
    if row == 7:
        return "RW" if right else "LW" if left else "CM"
    if row in (8, 9):
        return "RW" if lane <= 3 else "LW" if lane >= 7 else "AM"
    return None


def group_of(position: str | None, usual: int | None = None) -> str:
    """Grupo de posição (GK, DEF, MID, FWD) para comparar as estatísticas com as de jogadores da mesma função."""
    if usual in _GROUP_BY_USUAL:
        return _GROUP_BY_USUAL[usual]
    if position == "GK":
        return GOALKEEPER
    if position in ("RB", "CB", "LB"):
        return DEFENDER
    if position in ("DM", "CM", "AM"):
        return MIDFIELDER
    return FORWARD


@dataclass(frozen=True)
class StatValue:
    """Um indicador do jogo: valor e, nas frações ("7/9"), o total de tentativas."""

    value: float
    total: float | None = None

    @property
    def rate(self) -> float | None:
        """Percentagem de sucesso (0-1) nas frações; None nos restantes."""
        return self.value / self.total if self.total else None


@dataclass(frozen=True)
class FixtureRef:
    """Um jogo do calendário de uma liga."""

    match_id: str
    page_url: str
    kickoff: datetime
    home: str
    away: str
    league: str
    finished: bool = False
    cancelled: bool = False


@dataclass
class PlayerPerformance:
    """Exibição de um jogador num jogo, com os dados que o FotMob dá.

    Attributes:
        player_id: Identificador do jogador no FotMob.
        name: Nome completo.
        team: Equipa do jogador.
        opponent: Adversário.
        minutes: Minutos jogados.
        rating: Nota FotMob (None se não jogou o suficiente para ter nota).
        age: Idade (calculada pelo FotMob).
        country_code: Trigrama da seleção ("GER").
        country: Nome do país.
        position: Posição curta neste jogo (CB, RW…).
        group: Grupo de posição (GK, DEF, MID, FWD).
        shirt: Número da camisola.
        goals: Golos.
        assists: Assistências.
        stats: Indicadores do jogo, pela chave do FotMob.
        potm: Se foi o melhor em campo do FotMob.
        leads: Indicadores em que foi o melhor (ou o melhor ex aequo) do jogo, preenchidos depois.
    """

    player_id: int
    name: str
    team: str
    opponent: str
    minutes: int
    rating: float | None
    age: int | None
    country_code: str | None
    country: str | None
    position: str | None
    group: str
    shirt: str | None
    goals: int
    assists: int
    stats: dict[str, StatValue] = field(default_factory=dict)
    potm: bool = False
    leads: list[Lead] = field(default_factory=list)

    def stat(self, key: str) -> StatValue | None:
        """Indicador do jogo, ou None se não existir."""
        return self.stats.get(key)

    def value(self, key: str) -> float:
        """Valor de um indicador (0 se não existir)."""
        stat = self.stats.get(key)
        return stat.value if stat else 0.0


@dataclass(frozen=True)
class Lead:
    """O jogador foi o melhor do jogo num indicador (sozinho ou empatado com outro)."""

    key: str
    value: float
    joint: bool = False


@dataclass
class MatchData:
    """Um jogo lido do FotMob."""

    match_id: str
    page_url: str
    league: str
    home: str
    away: str
    home_score: int | None
    away_score: int | None
    kickoff: datetime | None
    finished: bool
    cancelled: bool
    players: list[PlayerPerformance] = field(default_factory=list)

    @property
    def result(self) -> str:
        """Resultado final ("Real Madrid 5-0 Osasuna")."""
        return f"{self.home} {self.home_score}-{self.away_score} {self.away}"

    def conceded(self, team: str) -> int | None:
        """Golos sofridos por uma equipa neste jogo."""
        if team == self.home:
            return self.away_score
        if team == self.away:
            return self.home_score
        return None

    @property
    def url(self) -> str:
        """Endereço completo do jogo."""
        return absolute(self.page_url)


@dataclass(frozen=True)
class SquadPlayer:
    """Um jogador do plantel de uma equipa."""

    player_id: int
    name: str
    age: int | None
    country_code: str | None
    country: str | None
    position: str | None
    team: str
    team_id: int
    market_value: int | None = None


@dataclass(frozen=True)
class PlayerRef:
    """Um jogador encontrado na pesquisa do FotMob."""

    player_id: int
    name: str
    team: str


@dataclass(frozen=True)
class RecentMatch:
    """Um jogo recente em que o jogador entrou em campo."""

    page_url: str
    kickoff: datetime
    home: str
    away: str


@dataclass(frozen=True)
class RankingRow:
    """Um jogador no ranking completo de uma estatística de uma liga."""

    player_id: int
    name: str
    team: str
    country_code: str | None
    value: float
    minutes: int


def absolute(page_url: str) -> str:
    """Endereço completo de uma página do FotMob, sem o fragmento (#id)."""
    path = page_url.split("#", 1)[0]
    return path if path.startswith("http") else f"{BASE_URL}{path}"


def parse_time(value: str | None) -> datetime | None:
    """Data/hora ISO do FotMob ("2026-12-13T20:00:00.000Z")."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def number_or_none(value: object) -> float | None:
    """Converte um valor numérico do JSON (None para ausente ou inválido)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def page_props(html: str) -> dict:
    """Extrai o pageProps do JSON __NEXT_DATA__ de uma página do FotMob.

    Raises:
        FotmobError: se a página não trouxer os dados.
    """
    match = _NEXT_DATA.search(html)
    if not match:
        raise FotmobError("página sem __NEXT_DATA__")
    try:
        return json.loads(match.group(1))["props"]["pageProps"]
    except (ValueError, KeyError, TypeError) as exc:
        raise FotmobError(f"__NEXT_DATA__ inválido: {exc}") from exc


def parse_fixtures(props: dict) -> list[FixtureRef]:
    """Jogos do calendário de uma liga (pageProps da página /leagues/<id>/fixtures)."""
    league = str((props.get("details") or {}).get("name") or "")
    fixtures = []
    for entry in ((props.get("fixtures") or {}).get("allMatches") or []):
        status = entry.get("status") or {}
        kickoff = parse_time(status.get("utcTime"))
        if not kickoff or not entry.get("pageUrl"):
            continue
        fixtures.append(FixtureRef(
            match_id=str(entry.get("id")), page_url=str(entry["pageUrl"]), kickoff=kickoff,
            home=str((entry.get("home") or {}).get("name") or ""),
            away=str((entry.get("away") or {}).get("name") or ""),
            league=league, finished=bool(status.get("finished")),
            cancelled=bool(status.get("cancelled") or status.get("awarded")),
        ))
    return fixtures


def _stats_of(entry: dict) -> dict[str, StatValue]:
    """Indicadores de um jogador (secção playerStats), pela chave do FotMob; ignora os vazios."""
    stats: dict[str, StatValue] = {}
    for section in entry.get("stats") or []:
        for item in (section.get("stats") or {}).values():
            key, stat = item.get("key"), item.get("stat") or {}
            value = number_or_none(stat.get("value"))
            if not key or value is None or stat.get("type") == "boolean":
                continue
            stats.setdefault(str(key), StatValue(value, number_or_none(stat.get("total"))))
    return stats


def _lineup_players(lineup: dict) -> dict[int, tuple[dict, str]]:
    """Jogadores dos onzes e suplentes, por id, com a equipa de cada um."""
    found: dict[int, tuple[dict, str]] = {}
    for side in ("homeTeam", "awayTeam"):
        team = lineup.get(side) or {}
        for entry in (team.get("starters") or []) + (team.get("subs") or []):
            if entry.get("id") is not None:
                found[int(entry["id"])] = (entry, str(team.get("name") or ""))
    return found


def parse_match(props: dict) -> MatchData:
    """Jogo completo (pageProps da página /matches/...): resultado, estado e exibições de quem jogou.

    Raises:
        FotmobError: se a página não for de um jogo.
    """
    general, header, content = props.get("general") or {}, props.get("header") or {}, props.get("content") or {}
    if not general.get("matchId"):
        raise FotmobError("página sem dados do jogo")
    status = header.get("status") or {}
    teams = header.get("teams") or [{}, {}]
    home = str((general.get("homeTeam") or {}).get("name") or teams[0].get("name") or "")
    away = str((general.get("awayTeam") or {}).get("name") or teams[-1].get("name") or "")
    home_id = (general.get("homeTeam") or {}).get("id") or teams[0].get("id")
    potm = (content.get("matchFacts") or {}).get("playerOfTheMatch") or {}
    potm_id = potm.get("id") if ((potm.get("rating") or {}).get("isTop") or {}).get("isMatchFinished") else None
    lineup = _lineup_players(content.get("lineup") or {})
    match = MatchData(
        match_id=str(general["matchId"]), page_url="",
        league=str(general.get("leagueName") or ""), home=home, away=away,
        home_score=_int_or_none(teams[0].get("score")), away_score=_int_or_none(teams[-1].get("score")),
        kickoff=parse_time(general.get("matchTimeUTCDate")), finished=bool(general.get("finished")),
        cancelled=bool(status.get("cancelled")),
    )
    for raw_id, entry in (content.get("playerStats") or {}).items():
        match.players.append(_performance(int(raw_id), entry, lineup, match, potm_id, home_id))
    return match


def _int_or_none(value: object) -> int | None:
    """Inteiro ou None."""
    number = number_or_none(value)
    return int(number) if number is not None else None


def _performance(player_id: int, entry: dict, lineup: dict[int, tuple[dict, str]], match: MatchData,
                 potm_id: object, home_id: object) -> PlayerPerformance:
    """Junta as estatísticas de um jogador com os dados do onze (idade, seleção, posição, nota).

    A equipa é decidida pelo id (o nome nas estatísticas pode ser curto: "Brighton" no lugar de
    "Brighton & Hove Albion"); o nome usado é o do cabeçalho do jogo.
    """
    stats = _stats_of(entry)
    info, _ = lineup.get(player_id, ({}, ""))
    is_home = str(entry.get("teamId")) == str(home_id) if home_id is not None else entry.get("teamName") == match.home
    team = match.home if is_home else match.away
    position = position_code(_int_or_none(info.get("positionId") or entry.get("positionId")))
    usual = _int_or_none(info.get("usualPlayingPositionId"))
    if usual is None and entry.get("isGoalkeeper"):
        usual = 0
    rating = stats.get("rating_title")
    performance = info.get("performance") or {}
    events = [e.get("type") for e in performance.get("events") or []]
    return PlayerPerformance(
        player_id=player_id, name=str(entry.get("name") or info.get("name") or ""), team=team,
        opponent=match.away if is_home else match.home,
        minutes=int(stats["minutes_played"].value) if "minutes_played" in stats else 0,
        rating=round(rating.value, 2) if rating else number_or_none(performance.get("rating")),
        age=_int_or_none(info.get("age")), country_code=info.get("countryCode"), country=info.get("countryName"),
        position=position, group=group_of(position, usual), shirt=str(info.get("shirtNumber") or "") or None,
        goals=int(stats["goals"].value) if "goals" in stats else events.count("goal"),
        assists=int(stats["assists"].value) if "assists" in stats else events.count("assist"),
        stats=stats, potm=potm_id is not None and str(potm_id) == str(player_id),
    )


def parse_squad(props: dict, team_id: int) -> list[SquadPlayer]:
    """Jogadores do plantel (pageProps da página /teams/<id>/squad), sem treinadores."""
    team = (props.get("fallback") or {}).get(f"team-{team_id}") or props
    name = str((team.get("details") or {}).get("name") or "")
    players = []
    for group in ((team.get("squad") or {}).get("squad") or []):
        if group.get("title") == "coach":
            continue
        for member in group.get("members") or []:
            if member.get("id") is None:
                continue
            positions = str(member.get("positionIdsDesc") or "").split(",")
            first = positions[0].strip().upper() if positions and positions[0].strip() else None
            players.append(SquadPlayer(
                player_id=int(member["id"]), name=str(member.get("name") or ""), age=_int_or_none(member.get("age")),
                country_code=member.get("ccode"), country=member.get("cname"),
                position=_SQUAD_POSITION_ALIASES.get(first, first) if first else None, team=name, team_id=team_id,
                market_value=_int_or_none(member.get("transferValue")),
            ))
    return players


def parse_league_teams(props: dict, name_key: str = "name") -> list[tuple[int, str]]:
    """Equipas de uma liga (id, nome), a partir da classificação da página da liga.

    Args:
        props: pageProps da página /leagues/<id>/table.
        name_key: Nome a ler: "name" ("1. FC Köln") ou "shortName" ("Köln").
    """
    teams: dict[int, str] = {}
    for block in props.get("table") or []:
        data = block.get("data") or {}
        tables = [data.get("table") or {}] + [t.get("table") or {} for t in data.get("tables") or []]
        for table in tables:
            for row in table.get("all") or []:
                if row.get("id") is not None:
                    teams[int(row["id"])] = str(row.get(name_key) or "")
    return list(teams.items())


def parse_player_search(data: dict) -> list[PlayerRef]:
    """Jogadores das sugestões da pesquisa, pela ordem do FotMob (sem treinadores nem repetições)."""
    found: dict[int, PlayerRef] = {}
    for block in data.get("squadMemberSuggest") or []:
        for option in block.get("options") or []:
            payload = option.get("payload") or {}
            player_id = _int_or_none(payload.get("id"))
            if player_id is None or payload.get("isCoach"):
                continue
            name = str(option.get("text") or "").rsplit("|", 1)[0]
            found.setdefault(player_id, PlayerRef(player_id, name, str(payload.get("teamName") or "")))
    return list(found.values())


def parse_ranking(data: dict) -> list[RankingRow]:
    """Linhas do ranking completo de uma estatística (JSON de "fetchAllUrl"), pela ordem do FotMob."""
    rows = []
    for block in (data.get("TopLists") or [])[:1]:
        for entry in block.get("StatList") or []:
            player_id, value = _int_or_none(entry.get("ParticiantId")), number_or_none(entry.get("StatValue"))  # (sic)
            if player_id is None or value is None:
                continue
            rows.append(RankingRow(player_id, str(entry.get("ParticipantName") or ""),
                                   str(entry.get("TeamName") or ""), entry.get("ParticipantCountryCode"), value,
                                   _int_or_none(entry.get("MinutesPlayed")) or 0))
    return rows


def parse_recent_matches(props: dict) -> list[RecentMatch]:
    """Jogos recentes em que o jogador jogou (pageProps da página /players/<id>), do mais novo para o mais antigo."""
    matches = []
    for entry in (props.get("data") or {}).get("recentMatches") or []:
        kickoff = parse_time((entry.get("matchDate") or {}).get("utcTime"))
        if not kickoff or not entry.get("matchPageUrl") or not (number_or_none(entry.get("minutesPlayed")) or 0) > 0:
            continue
        teams = [str(entry.get("teamName") or ""), str(entry.get("opponentTeamName") or "")]
        home, away = teams if entry.get("isHomeTeam") else reversed(teams)
        matches.append(RecentMatch(str(entry["matchPageUrl"]), kickoff, home, away))
    return sorted(matches, key=lambda m: m.kickoff, reverse=True)


class FotmobClient:
    """Lê páginas do FotMob com intervalo mínimo entre pedidos."""

    def __init__(self, session: requests.Session, min_interval: float = 2.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o cliente.

        Args:
            session: Sessão HTTP partilhada.
            min_interval: Segundos mínimos entre pedidos (para não sobrecarregar o site).
            clock: Relógio monotónico (substituível nos testes).
            sleep: Função de espera (substituível nos testes).
        """
        self.session = session
        self.throttle = Throttle(min_interval, clock, sleep)

    def props(self, path: str) -> dict:
        """pageProps de uma página.

        Raises:
            FotmobError: se a página falhar ou não trouxer os dados.
        """
        return page_props(self._get(absolute(path)).text)

    def _get(self, url: str, params: dict | None = None) -> requests.Response:
        """GET com o intervalo mínimo entre pedidos; qualquer falha de rede ou HTTP passa a FotmobError."""
        self.throttle.wait()
        try:
            response = self.session.get(url, timeout=DEFAULT_TIMEOUT * 2, **({"params": params} if params else {}))
            response.raise_for_status()
        except requests.RequestException as exc:
            raise FotmobError(f"{url}: {exc}") from exc
        return response

    def search_players(self, name: str) -> list[PlayerRef]:
        """Jogadores com um nome parecido, do mais para o menos provável.

        Raises:
            FotmobError: se a pesquisa falhar ou não devolver JSON.
        """
        return self._json(parse_player_search, SEARCH_URL, {"term": name, "lang": "en"})

    def ranking(self, url: str) -> list[RankingRow]:
        """Ranking completo de uma estatística de uma liga ("fetchAllUrl" da página de estatísticas).

        Raises:
            FotmobError: se o pedido falhar ou não devolver JSON.
        """
        return self._json(parse_ranking, url)

    def _json(self, parse: Callable[[dict], list], url: str, params: dict | None = None) -> list:
        """Lê um endereço que devolve JSON simples e interpreta-o."""
        response = self._get(url, params)
        try:
            return parse(response.json())
        except (ValueError, AttributeError) as exc:
            raise FotmobError(f"{url}: JSON inválido: {exc}") from exc

    def recent_matches(self, player_id: int) -> list[RecentMatch]:
        """Jogos recentes em que o jogador entrou em campo, do mais novo para o mais antigo."""
        return parse_recent_matches(self.props(f"/players/{player_id}/x"))

    def league_fixtures(self, league_id: int) -> list[FixtureRef]:
        """Calendário completo da época atual de uma liga."""
        return parse_fixtures(self.props(f"/leagues/{league_id}/fixtures/x"))

    def league_teams(self, league_id: int) -> list[tuple[int, str]]:
        """Equipas de uma liga (id, nome)."""
        return parse_league_teams(self.props(f"/leagues/{league_id}/table/x"))

    def league_short_names(self, league_id: int) -> dict[int, str]:
        """Nome curto de cada equipa de uma liga (id → "Köln")."""
        return dict(parse_league_teams(self.props(f"/leagues/{league_id}/table/x"), "shortName"))

    def match(self, page_url: str) -> MatchData:
        """Jogo com as exibições de todos os jogadores."""
        data = parse_match(self.props(page_url))
        data.page_url = page_url.split("#", 1)[0]
        return data

    def squad(self, team_id: int) -> list[SquadPlayer]:
        """Plantel de uma equipa."""
        return parse_squad(self.props(f"/teams/{team_id}/squad/x"), team_id)
