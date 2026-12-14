"""Testes de regressão da execução de 9/12/2026→10/12/2026: esperas da Wikimedia, homónimos, cache de jogadores,
limite de verificações e ritmo da API-Football. Sem rede."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
import requests

from u23scout.analyst import StoryFacts
from u23scout.http import WaitBudget, wikimedia_get
from u23scout.matchstats import (
    ApiFootballClient,
    MatchStatsSource,
    PerformanceRules,
    RateLimited,
    RequestBudget,
    TrackedCompetition,
)
from u23scout.notifier import Notifier
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.players import PlayerCache, PlayerInfo, PlayerLookup, club_matches
from u23scout.sources import NewsItem, make_uid
from u23scout.state import SeenStore

NOW = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)
TODAY = NOW.date()


# ---------- esperas da Wikimedia ----------

class FakeResponse:
    def __init__(self, status: int, headers: dict | None = None, payload: dict | None = None):
        self.status_code = status
        self.headers = headers or {}
        self.payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        return self.payload


class ScriptedSession:
    """Sessão falsa: devolve as respostas pela ordem e conta os pedidos."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        return self.responses.pop(0)


def test_wait_budget_grants_until_exhausted():
    budget = WaitBudget(15)
    assert budget.take(10) == 10
    assert budget.take(10) == 5
    assert budget.take(10) == 0


def test_wikimedia_get_waits_then_succeeds():
    waits = []
    session = ScriptedSession([FakeResponse(429, {"Retry-After": "4"}), FakeResponse(200)])
    assert wikimedia_get(session, "u", budget=WaitBudget(60), sleep=waits.append).status_code == 200
    assert waits == [4.0]


@pytest.mark.parametrize("status", [429, 503])
def test_wikimedia_get_stops_waiting_when_run_budget_is_spent(status):
    """Com o orçamento gasto, falha logo em vez de prender a execução (na de 10/12 foram ~9 minutos)."""
    waits = []
    session = ScriptedSession([FakeResponse(status, {"Retry-After": "60"})] * 4)
    with pytest.raises(requests.HTTPError):
        wikimedia_get(session, "u", budget=WaitBudget(0), sleep=waits.append)
    assert waits == [] and session.calls == 1


def test_wikimedia_get_caps_each_wait():
    waits = []
    session = ScriptedSession([FakeResponse(429, {"Retry-After": "60"}), FakeResponse(200)])
    wikimedia_get(session, "u", max_wait=10, budget=WaitBudget(100), sleep=waits.append)
    assert waits == [10]


# ---------- homónimos (pai/filhos, irmãos) ----------

def snak(value, qualifiers=None):
    claim = {"mainsnak": {"datavalue": {"value": value}}}
    if qualifiers:
        claim["qualifiers"] = qualifiers
    return claim


def footballer(label: str, birth: str, current: list[str] = (), past: list[str] = ()) -> dict:
    """Entidade Wikidata de um futebolista com clubes atuais (sem P582) e anteriores (com P582)."""
    teams = [snak({"id": q}) for q in current] + [snak({"id": q}, {"P582": [{}]}) for q in past]
    return {"labels": {"en": {"value": label}},
            "claims": {"P106": [snak({"id": "Q937857"})], "P569": [snak({"time": birth})], "P54": teams}}


def club(label: str) -> dict:
    return {"labels": {"en": {"value": label}}, "claims": {}}


class EntityLookup(PlayerLookup):
    """PlayerLookup sem rede: todas as entidades num só dicionário; regista os pedidos."""

    def __init__(self, entities, search_ids=(), cache=None):
        super().__init__(session=None, cache=cache, today=TODAY)
        self.entities = entities
        self.search_ids = list(search_ids)
        self.requests = 0

    def _get(self, params):
        self.requests += 1
        return {"entities": {q: self.entities[q] for q in params["ids"].split("|") if q in self.entities}}

    def _wikidata_ids(self, name):
        self.requests += 1
        return self.search_ids

    def _wikipedia_ids(self, query):
        self.requests += 1
        return self.search_ids


