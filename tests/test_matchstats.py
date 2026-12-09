"""Testes da fonte de estatísticas de jogos (API-Football), sem rede."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from u23scout.matchstats import (
    ApiFootballError,
    BudgetExhausted,
    MatchStatsSource,
    PerformanceRules,
    PerformanceStoryFactory,
    RequestBudget,
    TrackedCompetition,
    mark_leaders,
    player_lines,
)

KICKOFF = "2026-12-09T20:00:00+00:00"
AFTER = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)    # 120 min depois do início
BEFORE = datetime(2026, 12, 9, 21, 30, tzinfo=UTC)  # 90 min depois do início


def player(pid, name, minutes=90, rating="6.8", goals=0, assists=0, key=0, shots=0, dribbles=0, tackles=0,
           position="M"):
    return {"player": {"id": pid, "name": name}, "statistics": [{
        "games": {"minutes": minutes, "rating": rating, "position": position},
        "goals": {"total": goals or None, "assists": assists or None, "saves": None},
        "passes": {"key": key or None}, "shots": {"total": shots or None, "on": None},
        "dribbles": {"success": dribbles or None, "attempts": dribbles or None},
        "tackles": {"total": tackles or None, "interceptions": None},
        "duels": {"won": None, "total": None}, "fouls": {"drawn": None},
    }]}


def fixture(fid=1, status="FT", league="UEFA Youth League", country="World", players=None):
    return {
        "fixture": {"id": fid, "date": KICKOFF, "status": {"short": status}},
        "league": {"name": league, "country": country},
        "teams": {"home": {"name": "Benfica U19"}, "away": {"name": "Ajax U19"}},
        "goals": {"home": 2, "away": 1},
        "players": players if players is not None else [
            {"team": {"name": "Benfica U19"}, "players": [
                player(10, "J. Silva", rating="8.4", goals=1, assists=1, key=4, dribbles=3),
                player(11, "Veteran", rating="7.0", key=1),
                player(12, "Sub Kid", minutes=10, rating="7.9", goals=1),
            ]},
            {"team": {"name": "Ajax U19"}, "players": [
                player(20, "K. de Boer", rating="7.6", tackles=5, shots=4),
                player(21, "Quiet", rating="6.4"),
            ]},
        ],
    }


class FakeClient:
    """Cliente falso: responde por (caminho, parâmetro) e conta os pedidos."""

    def __init__(self, schedule=None, by_id=None, error=None, budget_limit=90):
        self.schedule = schedule if schedule is not None else [fixture(status="NS")]
        self.by_id = by_id or {}
        self.error = error
        self.calls = []
        self.budget = RequestBudget({}, budget_limit, date(2026, 12, 9))

    def get(self, path, params):
        if not self.budget.available():
            raise BudgetExhausted("acabou")
        self.budget.consume(None)
        self.calls.append(params)
        if self.error:
            raise self.error
        if "date" in params:
            return self.schedule
        return [self.by_id[str(params["id"])]] if str(params["id"]) in self.by_id else []


def source(client, meta=None):
    return MatchStatsSource(client, meta if meta is not None else {},
                            [TrackedCompetition("UEFA Youth League", "World")], PerformanceRules())


# ---------- extração e critérios ----------

def test_player_lines_and_leaders():
    lines = player_lines(fixture())
    mark_leaders(lines)
    by_name = {line.name: line for line in lines}
    assert by_name["J. Silva"].opponent == "Ajax U19" and by_name["J. Silva"].rating == 8.4
    assert ("CHANCES CREATED", 4) in by_name["J. Silva"].leads
    assert ("TACKLES", 5) in by_name["K. de Boer"].leads and ("SHOTS", 4) in by_name["K. de Boer"].leads


def test_leader_requires_unique_top_and_minimum():
    lines = player_lines(fixture(players=[{"team": {"name": "A"}, "players": [
        player(1, "A", key=3), player(2, "B", key=3), player(3, "C", tackles=1)]}]))
    mark_leaders(lines)
    assert all(not line.leads for line in lines)  # empate em 3 e máximo de 1 abaixo do mínimo


def test_standout_rules():
    lines = {line.name: line for line in player_lines(fixture())}
    mark_leaders(list(lines.values()))
    rules = PerformanceRules()
    assert rules.is_standout(lines["J. Silva"])        # golo + assistência
    assert rules.is_standout(lines["K. de Boer"])      # nota 7.6 e lidera 2 indicadores
    assert not rules.is_standout(lines["Veteran"])     # nota 7.0, sem nada
    assert not rules.is_standout(lines["Sub Kid"])     # só 10 minutos
    assert rules.score(lines["J. Silva"]) > rules.score(lines["K. de Boer"]) >= 6


def test_story_from_performance():
    line = next(x for x in player_lines(fixture()) if x.name == "J. Silva")
    line.leads = [("CHANCES CREATED", 4)]
    story = PerformanceStoryFactory().build(line, fixture(), 9, AFTER)
    assert story.player_name == "Silva" and story.requires_verified_age
    assert story.competition == "UEFA Youth League" and story.opponent == "Ajax U19"
    assert "Final score: Benfica U19 2-1 Ajax U19" in story.facts
    assert "MOST CHANCES CREATED in the match (4)" in story.facts
    assert [c.label for c in story.card_stats] == ["GOAL", "ASSIST", "CHANCES CREATED", "MATCH RATING"]
    assert story.card_stats[-1].value == "8.4"


# ---------- calendário, verificações e orçamento ----------

def test_schedule_fetched_once_per_day_and_only_tracked():
    client = FakeClient(schedule=[fixture(1, "NS"), fixture(2, "NS", league="Premier League", country="Egypt")])
    meta = {}
    source(client, meta).collect(BEFORE)
    source(client, meta).collect(BEFORE)
    assert sum("date" in c for c in client.calls) == 1
    assert list(meta["fixtures"]) == ["1"]


def test_fixture_not_checked_before_expected_end():
    client = FakeClient(by_id={"1": fixture()})
    assert source(client).collect(BEFORE) == []
    assert not any("id" in c for c in client.calls)


def test_finished_fixture_processed_once():
    client = FakeClient(by_id={"1": fixture()})
    meta = {}
    stories = source(client, meta).collect(AFTER)
    assert {s.player_name for s in stories} == {"Silva", "de Boer"}
    assert source(client, meta).collect(AFTER + (AFTER - BEFORE)) == []
    assert sum("id" in c for c in client.calls) == 1


def test_unfinished_fixture_retried_then_given_up():
    client = FakeClient(by_id={"1": fixture(status="2H")})
    meta = {}
    for _ in range(5):
        source(client, meta).collect(AFTER)
    assert sum("id" in c for c in client.calls) == 4 and meta["fixtures"]["1"]["done"]


def test_cancelled_fixture_closed():
    client = FakeClient(by_id={"1": fixture(status="PST")})
    meta = {}
    source(client, meta).collect(AFTER)
    assert meta["fixtures"]["1"]["done"]


def test_api_error_on_schedule_not_repeated_same_day():
    client = FakeClient(error=ApiFootballError("plan has no access to this season"))
    meta = {}
    source(client, meta).collect(AFTER)
    source(client, meta).collect(AFTER)
    assert len(client.calls) == 1


def test_budget_stops_requests_and_resets_next_day():
    meta = {}
    budget = RequestBudget(meta, 2, date(2026, 12, 9))
    budget.consume(None)
    budget.consume(None)
    assert not budget.available()
    assert RequestBudget(meta, 2, date(2026, 12, 9)).used == 2
    assert RequestBudget(meta, 2, date(2026, 12, 10)).available()


def test_budget_respects_server_remaining():
    budget = RequestBudget({}, 90, date(2026, 12, 9))
    budget.consume(0)
    assert not budget.available()


def test_collect_survives_budget_exhaustion():
    client = FakeClient(by_id={"1": fixture()}, budget_limit=1)
    assert source(client).collect(AFTER) == []   # o único pedido foi o calendário


@pytest.mark.parametrize(("league", "expected"), [
    ({"name": "Premier League", "country": "England"}, True),
    ({"name": "Premier League", "country": "Egypt"}, False),
    ({"name": "premier league", "country": "england"}, True),
])
def test_tracked_competition_matches_name_and_country(league, expected):
    assert TrackedCompetition("Premier League", "England").matches(league) is expected
