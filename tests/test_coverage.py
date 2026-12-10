"""Testes da cobertura de notícias: pesquisas do Google News por edição, rotação, espaçamento e limite de extrações.

Regressão de 10/12/2026: só havia pesquisas em inglês (edição do Reino Unido) e nenhuma de torneios de formação;
o Mundial Sub-17 quase não chegava (3 notícias em 24h contra ~90 por pesquisa em cada língua).
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from u23scout.config import google_news_searches
from u23scout.http import Throttle
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.sources import GoogleNewsSource, NewsItem, RotatingSources, make_uid
from u23scout.state import SeenStore

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


@pytest.mark.parametrize(("edition", "hl", "gl", "ceid"), [
    ("pt-PT", "pt-PT", "PT", "PT:pt"), ("es-ES", "es-ES", "ES", "ES:es"), ("en-US", "en-US", "US", "US:en"),
    ("pt-BR", "pt-BR", "BR", "BR:pt"), ("de-DE", "de-DE", "DE", "DE:de"),
])
def test_google_news_edition_url(edition, hl, gl, ceid):
    source = GoogleNewsSource.for_edition('"Mundial Sub-17"', edition)
    query = parse_qs(urlparse(source.url).query)
    assert query["hl"] == [hl] and query["gl"] == [gl] and query["ceid"] == [ceid]
    assert query["q"] == ['"Mundial Sub-17" when:1d']
    assert edition in source.name


def test_google_news_searches_new_and_legacy_config():
    raw = {"searches": [{"query": "Mondiale U17", "editions": ["it-IT"]},
                        {"query": "Mundial Sub-17", "editions": ["pt-PT", "es-ES"]}]}
    assert google_news_searches(raw) == [("Mondiale U17", "it-IT"), ("Mundial Sub-17", "pt-PT"),
                                         ("Mundial Sub-17", "es-ES")]
    legacy = {"language": "en-GB", "queries": ["wonderkid", "youngest"]}
    assert google_news_searches(legacy) == [("wonderkid", "en-GB"), ("youngest", "en-GB")]
    assert google_news_searches({"searches": [{"query": "x"}]}) == [("x", "en-GB")]  # sem edições: a por omissão


def test_rotation_covers_every_source_across_runs_and_survives_restarts():
    state: dict = {}
    names = [f"s{i}" for i in range(7)]
    runs = [RotatingSources(names, 3, state, "cursor").pick() for _ in range(3)]  # novo objeto, mesmo estado
    assert runs == [["s0", "s1", "s2"], ["s3", "s4", "s5"], ["s6", "s0", "s1"]]
    assert state["cursor"] == 2


@pytest.mark.parametrize(("count", "per_run"), [(3, 10), (0, 5), (4, 4)])
def test_rotation_runs_everything_when_it_fits(count, per_run):
    state: dict = {}
    sources = list(range(count))
    assert RotatingSources(sources, per_run, state, "c").pick() == sources and state == {}


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


def test_throttle_spaces_calls():
    clock = FakeClock()
    throttle = Throttle(2.0, clock, clock.sleep)
    throttle.wait()
    clock.now += 0.5
    throttle.wait()
    throttle.wait()
    assert clock.waits == [1.5, 2.0]


def test_google_news_searches_share_the_throttle():
    clock = FakeClock()
    throttle = Throttle(2.0, clock, clock.sleep)

    class Session:
        def get(self, url, timeout=None):
            raise __import__("requests").ConnectionError("offline")

    for edition in ("pt-PT", "es-ES", "it-IT"):
        assert GoogleNewsSource.for_edition("q", edition, throttle).fetch(Session()) == []
    assert clock.waits == [2.0, 2.0]


# ---------- limite de extrações por execução ----------

def news(n: int) -> NewsItem:
    link = f"https://ex.com/{n}"
    return NewsItem(make_uid(link), f"Title {n}", link, "s", "Paper", NOW)


class Collector:
    def __init__(self, items):
        self.items = items

    def collect(self, hours, now):
        return self.items


class Analyst:
    def __init__(self):
        self.extracted = []

    def prefilter(self, items):
        return items

    def extract(self, item, text, image, now=None):
        self.extracted.append(item.link)
        return None


class Fetcher:
    def fetch(self, url):
        from u23scout.article import Article
        return Article("", None)


def test_extraction_limit_leaves_the_rest_for_the_next_run(tmp_path):
    items = [news(n) for n in range(5)]
    store = SeenStore(tmp_path / "s.json")
    analyst = Analyst()
    p = ScoutPipeline(Collector(items), analyst, Fetcher(), AgeVerifier(None, 23), None, None, None, store,
                      max_item_age_hours=12, min_score=6, max_notifications=5, max_extractions=3)
    p.run(NOW)
    assert analyst.extracted == [f"https://ex.com/{n}" for n in range(3)]
    assert [store.has_item(i.uid) for i in items] == [True, True, True, False, False]
    p.run(NOW)  # próxima execução: as duas que faltavam
    assert analyst.extracted[3:] == ["https://ex.com/3", "https://ex.com/4"]