# Família com o mesmo apelido: pai (ex-jogador), filho mais velho e filho mais novo, que já jogaram no mesmo clube.
FAMILY = {
    "Q1": footballer("Mark Ashford", "+1976-03-07T00:00:00Z", past=["C3"]),
    "Q2": footballer("Jude Ashford", "+2003-06-29T00:00:00Z", current=["C1"], past=["C2"]),
    "Q3": footballer("Jobe Ashford", "+2005-09-23T00:00:00Z", current=["C2"]),
    "C1": club("Real Madrid CF"), "C2": club("Borussia Dortmund"), "C3": club("Stourbridge F.C."),
}
# Outro domínio: irmãos com o mesmo apelido em clubes diferentes, e o pai.
BROTHERS = {
    "Q4": footballer("Lucas Hernández", "+1996-02-14T00:00:00Z", current=["C4"]),
    "Q5": footballer("Theo Hernández", "+1997-10-06T00:00:00Z", current=["C5"], past=["C6"]),
    "Q6": footballer("Jean-François Hernández", "+1969-04-23T00:00:00Z", past=["C6"]),
    "C4": club("Paris Saint-Germain F.C."), "C5": club("Al-Hilal SFC"), "C6": club("Atlético Madrid"),
}


@pytest.mark.parametrize(("entities", "ids", "name", "club_name", "expected"), [
    (FAMILY, ["Q1", "Q2", "Q3"], "Ashford", "Real Madrid", "Q2"),     # o pai vem primeiro na pesquisa (caso real)
    (FAMILY, ["Q1", "Q2", "Q3"], "Ashford", "Dortmund", "Q3"),        # os dois filhos passaram lá: conta o atual
    (FAMILY, ["Q1", "Q2", "Q3"], "Ashford", None, None),              # só o apelido: ambíguo
    (FAMILY, ["Q1", "Q2", "Q3"], "Ashford", "Benfica", None),         # clube não desempata: ambíguo
    (BROTHERS, ["Q6", "Q4", "Q5"], "Hernández", "Al-Hilal", "Q5"),
    (BROTHERS, ["Q6", "Q4", "Q5"], "Hernandez", "Paris Saint-Germain", "Q4"),
    (BROTHERS, ["Q6", "Q5"], "Hernández", "Atlético Madrid", None),   # dois só com passagem antiga: ambíguo
    (BROTHERS, ["Q6", "Q4", "Q5"], "Theo Hernández", None, "Q5"),     # nome completo: um só candidato
    (FAMILY, ["Q2"], "Ashford", None, "Q2"),                          # um só futebolista: aceita
])
def test_namesakes_resolved_by_club_or_left_unconfirmed(entities, ids, name, club_name, expected):
    info = EntityLookup(entities)._by_ids(ids, name, club_name)
    assert (info.qid if info else None) == expected


def test_age_verifier_keeps_young_player_when_namesake_is_ambiguous():
    """Antes: "Bellingham" → o pai (50 anos) → rejeitado. Agora: idade fica por confirmar, sem rejeitar."""
    lookup = EntityLookup(FAMILY, search_ids=["Q1", "Q2", "Q3"])
    s = make_story("Ashford", score=8)
    assert AgeVerifier(lookup, 23).apply(s, TODAY) is True
    assert s.verified_age is None and any("não verificada" in n for n in s.notes)


@pytest.mark.parametrize(("label", "club_name", "expected"), [
    ("Real Madrid CF", "Real Madrid", True),
    ("Borussia Dortmund", "Dortmund", True),
    ("Inter Miami CF", "Internazionale", False),
    ("Sporting CP", "sporting", True),
    ("Atlético Madrid", "Atletico Madrid", True),
    ("Real Madrid CF", "Real Betis", False),
    (None, "Benfica", False),
    ("AC Milan", "AC", False),                      # demasiado curto
])
def test_club_matches(label, club_name, expected):
    assert club_matches(label, club_name) is expected


# ---------- cache persistente de jogadores ----------

