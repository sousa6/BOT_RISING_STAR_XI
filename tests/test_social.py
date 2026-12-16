"""Testes das fontes de redes sociais (Reddit e Bluesky) e do seu percurso no pipeline. Sem rede."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import requests

from u23scout.article import Article
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.social import BlueskySource, RedditAuth, RedditSource, readable_article
from u23scout.sources import NewsCollector, NewsItem, make_uid
from u23scout.state import SeenStore

NOW = datetime(2026, 12, 10, 16, 0, tzinfo=UTC)


@pytest.mark.parametrize(("url", "expected"), [
    ("https://www.bbc.co.uk/sport/football/123", "https://www.bbc.co.uk/sport/football/123"),
    ("https://x.com/FabrizioRomano/status/1", None),
    ("https://mobile.twitter.com/a/status/1", None),
    ("https://www.youtube.com/watch?v=1", None),
    ("https://i.redd.it/abc.jpeg", None),
    ("https://v.redd.it/abc", None),
    ("https://cdn.site.com/photo.PNG", None),
    ("https://bsky.app/profile/a/post/1", None),
    (None, None),
    ("ftp://site/file", None),
])
def test_readable_article(url, expected):
    assert readable_article(url) == expected


# ---------- Reddit ----------

def reddit_post(**over) -> dict:
    post = {"title": "[Opta] Kid (17) is the youngest player to score twice in the UCL", "permalink": "/r/soccer/c/1/",
            "url": "https://x.com/OptaJoe/status/1", "is_self": False, "selftext": "", "created_utc": 1765382400,
            "subreddit": "soccer"}
    post.update(over)
    return post


def test_reddit_tweet_link_uses_title_as_text_and_skips_reading():
    item = RedditSource(None, "soccer").parse(reddit_post())
    assert item.link == "https://www.reddit.com/r/soccer/c/1/" and item.uid == make_uid(item.link)
    assert item.body.startswith("[Opta] Kid (17)") and item.article_url is None and item.page_to_read is None
    assert item.source == "Reddit r/soccer" and item.published == datetime(2025, 12, 10, 16, 0, tzinfo=UTC)


def test_reddit_article_link_is_read():
    item = RedditSource(None, "soccer").parse(reddit_post(url="https://www.marca.com/futbol/x.html"))
    assert item.page_to_read == "https://www.marca.com/futbol/x.html"


def test_reddit_self_post_keeps_text_and_image_post_keeps_image():
    text = RedditSource(None, "soccer").parse(reddit_post(is_self=True, url="https://www.reddit.com/r/soccer/c/1/",
                                                           selftext="Full stats thread"))
    assert text.body.endswith("Full stats thread") and text.summary == "Full stats thread" and text.page_to_read is None
    image = RedditSource(None, "soccer").parse(reddit_post(url="https://i.redd.it/card.jpg"))
    assert image.image_url == "https://i.redd.it/card.jpg" and image.page_to_read is None
    preview = RedditSource(None, "soccer").parse(reddit_post(
        preview={"images": [{"source": {"url": "https://preview.redd.it/p.jpg?a=1&b=2"}}]}))
    assert preview.image_url == "https://preview.redd.it/p.jpg?a=1&b=2"


@pytest.mark.parametrize("flag", [{"over_18": True}, {"stickied": True}, {"removed_by_category": "moderator"},
                                  {"title": ""}, {"permalink": None}])
def test_reddit_skips_unusable_posts(flag):
    assert RedditSource(None, "soccer").parse(reddit_post(**flag)) is None


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


class RedditSession:
    def __init__(self, token_status=200, token_payload=None):
        self.posts = []
        self.gets = []
        self.token_status = token_status
        self.token_payload = token_payload or {"access_token": "T", "expires_in": 3600}

    def post(self, url, **kwargs):
        self.posts.append(kwargs)
        return FakeResponse(self.token_payload, self.token_status)

    def get(self, url, params=None, headers=None, **kwargs):
        self.gets.append((url, params, headers))
        return FakeResponse({"data": {"children": [{"data": reddit_post()}, {"data": reddit_post(over_18=True)}]}})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_reddit_token_shared_and_renewed_when_expired():
    clock = Clock()
    auth = RedditAuth("id", "secret", "ua", clock=clock)
    session = RedditSession()
    newest, search = RedditSource(auth, "soccer"), RedditSource(auth, "soccer", "wonderkid")
    assert len(newest.fetch(session)) == 1 and len(search.fetch(session)) == 1
    assert len(session.posts) == 1 and session.posts[0]["auth"] == ("id", "secret")
    url, params, headers = session.gets[1]
    assert url.endswith("/r/soccer/search") and params["q"] == "wonderkid" and params["restrict_sr"] == 1
    assert headers["Authorization"] == "bearer T" and headers["User-Agent"] == "ua"
    assert session.gets[0][0].endswith("/r/soccer/new")
    clock.now = 3600.0  # expirou
    newest.fetch(session)
    assert len(session.posts) == 2


@pytest.mark.parametrize(("status", "payload"), [(401, {}), (200, {"error": "invalid_grant"})])
def test_reddit_bad_credentials_give_no_items_without_crashing(status, payload):
    auth = RedditAuth("id", "bad", "ua")
    assert RedditSource(auth, "soccer").fetch(RedditSession(status, payload)) == []


# ---------- Bluesky ----------

def bsky_post(text="Will Wright hits ten in Porto double\n\nWill Wright scored twice for Liverpool U19s.", embed=None,
              facets=None) -> dict:
    record = {"text": text, "createdAt": "2026-12-10T14:08:03.694Z"}
    if facets:
        record["facets"] = facets
    post = {"uri": "at://did:plc:x/app.bsky.feed.post/3abc", "author": {"handle": "spot.bsky.social"},
            "record": record}
    if embed:
        post["embed"] = embed
    return post


def test_bluesky_text_post():
    item = BlueskySource.parse(bsky_post())
    assert item.title == "Will Wright hits ten in Porto double"
    assert item.link == "https://bsky.app/profile/spot.bsky.social/post/3abc"
    assert item.source == "Bluesky @spot.bsky.social" and item.page_to_read is None
    assert item.published == datetime(2026, 12, 10, 14, 8, 3, 694000, tzinfo=UTC)
    assert "scored twice" in item.body


def test_bluesky_external_link_is_read_and_card_text_kept():
    embed = {"$type": "app.bsky.embed.external#view",
             "external": {"uri": "https://football.london/news/1", "title": "Ginola on the kid",
                          "description": "Spurs academy", "thumb": "https://cdn.bsky.app/t.jpg"}}
    item = BlueskySource.parse(bsky_post(text="Great read", embed=embed))
    assert item.page_to_read == "https://football.london/news/1"
    assert item.body == "Great read\n\nGinola on the kid\n\nSpurs academy"
    assert item.image_url == "https://cdn.bsky.app/t.jpg"


def test_bluesky_images_media_and_facet_links():
    images = {"$type": "app.bsky.embed.recordWithMedia#view",
              "media": {"images": [{"fullsize": "https://cdn.bsky.app/full.jpg"}]}}
    item = BlueskySource.parse(bsky_post(embed=images))
    assert item.image_url == "https://cdn.bsky.app/full.jpg"
    facets = [{"features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://www.record.pt/a"}]}]
    assert BlueskySource.parse(bsky_post(facets=facets)).page_to_read == "https://www.record.pt/a"


@pytest.mark.parametrize("post", [bsky_post(text=""), {**bsky_post(), "author": {}}, {**bsky_post(), "uri": ""}])
def test_bluesky_skips_posts_without_text_or_author(post):
    assert BlueskySource.parse(post) is None


def test_bluesky_long_first_line_is_shortened():
    assert len(BlueskySource.parse(bsky_post(text="x" * 400)).title) == 200


class BskySession:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def get(self, url, params=None, **kwargs):
        self.calls.append((url, params))
        if self.fail:
            raise requests.ConnectionError("down")
        if url.endswith("searchPosts"):
            return FakeResponse({"posts": [bsky_post(), bsky_post(text="")]})
        return FakeResponse({"feed": [{"post": bsky_post()}]})


def test_bluesky_search_and_account_requests():
    session = BskySession()
    assert len(BlueskySource(query='"Youth League"', language="en").fetch(session)) == 1
    assert len(BlueskySource(actor="spot.bsky.social").fetch(session)) == 1
    (u1, p1), (u2, p2) = session.calls
    assert u1.endswith("searchPosts") and p1["q"] == '"Youth League"' and p1["lang"] == "en" and p1["sort"] == "latest"
    assert u2.endswith("getAuthorFeed") and p2["actor"] == "spot.bsky.social"


def test_bluesky_failure_gives_no_items():
    assert BlueskySource(query="x").fetch(BskySession(fail=True)) == []


@pytest.mark.parametrize("kwargs", [{}, {"query": "a", "actor": "b"}])
def test_bluesky_needs_exactly_one_of_query_or_actor(kwargs):
    with pytest.raises(ValueError):
        BlueskySource(**kwargs)


def test_collector_mixes_feeds_and_social_sources():
    class Static:
        name = "static"

        def __init__(self, items):
            self.items = items

        def fetch(self, session):
            return self.items

    news = NewsItem(make_uid("https://n/1"), "Kid scores twice", "https://n/1", "s", "Paper", NOW)
    post = BlueskySource.parse(bsky_post())
    items = NewsCollector([Static([news]), Static([post])], None).collect(48, NOW)
    assert {i.source for i in items} == {"Paper", "Bluesky @spot.bsky.social"}


# ---------- percurso no pipeline ----------

class RecordingFetcher:
    def __init__(self):
        self.urls = []

    def fetch(self, url):
        self.urls.append(url)
        return Article(text="ARTICLE TEXT", image_url=None)


class RecordingAnalyst:
    def __init__(self):
        self.calls = []

    def prefilter(self, items):
        return items

    def extract(self, item, text, image_url, now=None):
        self.calls.append((item.source, text, image_url))
        return None


class Items:
    def __init__(self, items):
        self.items = items

    def collect(self, hours, now):
        return self.items


@pytest.mark.parametrize(("item", "fetched", "text", "image"), [
    # publicação sem artigo: o texto é a notícia e nada é aberto
    (BlueskySource.parse(bsky_post()), [], "Will Wright hits ten", None),
    # publicação com artigo: texto da publicação + artigo; a imagem da publicação serve de alternativa
    (RedditSource(None, "soccer").parse(reddit_post(url="https://www.marca.com/a.html",
                                                    preview={"images": [{"source": {"url": "https://p/i.jpg"}}]})),
     ["https://www.marca.com/a.html"], "[Opta] Kid (17)", "https://p/i.jpg"),
    # notícia de feed: igual a antes (lê o link)
    (NewsItem(make_uid("https://n/1"), "T", "https://n/1", "s", "Paper", NOW), ["https://n/1"], "ARTICLE TEXT", None),
])
def test_pipeline_reads_post_text_and_only_shared_articles(tmp_path, item, fetched, text, image):
    fetcher, analyst = RecordingFetcher(), RecordingAnalyst()
    p = ScoutPipeline(Items([item]), analyst, fetcher, AgeVerifier(None, 23), None, None, None,
                      SeenStore(tmp_path / "s.json"), max_item_age_hours=48, min_score=6, max_notifications=5)
    assert p.run(NOW) == 0
    assert fetcher.urls == fetched
    (_, sent_text, sent_image), = analyst.calls
    assert sent_text.startswith(text) and sent_image == image
    if fetched and item.body:
        assert sent_text.endswith("ARTICLE TEXT")


def test_data_company_account_credits_its_own_posts_only():
    class Session:
        def get(self, url, params=None, **kwargs):
            other = {**bsky_post(), "uri": "at://did:plc:y/app.bsky.feed.post/9",
                     "author": {"handle": "fan.bsky.social"}}
            return FakeResponse({"feed": [{"post": bsky_post()}, {"post": other}]})

    items = BlueskySource(actor="spot.bsky.social", credit="Spot Data").fetch(Session())
    assert [i.credit for i in items] == ["Spot Data", None]
    assert [i.credit for i in BlueskySource(actor="spot.bsky.social").fetch(Session())] == [None, None]


def test_account_credit_comes_from_the_config():
    from u23scout.config import SocialConfig

    cfg = SocialConfig.from_dict({"bluesky": {"accounts": ["a.bsky.social", {"account": "b.bsky.social",
                                                                              "credit": "B Data"}]}})
    assert cfg.bluesky_accounts == (("a.bsky.social", None), ("b.bsky.social", "B Data"))
