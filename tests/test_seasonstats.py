"""Testes dos números da época sub-23: escolha dos jogadores, patamares, limite diário e formato do post."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from u23scout.copywriter import Copywriter
from u23scout.fotmob import FotmobError, RankingRow, parse_ranking
from u23scout.posts import PostContext, SeasonTotalsFormat, allowed_formats
from u23scout.seasonstats import SeasonStatsSettings, SeasonStatsSource, SeasonTotals, parse_season_totals

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def player_page(league=87, season="2026/2027", games=15, goals=12, assists=11, minutes=1237, birth="2007-07-13"):
    values = {"matches_uppercase": games, "goals": goals, "assists": assists, "minutes_played": minutes}
    return {"data": {"birthDate": {"utcTime": f"{birth}T00:00:00.000Z"},
                     "mainLeague": {"leagueId": league, "leagueName": "La Liga", "season": season,
                                    "stats": [{"localizedTitleId": k, "value": v} for k, v in values.items()]}}}


class FakeFotmob:
    """FotMob falso: uma liga (87), o seu ranking e as páginas dos jogadores."""

    def __init__(self, pages, rows=None):
        self.pages, self.calls = pages, []
        self.rows = rows if rows is not None else [self.row(pid, page) for pid, page in pages.items()]

    @staticmethod
    def row(pid, page):
        v = {s["localizedTitleId"]: s["value"] for s in page["data"]["mainLeague"]["stats"]}
        return RankingRow(pid, f"Player {pid}", "Team", "ESP", v["goals"] + v["assists"], v["minutes_played"])

    def props(self, path):
        self.calls.append(path)
        if path.startswith("/leagues/"):
            return {"stats": {"players": [{"name": "_goals_and_goal_assist", "fetchAllUrl": "u"}]}}
        page = self.pages[int(path.split("/")[2])]
        if page is None:
            raise FotmobError("503")
        return page

    def ranking(self, url):
        return self.rows


def source(pages, meta=None, rows=None, **over):
    client = FakeFotmob(pages, rows)
    return client, SeasonStatsSource(client, meta if meta is not None else {},
                                     SeasonStatsSettings(leagues=(87,), league_names=((87, "LaLiga"),), **over))


def names(stories):
    return [s.player_name for s in stories]


def test_story_has_the_four_totals():
    _, src = source({1: player_page()})
    facts = src.collect(NOW)[0]
    assert facts.season_totals == [("GAMES", "15"), ("GOALS", "12"), ("ASSISTS", "11"), ("MINUTES PER G/A", "54")]
    assert (facts.verified_age, facts.competition, facts.nationality_code) == (19, "LaLiga", "ES")


def test_only_young_and_efficient_players():
    pages = {1: player_page(birth="1998-01-01"),                    # 28 anos
             2: player_page(goals=4, assists=1, minutes=400),       # poucos golos + assistências
             3: player_page(goals=5, assists=5, minutes=1900)}      # um a cada 190 minutos
    assert source(pages)[1].collect(NOW) == []


def test_fewest_minutes_first_one_per_run_up_to_the_daily_limit():
    pages = {1: player_page(minutes=2000), 2: player_page(minutes=1000), 3: player_page(minutes=1500)}
    _, src = source(pages, posts_per_day=2)
    sent = []
    for run in range(4):
        for facts in src.collect(NOW + timedelta(minutes=10 * run)):
            sent.append(facts.player_name)
            src.mark_posted(facts, NOW)
    assert sent == ["Player 2", "Player 3"]
    assert names(src.collect(NOW + timedelta(days=1))) == ["Player 1"]


def test_unsent_story_comes_back():
    _, src = source({1: player_page()})
    assert names(src.collect(NOW)) == names(src.collect(NOW)) == ["Player 1"]


@pytest.mark.parametrize(("goals", "season", "again"), [
    (16, "2026/2027", False),   # 27: mesmo patamar de 23
    (17, "2026/2027", True),    # 28: patamar novo
    (12, "2027/2028", True),    # época nova
])
def test_repeats_only_on_a_new_step_or_season(goals, season, again):
    meta = {}
    _, src = source({1: player_page()}, meta)
    src.mark_posted(src.collect(NOW)[0], NOW)
    _, later = source({1: player_page(goals=goals, season=season)}, meta)
    assert bool(later.collect(NOW + timedelta(days=2))) is again


def test_nothing_before_the_post_hour():
    assert source({1: player_page()}, post_hour_utc=13)[1].collect(NOW) == []


def test_unusable_player_page_does_not_block_the_next_player():
    other_league = player_page(league=42, minutes=1000)
    client, src = source({1: other_league, 2: player_page()})
    assert names(src.collect(NOW)) == ["Player 2"]
    calls = client.calls.count("/players/1/x")
    src.collect(NOW)
    assert client.calls.count("/players/1/x") == calls   # só volta a tentar no dia seguinte


def test_fotmob_failure_is_not_fatal():
    rows = [RankingRow(1, "A", "T", None, 20, 1000)]
    assert source({1: None}, rows=rows)[1].collect(NOW) == []


def test_totals_singular_and_without_zeros():
    assert SeasonTotals(1, "s", 9, 0, 1, 90).lines() == [("GAMES", "9"), ("ASSIST", "1"), ("MINUTES PER G/A", "90")]
    assert parse_season_totals({"data": {"mainLeague": None}}) is None


def test_parse_ranking_ignores_incomplete_rows():
    data = {"TopLists": [{"StatList": [
        {"ParticiantId": 5, "ParticipantName": "A", "TeamName": "T", "StatValue": 13.0, "MinutesPlayed": 900},
        {"ParticipantName": "no id", "StatValue": 1}]}]}
    assert parse_ranking(data) == [RankingRow(5, "A", "T", None, 13.0, 900)]
    assert parse_ranking({}) == []


def test_post_format():
    totals = (("GAMES", "15"), ("GOALS", "12"), ("MINUTES PER G/A", "54"))
    post = SeasonTotalsFormat().render({"emoji": "🔥", "closer": "UNREAL", "closer_emoji": "👏"},
                                       PostContext("Lamine Yamal", 19, flag="🇪🇸", competition="LaLiga",
                                                   season_totals=totals))
    assert post.text == ("15 GAMES.\n12 GOALS.\n54 MINUTES PER G/A.\n\n"
                         "**LAMINE YAMAL (19)** in LaLiga this season. 🇪🇸🔥\n\nUNREAL 👏")
    assert len(post.card) == 3


def test_copywriter_offers_only_this_format():
    _, src = source({1: player_page()})
    facts = Copywriter.facts_payload(src.collect(NOW)[0])
    assert [type(f) for f in allowed_formats(facts)] == [SeasonTotalsFormat]