def test_player_cache_roundtrip_expiry_and_prune():
    store = {}
    cache = PlayerCache(store, ttl_days=30)
    info = PlayerInfo("Q2", "Jude Ashford", date(2003, 6, 29), "https://img", "Q21", "England")
    cache.put("ashford|real madrid", info, date(2026, 11, 1))
    assert cache.get("ashford|real madrid", date(2026, 11, 30)) == info
    assert cache.get("ashford|real madrid", date(2026, 12, 2)) is None
    cache.put("other|", PlayerInfo("Q9", "Other", None, None), date(2026, 12, 1))
    cache.prune(date(2026, 12, 2))
    assert list(store) == ["other|"] and cache.get("other|", date(2026, 12, 2)).birth_date is None


def test_lookup_reuses_cache_between_runs_without_requests():
    store = {}
    first = EntityLookup(FAMILY, search_ids=["Q2"], cache=PlayerCache(store))
    assert first.lookup("Jude Ashford").qid == "Q2" and first.requests > 0
    second = EntityLookup({}, cache=PlayerCache(store))  # outra execução, sem dados de rede
    assert second.lookup("Jude Ashford").qid == "Q2" and second.requests == 0


def test_failed_or_ambiguous_lookups_are_not_cached():
    store = {}
    EntityLookup(FAMILY, search_ids=["Q1", "Q2", "Q3"], cache=PlayerCache(store)).lookup("Ashford")
    assert store == {}


# ---------- só verifica idades até ao limite de notificações ----------

def make_story(name: str, score: int, link: str = "https://ex.com/x") -> StoryFacts:
    item = NewsItem(make_uid(link), f"{name} story", link, "summary", "Src", NOW)
    return StoryFacts(item=item, player_name=name, category="performance", facts=["2 goals"], stats=[], score=score)


class CountingLookup:
    def __init__(self, age_by_name: dict[str, int]):
        self.age_by_name = age_by_name
        self.names: list[str] = []

    def lookup(self, name, club=None):
        self.names.append(name)
        return PlayerInfo("Q", name, date(2026 - self.age_by_name[name], 1, 1), None)


class Collect:
    def collect(self, max_age_hours, now):
        return []


class Recorder(Notifier):
    def __init__(self):
        self.sent = []

    def send(self, notification):
        self.sent.append(notification)
        return True


class Copy:
    def write(self, story):
        from u23scout.copywriter import CopyResult
        return CopyResult(f"COPY {story.player_name}")


class Media:
    def build(self, story):
        return []


class StaticMatches:
    def __init__(self, stories):
        self.stories = stories
        self.deferred = []

    def collect(self, now):
        return self.stories

    def defer(self, stories):
        self.deferred += stories


@pytest.mark.parametrize(("ages", "limit", "expected_lookups"), [
    ({"Ana": 19, "Bo": 20, "Cy": 21, "Di": 22, "Ed": 20}, 2, ["Ana", "Bo"]),
    ({"Ana": 30, "Bo": 20, "Cy": 31, "Di": 22, "Ed": 20}, 2, ["Ana", "Bo", "Cy", "Di"]),  # rejeitados não contam
])
def test_pipeline_stops_verifying_once_enough_stories(tmp_path, ages, limit, expected_lookups):
    stories = [make_story(n, score=10 - i, link=f"https://ex.com/{n}") for i, n in enumerate(ages)]
    lookup = CountingLookup(ages)
    rec = Recorder()
    p = ScoutPipeline(Collect(), None, None, AgeVerifier(lookup, 23), Copy(), Media(), rec,
                      SeenStore(tmp_path / "s.json"), max_item_age_hours=12, min_score=6,
                      max_notifications=limit, match_source=StaticMatches(stories), match_min_score=6)
    assert p.run(NOW) == limit
    assert lookup.names == expected_lookups


# ---------- ritmo da API-Football ----------

class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.waits: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(round(seconds, 2))
        self.now += seconds


