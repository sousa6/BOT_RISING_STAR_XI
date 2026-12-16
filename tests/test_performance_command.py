"""Testes do comando /performance: escolha do jogador, último jogo com estatísticas e respostas no chat."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from u23scout.copywriter import CopyResult
from u23scout.fotmob import (
    FotmobClient,
    FotmobError,
    MatchData,
    PlayerPerformance,
    PlayerRef,
    RecentMatch,
    StatValue,
    parse_player_search,
    parse_recent_matches,
)
from u23scout.llm import LLMError
from u23scout.notifier import Notifier
from u23scout.performance_command import PerformanceCommand
from u23scout.performances import FotmobStoryFactory
from u23scout.pipeline import AgeVerifier
from u23scout.player_command import ANY_AGE, choose
from u23scout.publisher import StoryPublisher
from u23scout.snapshot import card_selector

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
YAMAL = PlayerRef(1, "Lamine Yamal", "Barcelona")


def played(player_id=1, name="Lamine Yamal", age=19, rating=8.5, stats=True) -> PlayerPerformance:
    values = {"touches_opp_box": StatValue(9), "chances_created": StatValue(5)} if stats else {}
    return PlayerPerformance(player_id, name, "Barcelona", "Getafe", 80, rating, age, "ESP", "Spain", "RW", "FWD",
                             "10", 1 if stats else 0, 0, values)


def game(url="/m/1", finished=True, players=None) -> tuple[RecentMatch, MatchData]:
    kickoff = datetime(2026, 12, 14, 20, tzinfo=UTC)
    return (RecentMatch(url, kickoff, "Barcelona", "Getafe"),
            MatchData("77", url, "LaLiga", "Barcelona", "Getafe", 2, 0, kickoff, finished, False,
                      [played()] if players is None else players))


class FakeClient:
    """FotMob falso: pesquisa e jogos definidos em cada teste."""

    def __init__(self, players=(YAMAL,), games=None, error=None):
        self.players, self.games, self.error = list(players), games if games is not None else [game()], error
        self.searched, self.asked = [], []

    def search_players(self, name):
        self.searched.append(name)
        if self.error:
            raise self.error
        return self.players

    def recent_matches(self, player_id):
        self.asked.append(player_id)
        return [recent for recent, _ in self.games]

    def match(self, page_url):
        return next(match for recent, match in self.games if recent.page_url == page_url)


class Chat(Notifier):
    """Guarda o que seria enviado."""

    def __init__(self):
        self.sent, self.texts = [], []

    def send(self, notification):
        self.sent.append(notification)
        return True

    def send_text(self, text, topic=None):
        assert topic == "performances"
        self.texts.append(text)
        return True


class Copy:
    def __init__(self, text="COPY", error=None):
        self.text, self.error = text, error

    def write(self, story):
        if self.error:
            raise self.error
        return CopyResult(text=self.text)


class NoPhotos:
    def build(self, story):
        return []


class NoLookup:
    def lookup(self, name, club=None):
        return None


def command(client, copy=None):
    chat = Chat()
    return PerformanceCommand(client, FotmobStoryFactory(), AgeVerifier(NoLookup(), ANY_AGE),
                              StoryPublisher(copy or Copy(), NoPhotos(), chat), chat), chat


def test_sends_the_copy_of_the_latest_match():
    cmd, chat = command(FakeClient())
    assert cmd.run("  Lamine   Yamal ", NOW)
    assert chat.texts == [] and chat.sent[0].copy == "COPY"
    assert "Barcelona 2-0 Getafe" in chat.sent[0].details and "14/12" in chat.sent[0].details


@pytest.mark.parametrize(("age", "rating"), [(34, 9.1), (19, 5.4), (None, 7.0)])
def test_any_age_and_rating_are_accepted(age, rating):
    cmd, chat = command(FakeClient(games=[game(players=[played(age=age, rating=rating)])]))
    assert cmd.run("Lamine Yamal", NOW)
    assert len(chat.sent) == 1
    assert ("Idade não confirmada" in chat.sent[0].details) is (age is None)


def test_id_skips_the_search():
    client = FakeClient()
    cmd, chat = command(client)
    assert cmd.run("1", NOW)
    assert client.searched == [] and client.asked == [1] and chat.sent


def test_ambiguous_name_lists_tappable_options():
    client = FakeClient([PlayerRef(5, "Endrick", "Real Madrid"), PlayerRef(6, "Endrick", "")])
    cmd, chat = command(client)
    assert cmd.run("endrick", NOW)
    assert "Endrick (Real Madrid)\n/performance_5" in chat.texts[0] and "sem clube" in chat.texts[0]
    assert client.asked == [] and chat.sent == []


@pytest.mark.parametrize(("names", "query", "expected"), [
    (["João Neves", "João Neves Silva"], "joao neves", 0),   # nome exato, sem acentos
    (["Bernardo Silva", "Fábio Silva"], "silva", None),      # só o apelido
    (["Endrick", "Endrick"], "Endrick", None),               # homónimos
    (["Florian Wirtz"], "wirtz", 0),                         # único resultado
])
def test_choose(names, query, expected):
    players = [PlayerRef(i, n, "") for i, n in enumerate(names)]
    assert choose(players, query) == (None if expected is None else players[expected])


@pytest.mark.parametrize(("latest", "reason"), [
    (game("/m/2", finished=False), "ainda não terminou"),
    (game("/m/2", players=[]), "não tem estatísticas"),
    (game("/m/2", players=[played(stats=False)]), "não tem estatísticas"),
])
def test_unusable_latest_match_falls_back_and_says_so(latest, reason):
    cmd, chat = command(FakeClient(games=[latest, game()]))
    assert cmd.run("Lamine Yamal", NOW)
    assert reason in chat.sent[0].details


def test_replies_when_there_is_nothing_to_send():
    for client, query, text in [(FakeClient([]), "Xyz", "Não encontrei nenhum jogador"),
                                (FakeClient(games=[]), "Lamine Yamal", "Não encontrei um jogo"),
                                (FakeClient(), "  ", "Exemplo: /performance")]:
        cmd, chat = command(client)
        assert cmd.run(query, NOW)
        assert text in chat.texts[0] and chat.sent == []


@pytest.mark.parametrize(("client", "copy", "text"), [
    (FakeClient(error=FotmobError("403")), None, "FotMob"),
    (FakeClient(), Copy(error=LLMError("quota")), "LLM"),
    (FakeClient(), Copy(error=RuntimeError("boom")), "inesperado"),
    (FakeClient(), Copy(text=""), "Não consegui"),
])
def test_every_failure_is_answered(client, copy, text):
    cmd, chat = command(client, copy)
    assert cmd.run("Lamine Yamal", NOW) is False
    assert text in chat.texts[0]


def test_parse_player_search_skips_coaches_and_empty_answers():
    def option(pid, name, coach=False):
        return {"text": f"{name}|{pid}", "payload": {"id": str(pid), "isCoach": coach, "teamName": "T"}}
    data = {"squadMemberSuggest": [{"options": [option(1, "A B"), option(2, "Mister", True), option(1, "A B")]}]}
    assert parse_player_search(data) == [PlayerRef(1, "A B", "T")]
    assert parse_player_search({"took": 1}) == []


def test_parse_recent_matches_only_when_he_played_newest_first():
    def entry(day, minutes, home=True):
        return {"matchDate": {"utcTime": f"2026-12-{day:02}T20:00:00.000Z"}, "matchPageUrl": f"/m/{day}",
                "minutesPlayed": minutes, "teamName": "Barça", "opponentTeamName": "Getafe", "isHomeTeam": home}
    found = parse_recent_matches({"data": {"recentMatches": [entry(1, 90), entry(9, 0), entry(5, 12, False)]}})
    assert [m.page_url for m in found] == ["/m/5", "/m/1"]
    assert (found[0].home, found[0].away) == ("Getafe", "Barça")
    assert parse_recent_matches({}) == []


def test_search_that_is_not_json_is_a_fotmob_error():
    class Session:
        def get(self, url, **kwargs):
            class Response:
                text = "<html>"
                def raise_for_status(self): ...
                def json(self): raise ValueError("no json")
            return Response()
    with pytest.raises(FotmobError):
        FotmobClient(Session(), 0).search_players("x")


def test_rating_card_selector_accepts_current_and_previous_links():
    selector = card_selector(146)
    for link in ("/players/146/", "player=146#", "player=146&"):
        assert f'a[href*="{link}"]:has(' in selector
