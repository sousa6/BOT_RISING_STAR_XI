"""Testes da cobertura de notícias: pesquisas do Google News por edição, rotação, espaçamento e limite de extrações.

Regressão de 10/12/2026: só havia pesquisas em inglês (edição do Reino Unido) e nenhuma de torneios de formação;
o Mundial Sub-17 quase não chegava (3 notícias em 24h contra ~90 por pesquisa em cada língua).
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from u23scout.config import news_searches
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


def test_news_searches_new_and_legacy_config():
    raw = {"searches": [{"query": "Mondiale U17", "editions": ["it-IT"]},
                        {"query": "Mundial Sub-17", "editions": ["pt-PT", "es-ES"]}]}
    assert news_searches(raw) == [("Mondiale U17", "it-IT"), ("Mundial Sub-17", "pt-PT"),
                                         ("Mundial Sub-17", "es-ES")]
    legacy = {"language": "en-GB", "queries": ["wonderkid", "youngest"]}
    assert news_searches(legacy) == [("wonderkid", "en-GB"), ("youngest", "en-GB")]
    assert news_searches({"searches": [{"query": "x"}]}) == [("x", "en-GB")]  # sem edições: a por omissão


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


def test_news_searches_share_the_throttle():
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


# ---------- Bing News (link real) e Google News (link que não abre) ----------

BING_RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:News="https://www.bing.com/news/search?q=&amp;format=RSS">
<channel><title>Bing</title>
<item><title>Espa\xc3\xb1a tumba a Senegal en la tanda de penaltis</title>
<link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;aid=&amp;tid=1&amp;url=https%3a%2f%2fwww.cope.es%2fdeportes%2fa.html&amp;c=1</link>
<description>Guille Ponce par\xc3\xb3 dos penaltis</description><News:Source>COPE</News:Source>
<pubDate>Thu, 10 Dec 2026 07:10:00 GMT</pubDate></item>
<item><title>Direct link</title><link>https://www.marca.com/futbol/b.html</link>
<pubDate>Thu, 10 Dec 2026 08:00:00 GMT</pubDate></item>
</channel></rss>"""

GOOGLE_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>G</title>
<item><title>Espa\xc3\xb1a tiene un \xc3\xa1ngel - Diario AS</title><link>https://news.google.com/rss/articles/CBMi1?oc=5</link>
<description>Espa\xc3\xb1a tiene un \xc3\xa1ngel Diario AS</description>
<pubDate>Thu, 10 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_bing_items_point_to_the_real_article():
    from u23scout.sources import BingNewsSource
    a, b = BingNewsSource('"Mundial Sub-17"', "es-ES").parse(BING_RSS)
    assert a.link == "https://www.cope.es/deportes/a.html" and a.page_to_read == a.link and a.uid == make_uid(a.link)
    assert b.link == "https://www.marca.com/futbol/b.html"
    assert a.source == "COPE" and b.source.startswith("Bing News")  # jornal original; sem ele, a pesquisa
    url = BingNewsSource('"Mundial Sub-17"', "es-ES").url
    assert "mkt=es-ES" in url and "setlang=es" in url and "format=rss" in url and "sortbydate" in url


def test_google_items_are_not_opened():
    item, = GoogleNewsSource.for_edition("q", "es-ES").parse(GOOGLE_RSS)
    assert item.page_to_read is None and item.link.startswith("https://news.google.com/")


class RedirectSession:
    def __init__(self, final_url):
        self.final_url = final_url

    def get(self, url, **kwargs):
        response = type("R", (), {})()
        response.url, response.text = self.final_url, "<html><p>" + "Before you continue to Google " * 10 + "</p>" \
            '<meta property="og:image" content="https://www.gstatic.com/logo.png"></html>'
        response.raise_for_status = lambda: None
        return response


@pytest.mark.parametrize(("final", "readable"), [
    ("https://consent.google.com/ml?continue=x", False),
    ("https://news.google.com/articles/CBMi", False),
    ("https://www.cope.es/deportes/a.html", True),
])
def test_article_fetcher_ignores_consent_and_aggregator_pages(final, readable):
    from u23scout.article import ArticleFetcher
    article = ArticleFetcher(RedirectSession(final)).fetch("https://news.google.com/rss/articles/x")
    assert bool(article.text) is readable and bool(article.image_url) is readable


def test_search_engines_config():
    from pathlib import Path

    import yaml

    from u23scout.config import load_settings
    cfg = yaml.safe_load(Path("config.yaml").read_text())
    assert cfg["news_search"]["engines"][0] == "bing"
    settings = load_settings("config.yaml")
    assert settings.news_engines == ["bing", "google"] and len(settings.news_searches) >= 20


def test_bing_comes_first_so_its_readable_copy_wins_duplicates():
    from u23scout.config import load_settings
    from u23scout.main import build_news_searches
    settings = load_settings("config.yaml")
    picked = build_news_searches(settings, {})
    assert picked[0].name.startswith("Bing News") and picked[1].name.startswith("Google News")
