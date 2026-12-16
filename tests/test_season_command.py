"""Testes do comando /season: totais da época por posição, ligas em fases, época certa e respostas no chat."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.fotmob import FotmobError, PlayerRef
from u23scout.notifier import Notifier
from u23scout.pipeline import AgeVerifier
from u23scout.player_command import ANY_AGE
from u23scout.publisher import StoryPublisher
from u23scout.season_command import SeasonCommand
from u23scout.seasonstats import is_current_season, parse_season_player, parse_season_totals

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
YAMAL = PlayerRef(1, "Lamine Yamal", "Barcelona")
OUTFIELD = {"goals": 12, "assists": 11, "matches_uppercase": 15, "minutes_played": 1237}
KEEPER = {"clean_sheet_title": 7, "goals_conceded": 12, "saved_penalties": "1/1", "matches_uppercase": 15,
          "minutes_played": 1330}


def stats(values: dict) -> list[dict]:
    return [{"localizedTitleId": key, "statValue": str(value)} for key, value in values.items()]


def page(main=None, position="RW", league=87, season="2026/2027", details=None, career=(), recent=(), **over) -> dict:
    """Página de um jogador com a estrutura real do FotMob."""
    main = OUTFIELD if main is None else main
    games = main.get("matches_uppercase")
    data = {
        "name": "Lamine Yamal", "birthDate": {"utcTime": "2007-07-13T00:00:00.000Z"},
        "primaryTeam": {"teamName": "Barcelona"},
        "playerInformation": [{"title": "Height"}, {"title": "Country", "countryCode": "ESP"}],
        "positionDescription": {"positions": [{"strPosShort": {"label": "AM"}, "isMainPosition": False},
                                              {"strPosShort": {"label": position}, "isMainPosition": True}]},
        "mainLeague": {"leagueId": league, "leagueName": "FotMob League", "season": season,
                       "stats": [{"localizedTitleId": k, "value": v} for k, v in main.items()]},
        "statSeasons": [{"seasonName": season, "tournaments": [{"tournamentId": league}, {"tournamentId": 42}]}],
        "firstSeasonStats": {"topStatCard": {"items": stats({"matches_uppercase": games})},
                             "statsSection": {"items": [{"items": stats(details or {})}]}},
        "careerHistory": {"careerItems": {"senior": {"seasonEntries": [{"tournamentStats": [
            {"leagueId": lg, "seasonName": year, "appearances": g, "goals": s, "assists": a, "cleanSheets": cs}
            for lg, year, g, s, a, cs in career]}]}}},
        "recentMatches": [{"leagueId": lg, "matchDate": {"utcTime": f"{day}T20:00:00.000Z"}, "minutesPlayed": m,
                           "goals": g, "assists": a} for lg, day, m, g, a in recent],
    }
    return {"data": data | over}


class FakeClient:
    """FotMob falso: pesquisa e página do jogador."""

    def __init__(self, props=None, players=(YAMAL,), error=None):
        self.page, self.players, self.error = page() if props is None else props, list(players), error

    def search_players(self, name):
        return self.players

    def props(self, path):
        assert path == "/players/1/x"
        if self.error:
            raise self.error
        return self.page


class Chat(Notifier):
    """Guarda o que seria enviado e confirma o tópico."""

    def __init__(self):
        self.sent, self.texts = [], []

    def send(self, notification):
        assert notification.topic == "season"
        self.sent.append(notification)
        return True

    def send_text(self, text, topic=None):
        assert topic == "season"
        self.texts.append(text)
        return True


class LLM:
    def json(self, *args, **kwargs):
        return {"format": "season", "fields": {"emoji": "🔥"}}


class NoPhotos:
    def build(self, story):
        return []


class NoLookup:
    def lookup(self, name, club=None):
        return None


def ask(client=None, query="Lamine Yamal", now=NOW, names=None) -> tuple[bool, Chat]:
    """Corre o comando com o copy montado pelo código e devolve o resultado e o chat."""
    chat = Chat()
    writer = Copywriter(LLM(), StyleProfile([], ""), "en", 600, "none")
    command = SeasonCommand(client or FakeClient(), {87: "LaLiga"} if names is None else names,
                            AgeVerifier(NoLookup(), ANY_AGE), StoryPublisher(writer, NoPhotos(), chat), chat)
    return command.run(query, now), chat


def lines(props) -> list[str]:
    return [f"{value} {label}" for label, value in parse_season_totals(props).lines()]


def test_sends_the_season_totals():
    ok, chat = ask()
    assert ok and chat.texts == []
    assert chat.sent[0].copy == ("15 GAMES.\n12 GOALS.\n11 ASSISTS.\n54 MINUTES PER G/A.\n\n"
                                 "LAMINE YAMAL (19) in LaLiga this season. 🇪🇸🔥")
    assert "19 anos ✅" in chat.sent[0].details and "LaLiga 2026/2027, league matches only" in chat.sent[0].details


def test_any_age_and_no_minimum():
    _, chat = ask(FakeClient(page(OUTFIELD | {"goals": 1, "assists": 0}, birthDate={"utcTime": "1987-06-24T00:00Z"})))
    assert "1 GOAL.\n1237 MINUTES PER G/A." in chat.sent[0].copy and "(39)" in chat.sent[0].copy


def test_unknown_birth_date_is_flagged():
    _, chat = ask(FakeClient(page(birthDate=None)))
    assert "LAMINE YAMAL in LaLiga" in chat.sent[0].copy and "Idade não verificada" in chat.sent[0].details


@pytest.mark.parametrize(("names", "expected"), [({87: "LaLiga"}, "in LaLiga this"), ({}, "in FotMob League this")])
def test_configured_league_name_first(names, expected):
    assert expected in ask(names=names)[1].sent[0].copy


def test_without_goals_and_assists_shows_the_minutes():
    assert lines(page({"goals": 0, "assists": 0, "matches_uppercase": 6, "minutes_played": 114})) == [
        "6 GAMES", "114 MINUTES"]


def test_keeper_has_saves_and_clean_sheets():
    career = [(87, "2026/2027", "15", "0", "1", "7"), (42, "2026/2027", "5", "0", "0", "2")]
    assert lines(page(KEEPER, "GK", details={"saves": 32}, career=career)) == [
        "15 GAMES", "1 ASSIST", "32 SAVES", "7 CLEAN SHEETS"]
    assert lines(page(KEEPER, "GK")) == ["15 GAMES", "7 CLEAN SHEETS"]   # sem histórico nem detalhes


@pytest.mark.parametrize(("position", "over", "shown"), [
    ("CB", {}, True),
    ("RW", {}, False),                                                                          # não é defesa
    ("LB", {"statSeasons": [{"seasonName": "2026/2027", "tournaments": [{"tournamentId": 42}]}]}, False),  # outra prova
    ("LB", {"statSeasons": [{"seasonName": "2025/2026", "tournaments": [{"tournamentId": 87}]}]}, False),  # outra época
    ("LB", {"statSeasons": []}, False),
])
def test_clean_sheets_only_for_defenders_and_in_the_same_league(position, over, shown):
    found = lines(page(position=position, details={"clean_sheet_team_title": 4}, **over))
    assert ("4 CLEAN SHEETS" in found) is shown and len(found) == 4 + shown


def test_details_of_another_phase_are_ignored():
    props = page(position="CB", details={"clean_sheet_team_title": 4, "matches_uppercase": 9})
    assert len(lines(props)) == 4


SPLIT = {"league": 112, "season": "2026",
         "career": [(112, "2026", "2", "3", "0", None), (112, "2026", "1", "0", "1", None),  # dois clubes
                    (112, "2025", "30", "9", "9", None)]}
FIRST_PHASE = {"goals": 2, "assists": 0, "matches_uppercase": 1, "minutes_played": 90}


def test_league_in_phases_uses_the_whole_season():
    recent = [(112, "2026-03-01", 90, 2, 0), (112, "2026-12-01", 80, 1, 0), (45, "2026-11-20", 90, 3, 3),
              (112, "2026-11-01", 0, 0, 0), (112, "2026-10-01", 70, 0, 1), (112, "2025-12-01", 90, 1, 1)]
    assert lines(page(FIRST_PHASE, recent=recent, **SPLIT)) == ["3 GAMES", "3 GOALS", "1 ASSIST", "60 MINUTES PER G/A"]


def test_unknown_minutes_are_left_out_and_said():
    _, chat = ask(FakeClient(page(FIRST_PHASE, recent=[(112, "2026-12-01", 80, 1, 0)], **SPLIT)))
    assert "MINUTES" not in chat.sent[0].copy and "3 GAMES.\n3 GOALS.\n1 ASSIST." in chat.sent[0].copy
    assert "Sem os minutos por G/A" in chat.sent[0].details and "0 minutes" not in chat.sent[0].details


@pytest.mark.parametrize(("season", "today", "current"), [
    ("2026/2027", date(2026, 7, 25), True), ("2026/2027", date(2027, 6, 30), True),
    ("2026/2027", date(2027, 7, 1), False), ("2025/2026", date(2026, 12, 16), False),
    ("2026", date(2026, 12, 31), True), ("2026", date(2026, 2, 1), True), ("2026", date(2027, 1, 1), False),
    ("", date(2026, 12, 16), False),
])
def test_this_season_must_be_true(season, today, current):
    assert is_current_season(season, today) is current


def test_past_season_is_named():
    _, chat = ask(FakeClient(page(season="2025/2026")))
    assert "in the 2025/2026 LaLiga season. 🇪🇸" in chat.sent[0].copy and "this season" not in chat.sent[0].copy
    assert "⚠️ Números de 2025/2026" in chat.sent[0].details


@pytest.mark.parametrize(("props", "text"), [
    (page(mainLeague={"stats": None}), "não tem números de Lamine Yamal"),       # sem clube ou retirado
    (page(mainLeague=None), "não tem números de Lamine Yamal"),
    (page(dict.fromkeys(OUTFIELD, 0)), "ainda não jogou em LaLiga 2026/2027"),
    ({"data": None}, "Não encontrei este jogador"),
])
def test_no_numbers_gets_a_clear_reply(props, text):
    ok, chat = ask(FakeClient(props))
    assert ok and chat.sent == [] and text in chat.texts[0]


def test_usage_options_and_failures_are_answered_in_the_season_topic():
    assert "Exemplo: /season" in ask(query=" ")[1].texts[0]
    twins = [PlayerRef(5, "Endrick", "Real Madrid"), PlayerRef(6, "Endrick", "")]
    _, chat = ask(FakeClient(players=twins), "endrick")
    assert "Endrick (Real Madrid)\n/season_5" in chat.texts[0] and "/season_6" in chat.texts[0] and chat.sent == []
    ok, chat = ask(FakeClient(error=FotmobError("404")), "1")
    assert not ok and "FotMob não respondeu" in chat.texts[0]


def test_player_without_club_or_country():
    player = parse_season_player(page(primaryTeam=None, playerInformation=None, positionDescription=None), 1)
    assert (player.team, player.country_code, player.position, player.birth) == (None, None, None, date(2007, 7, 13))