class ApiSession:
    def __init__(self, statuses):
        self.statuses = list(statuses)

    def get(self, *args, **kwargs):
        return FakeResponse(self.statuses.pop(0), payload={"response": [{"ok": 1}]})


def client(statuses, clock=None, interval=6.5):
    clock = clock or FakeClock()
    return ApiFootballClient("k", ApiSession(statuses), RequestBudget({}, 90, TODAY), interval,
                             clock=clock, sleep=clock.sleep), clock


def test_api_football_requests_are_spaced():
    api, clock = client([200, 200, 200])
    api.get("/fixtures", {"id": 1})
    clock.now += 2.0  # 2 s de trabalho entre pedidos
    api.get("/fixtures", {"id": 2})
    api.get("/fixtures", {"id": 3})
    assert clock.waits == [4.5, 6.5]


def test_api_football_429_raises_rate_limited():
    api, _ = client([429])
    with pytest.raises(RateLimited):
        api.get("/fixtures", {"id": 1})


class RateLimitedClient:
    """Cliente falso: calendário com dois jogos; o primeiro pedido de jogo leva 429."""

    def __init__(self, fail_first: bool):
        self.fail_first = fail_first
        self.calls = []
        self.budget = RequestBudget({}, 90, TODAY)

    def get(self, path, params):
        self.calls.append(params)
        if "date" in params:
            return [{"fixture": {"id": i, "date": "2026-12-09T20:00:00+00:00", "status": {"short": "NS"}},
                     "league": {"name": "Serie A", "country": "Italy"},
                     "teams": {"home": {"name": "A"}, "away": {"name": "B"}}} for i in (1, 2)]
        if self.fail_first:
            self.fail_first = False
            raise RateLimited("429")
        return [{"fixture": {"id": params["id"], "status": {"short": "1H"}}}]


def test_rate_limited_fixture_keeps_its_attempts_and_rest_waits_for_next_run():
    meta: dict = {}
    api = RateLimitedClient(fail_first=True)
    src = MatchStatsSource(api, meta, [TrackedCompetition("Serie A", "Italy")], PerformanceRules(30, 7.5, 2),
                           check_after_minutes=115, max_attempts=4)
    assert src.collect(datetime(2026, 12, 9, 22, 30, tzinfo=UTC)) == []
    assert [c.get("id") for c in api.calls] == [None, "1"]             # parou no 429: o jogo 2 nem foi pedido
    assert all(fx["attempts"] == 0 and not fx["done"] for fx in meta["fixtures"].values())
    src.collect(datetime(2026, 12, 9, 22, 40, tzinfo=UTC))             # execução seguinte: retoma os dois
    assert [c.get("id") for c in api.calls][2:] == ["1", "2"]


# ---------- parâmetros do LLM conforme o tipo de modelo ----------

class FakeCompletions:
    def __init__(self):
        self.kwargs: list[dict] = []

    def create(self, **kwargs):
        self.kwargs.append(kwargs)
        message = type("M", (), {"content": '{"ok": true}'})()
        return type("R", (), {"choices": [type("C", (), {"message": message})()]})()


def fake_openai():
    completions = FakeCompletions()
    return type("O", (), {"chat": type("Ch", (), {"completions": completions})()})(), completions


@pytest.mark.parametrize(("effort", "expected", "absent"), [
    ("xhigh", {"reasoning_effort": "xhigh"}, "temperature"),   # gpt-6-luna recusa temperature != 1
    ("low", {"reasoning_effort": "low"}, "temperature"),
    (None, {"temperature": 0.7}, "reasoning_effort"),           # modelos sem raciocínio (ex.: gpt-4o-mini)
])
def test_llm_sends_reasoning_effort_or_temperature(effort, expected, absent):
    from u23scout.llm import LLMClient
    openai_client, completions = fake_openai()
    llm = LLMClient("k", "m", reasoning_effort=effort, client=openai_client)
    assert llm.json("sys", "user", temperature=0.7) == {"ok": True}
    sent = completions.kwargs[0]
    assert all(sent[k] == v for k, v in expected.items()) and absent not in sent
