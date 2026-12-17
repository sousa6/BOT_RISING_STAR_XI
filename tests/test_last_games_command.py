"""Testes dos comandos /last3games a /last5games: jogos escolhidos, símbolos, frase do post, avisos e botão."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from u23scout import main as main_module
from u23scout.buttons import CommandButtons
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.fotmob import FotmobError, PlayerRef, parse_league_teams
from u23scout.last_games_command import LastGamesCommand
from u23scout.notifier import Notifier
from u23scout.pipeline import AgeVerifier
from u23scout.player_command import ANY_AGE
from u23scout.publisher import StoryPublisher

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
KOLN, OLD_CLUB = (8722, "1. FC Köln"), (8586, "Tottenham Hotspur")
MOORE = PlayerRef(1, "Mikey Moore", "1. FC Köln")
SHORT = {8722: "Köln", 1: "Bayern"}


def game(day, opponent, goals=0, assists=0, *, minutes=90, league=54, team=KOLN, home=True, score=(1, 1), rival=0):
    return {"teamId": team[0], "teamName": team[1], "opponentTeamId": rival, "opponentTeamName": opponent,
            "isHomeTeam": home, "matchDate": {"utcTime": f"{day}:00.000Z" if "T" in day else f"{day}T14:30:00.000Z"},
            "matchPageUrl": f"/matches/{opponent}", "leagueId": league, "homeScore": score[0], "awayScore": score[1],
            "minutesPlayed": minutes, "goals": goals, "assists": assists}


GAMES = [
    game("2026-12-12", "Leipzig", 2),
    game("2026-12-05", "Augsburg"),
    game("2026-12-01", "Holstein Kiel", 3, league=209),      # taça
    game("2026-11-28", "Elversberg", 0, 1),
    game("2026-11-24", "Mainz", minutes=0),                  # não entrou
    game("2026-11-20", "Bayern München", 1, rival=1),
    game("2026-11-08", "Leverkusen"),
    game("2026-05-01", "Dortmund", 4, team=OLD_CLUB),        # mesma liga, outro clube
]


def page(games=GAMES, position="LW", **over) -> dict:
    """Página de um jogador com a estrutura real do FotMob."""
    return {"data": {
        "name": "Mikey Moore", "gender": "male", "birthDate": {"utcTime": "2007-08-11T00:00:00.000Z"},
        "primaryTeam": {"teamName": "1. FC Köln"}, "playerInformation": [{"countryCode": "ENG"}],
        "positionDescription": {"positions": [{"strPosShort": {"label": position}, "isMainPosition": True}]},
        "mainLeague": {"leagueId": 54, "leagueName": "Bundesliga"}, "recentMatches": list(games)} | over}


class FakeClient:
    """FotMob falso: pesquisa, página do jogador, estado do jogo e nomes curtos."""

    def __init__(self, props=None, players=(MOORE,), finished=True, names=SHORT):
        self.page, self.players = props or page(), list(players)
        self.finished, self.names, self.matches = finished, names, []

    def search_players(self, name):
        return self.players

    def props(self, path):
        assert path == "/players/1/x"
        return self.page

    def match(self, url):
        self.matches.append(url)
        return SimpleNamespace(finished=self.finished)

    def league_short_names(self, league_id):
        assert league_id == 54
        if self.names is None:
            raise FotmobError("503")
        return self.names


class Chat(Notifier):
    """Guarda o que seria enviado e confirma o tópico."""

    def __init__(self):
        self.sent, self.texts = [], []

    def send(self, notification):
        assert notification.topic == "performances"
        self.sent.append(notification)
        return True

    def send_text(self, text, topic=None):
        assert topic == "performances"
        self.texts.append(text)
        return True


class LLM:
    def json(self, *args, **kwargs):
        return {"format": "last_games", "fields": {"emoji": "🥶", "closer": "On the rise", "closer_emoji": "🚀"}}


def ask(client=None, count=4, query="Mikey Moore", now=NOW) -> tuple[bool, Chat]:
    chat = Chat()
    publisher = StoryPublisher(Copywriter(LLM(), StyleProfile([], ""), "en", 600, "none"),
                               SimpleNamespace(build=lambda story: []), chat, CommandButtons())
    verifier = AgeVerifier(SimpleNamespace(lookup=lambda name, club=None: None), ANY_AGE)
    command = LastGamesCommand(count, client or FakeClient(), {}, verifier, publisher, chat)
    return command.run(query, now), chat


def rows(chat) -> list[str]:
    return chat.sent[0].copy.split("\n\n")[1].splitlines()


def test_post_has_the_account_format():
    ok, chat = ask()
    assert ok and chat.texts == []
    assert chat.sent[0].copy == (
        "🏴󠁧󠁢󠁥󠁮󠁧󠁿🥶 MIKEY MOORE (19) in his last four Bundesliga games for Köln:\n\n"
        "⚽ vs Bayern\n🅰️ vs Elversberg\n❌ vs Augsburg\n⚽⚽ vs Leipzig\n\nON THE RISE 🚀")
    assert "⚠️" not in chat.sent[0].details


@pytest.mark.parametrize(("count", "word"), [(3, "three"), (4, "four"), (5, "five")])
def test_number_of_games_and_button(count, word):
    _, chat = ask(count=count)
    assert f"his last {word} Bundesliga games" in chat.sent[0].copy and len(rows(chat)) == count
    assert chat.sent[0].buttons[-1][0]["callback_data"] == f"last{count}games:1"


@pytest.mark.parametrize(("available", "phrase"), [
    (2, "his last two Bundesliga games"), (1, "his last Bundesliga game ")])
def test_fewer_games_than_asked(available, phrase):
    _, chat = ask(FakeClient(page(GAMES[:available])))
    assert phrase in chat.sent[0].copy and f"só tem {available} em Bundesliga" in chat.sent[0].details


def test_goals_then_assists_in_the_same_game():
    assert rows(ask(FakeClient(page([game("2026-12-12", "Leipzig", 2, 1)])))[1]) == ["⚽⚽🅰️ vs Leipzig"]


@pytest.mark.parametrize(("position", "over", "mark"), [
    ("GK", {}, "🧤"), ("GK", {"home": False, "score": (0, 3)}, "🧤"), ("GK", {"score": (3, 1)}, "❌"),
    ("GK", {"minutes": 45}, "❌"), ("GK", {"score": (None, None)}, "❌"), ("LW", {}, "❌"),
])
def test_clean_sheets_only_for_keepers_in_full_games(position, over, mark):
    games = [game("2026-12-12", "Leipzig", **({"score": (2, 0)} | over))]
    assert rows(ask(FakeClient(page(games, position)))[1]) == [f"{mark} vs Leipzig"]


@pytest.mark.parametrize(("gender", "word"), [("female", "her"), (None, "the")])
def test_pronoun_and_womens_team_names(gender, word):
    games = [game("2026-12-12", "Real Madrid (W)", 1, team=(9, "Barcelona (W)"))]
    _, chat = ask(FakeClient(page(games, gender=gender, primaryTeam={"teamName": "Barcelona"})))
    assert f"in {word} last Bundesliga game for Barcelona:\n\n⚽ vs Real Madrid\n" in chat.sent[0].copy
    assert "clube atual" not in chat.sent[0].details


def test_game_in_progress_is_left_out():
    live = [game("2026-12-16T11:00", "Mainz", 1), *GAMES]
    client = FakeClient(page(live), finished=False)
    _, chat = ask(client)
    assert rows(chat)[-1] == "⚽⚽ vs Leipzig" and "Mainz ainda não terminou" in chat.sent[0].details
    assert rows(ask(FakeClient(page(live)))[1])[-1] == "⚽ vs Mainz"
    client = FakeClient()
    ask(client)
    assert client.matches == []  # jogos antigos não gastam um pedido


def test_without_short_names_uses_the_full_ones():
    ok, chat = ask(FakeClient(names=None))
    assert ok and "for 1. FC Köln:" in chat.sent[0].copy and "⚽ vs Bayern München" in chat.sent[0].copy


def test_player_who_changed_clubs_is_flagged():
    _, chat = ask(FakeClient(page(primaryTeam={"teamName": "Ajax"})))
    assert "o clube atual é Ajax" in chat.sent[0].details


@pytest.mark.parametrize(("props", "text"), [
    (page(mainLeague=None), "não indica a liga de Mikey Moore"), (page([]), "Não encontrei jogos recentes"),
    (page(recentMatches=None), "Não encontrei jogos recentes"), ({"data": None}, "Não encontrei este jogador"),
])
def test_no_games_gets_a_clear_reply(props, text):
    ok, chat = ask(FakeClient(props))
    assert ok and chat.sent == [] and text in chat.texts[0]


def test_namesakes_get_options_of_the_same_command():
    twins = [PlayerRef(5, "Endrick", "Real Madrid"), PlayerRef(6, "Endrick", "")]
    assert "/last3games_5" in ask(FakeClient(players=twins), 3, "endrick")[1].texts[0]


def test_short_names_come_from_the_league_table():
    table = {"table": [{"data": {"table": {"all": [{"id": 8722, "name": "1. FC Köln", "shortName": "Köln"}]}}}]}
    assert parse_league_teams(table, "shortName") == [(8722, "Köln")]
    assert parse_league_teams(table) == [(8722, "1. FC Köln")]


def test_command_line_and_workflow(monkeypatch):
    calls = []
    monkeypatch.setattr(main_module, "build_last_games_command", lambda settings, dry_run, count, preview: (
        SimpleNamespace(run=lambda query, previous: calls.append((count, query, previous)) or True)))
    assert main_module.main(["--last-games=Mikey Moore", "--games=4", "--previous-copy=OLD"]) == 0
    assert calls == [(4, "Mikey Moore", "OLD")]
    workflow = yaml.safe_load(Path(".github/workflows/last-games.yml").read_text(encoding="utf-8"))
    run = workflow["jobs"]["last-games"]["steps"][-1]
    assert run["run"].endswith('--last-games="$QUERY" --games="$GAMES" --previous-copy="$PREVIOUS"')
    assert run["env"]["GAMES"] == "${{ inputs.games }}"
