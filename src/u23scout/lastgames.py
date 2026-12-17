"""Últimos jogos de um jogador na liga, com os golos e as assistências de cada um (comandos /last3games a /last5games).

Só contam os jogos da liga principal do jogador pelo clube do mais recente: é o que a frase do post diz («in his last
four Bundesliga games for Köln»). Os jogos, os golos e as assistências vêm todos da página do jogador no FotMob.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from .analyst import StoryFacts
from .countries import iso_code
from .fotmob import number_or_none, parse_time
from .players import age_on
from .seasonstats import SeasonPlayer
from .sources import NewsItem

GAME_COUNTS = (3, 4, 5)  # há um comando para cada um
GOAL, ASSIST, CLEAN_SHEET, NOTHING = "⚽", "🅰️", "🧤", "❌"
FULL_GAME = 90
_WOMEN_SUFFIX = " (W)"


@dataclass(frozen=True)
class LeagueGame:
    """Um jogo da liga em que o jogador entrou em campo.

    Attributes:
        kickoff: Hora do jogo.
        page_url: Página do jogo no FotMob.
        team_id: Clube do jogador.
        team: Nome do clube.
        opponent_id: Adversário.
        opponent: Nome do adversário.
        minutes: Minutos jogados.
        goals: Golos.
        assists: Assistências.
        conceded: Golos sofridos pela equipa (None = desconhecidos).
    """

    kickoff: datetime
    page_url: str
    team_id: int
    team: str
    opponent_id: int
    opponent: str
    minutes: int
    goals: int
    assists: int
    conceded: int | None = None

    def marks(self, keeper: bool = False) -> str:
        """Um símbolo por golo e por assistência; ❌ sem nenhum. Nos guarda-redes conta também a baliza a zero."""
        clean_sheet = keeper and self.conceded == 0 and self.minutes >= FULL_GAME
        return GOAL * self.goals + ASSIST * self.assists + CLEAN_SHEET * clean_sheet or NOTHING


def command_name(count: int) -> str:
    """Nome do comando que pede este número de jogos ("last4games")."""
    return f"last{count}games"


def parse_main_league(props: dict) -> tuple[int, str] | None:
    """Liga principal do jogador (id, nome), ou None se não tiver nenhuma (pageProps de /players/<id>)."""
    main = (props.get("data") or {}).get("mainLeague") or {}
    league = main.get("leagueId")
    return (int(league), str(main.get("leagueName") or "")) if league is not None else None


def parse_league_games(props: dict, league_id: int) -> list[LeagueGame]:
    """Jogos do jogador nesta liga pelo clube do mais recente, do mais novo para o mais antigo."""
    games = []
    for entry in (props.get("data") or {}).get("recentMatches") or []:
        kickoff = parse_time((entry.get("matchDate") or {}).get("utcTime"))
        minutes = int(number_or_none(entry.get("minutesPlayed")) or 0)
        if entry.get("leagueId") != league_id or not kickoff or minutes <= 0:
            continue
        conceded = number_or_none(entry.get("awayScore" if entry.get("isHomeTeam") else "homeScore"))
        games.append(LeagueGame(
            kickoff, str(entry.get("matchPageUrl") or ""),
            int(number_or_none(entry.get("teamId")) or 0), _plain(entry.get("teamName")),
            int(number_or_none(entry.get("opponentTeamId")) or 0), _plain(entry.get("opponentTeamName")), minutes,
            int(number_or_none(entry.get("goals")) or 0), int(number_or_none(entry.get("assists")) or 0),
            int(conceded) if conceded is not None else None))
    games.sort(key=lambda g: g.kickoff, reverse=True)
    return [g for g in games if g.team_id == games[0].team_id]


def _plain(name: object) -> str:
    """Nome de uma equipa sem a marca do futebol feminino ("Barcelona (W)" → "Barcelona")."""
    return str(name or "").removesuffix(_WOMEN_SUFFIX)


def possessive(props: dict) -> str:
    """Determinante da frase do post, pelo género que o FotMob indica; "the" se não o indicar."""
    return {"male": "his", "female": "her"}.get((props.get("data") or {}).get("gender"), "the")


def last_games_story(player: SeasonPlayer, games: list[LeagueGame], league_id: int, competition: str, pronoun: str,
                     short_names: Mapping[int, str], requested: int, now: datetime) -> StoryFacts:
    """História com os últimos jogos de um jogador na liga.

    Args:
        player: De quem são os jogos.
        games: Jogos a mostrar, do mais novo para o mais antigo (pelo menos um); no post saem pela ordem em que
            foram jogados.
        league_id: Liga do FotMob.
        competition: Nome da liga no post.
        pronoun: Ver possessive().
        short_names: Nome curto de cada equipa (id → nome); sem ele, fica o do jogo.
        requested: Jogos pedidos, que podem ser mais do que os que há.
        now: Momento de referência.
    """
    today, latest, keeper = now.date(), games[0], player.position == "GK"
    ordered = [(g, _plain(short_names.get(g.opponent_id)) or g.opponent) for g in reversed(games)]
    team = _plain(short_names.get(latest.team_id)) or latest.team
    item = NewsItem(uid=f"{command_name(requested)}-{league_id}-{player.player_id}-{today.isoformat()}",
                    title=f"{player.name}: last {len(games)} {competition} games for {team}",
                    link=f"https://www.fotmob.com/players/{player.player_id}", summary="", source="FotMob",
                    published=now)
    totals = [("Goals", sum(g.goals for g in games)), ("Assists", sum(g.assists for g in games)),
              ("Minutes", sum(g.minutes for g in games))]
    return StoryFacts(
        item=item, player_name=player.name, category="performance",
        facts=[f"{g.kickoff:%Y-%m-%d} vs {name}: {g.goals} goals, {g.assists} assists, {g.minutes} minutes"
               for g, name in ordered],
        stats=[(label, str(value)) for label, value in totals], score=8, club=team,
        nationality_code=iso_code(player.country_code), position=player.position, competition=competition,
        event_date=latest.kickoff.date(), verified_age=age_on(player.birth, today) if player.birth else None,
        age_source="FotMob", last_games=[(g.marks(keeper), name) for g, name in ordered], pronoun=pronoun,
    )
