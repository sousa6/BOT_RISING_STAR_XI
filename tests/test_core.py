"""Testes unitários das peças sem rede: fontes, estado, idades, estilo, verificação e pipeline."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from u23scout.analyst import StoryFacts
from u23scout.article import ArticleFetcher
from u23scout.copywriter import StyleProfile
from u23scout.notifier import Notification, Notifier
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.players import PlayerInfo, PlayerLookup, age_on, parse_wikidata_time
from u23scout.sources import FeedSource, NewsCollector, NewsItem, make_uid, normalize_title
from u23scout.state import SeenStore, same_story, story_key

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>Teen star scores twice</title><link>https://ex.com/a</link>
<description>&lt;p&gt;The &lt;b&gt;19-year-old&lt;/b&gt; netted&lt;/p&gt;</description>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Old story</title><link>https://ex.com/b</link><pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Teen star scores twice - Other Paper</title><link>https://ex.com/c</link>
<pubDate>Wed, 09 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""


def item(title="Teen star scores", link="https://ex.com/a") -> NewsItem:
    return NewsItem(make_uid(link), title, link, "summary", "Src", NOW)


class StaticSource(FeedSource):
    def __init__(self, content: bytes) -> None:
        super().__init__("Static", "x")
        self.content = content

    def fetch(self, session):
        return self.parse(self.content)


def test_feed_parse_strips_html_and_dates():
    items = StaticSource(RSS).fetch(None)
    assert items[0].summary == "The 19-year-old netted"
    assert items[0].published == datetime(2026, 12, 9, 10, tzinfo=UTC)


def test_collector_filters_old_and_duplicate_titles():
    result = NewsCollector([StaticSource(RSS)], session=None).collect(max_age_hours=12, now=NOW)
    assert [i.link for i in result] == ["https://ex.com/a"]


def test_normalize_title_removes_google_suffix():
    assert normalize_title("Yamal shines! - Marca") == normalize_title("Yamal shines")


@pytest.mark.parametrize(("birth", "expected"), [(date(2003, 12, 9), 23), (date(2003, 12, 10), 22)])
def test_age_on_birthday_boundary(birth, expected):
    assert age_on(birth, date(2026, 12, 9)) == expected


def test_parse_wikidata_time():
    assert parse_wikidata_time("+2007-07-13T00:00:00Z") == date(2007, 7, 13)
    assert parse_wikidata_time("+2007-00-00T00:00:00Z") is None


def _entity(occupation: str, birth: str, image: str | None = None) -> dict:
    snak = lambda v: {"mainsnak": {"datavalue": {"value": v}}}  # noqa: E731
    claims = {"P106": [snak({"id": occupation})], "P569": [snak({"time": birth})]}
    if image:
        claims["P18"] = [snak(image)]
    return {"claims": claims, "labels": {"en": {"value": "Player"}}}


def test_parse_entity_only_footballers_with_commons_image():
    info = PlayerLookup.parse_entity("Q1", _entity("Q937857", "+2007-07-13T00:00:00Z", "A B.jpg"))
    assert info.birth_date == date(2007, 7, 13)
    assert info.image_url.endswith("Special:FilePath/A_B.jpg?width=1080")
    assert PlayerLookup.parse_entity("Q2", _entity("Q33999", "+2007-07-13T00:00:00Z")) is None


def test_seen_store_roundtrip_and_prune(tmp_path):
    path = tmp_path / "s.json"
    store = SeenStore(path, retention_days=7)
    store.add_item("old", datetime(2026, 11, 1, tzinfo=UTC))
    store.add_item("new", NOW)
    store.add_story(story_key("Lamine Yamal", NOW), NOW)
    store.save(NOW)
    again = SeenStore(path)
    assert again.has_item("new") and not again.has_item("old")
    assert again.has_story("yamal:2026-12-09")


def test_style_profile_splits_tweets_and_skips_comments(tmp_path):
    (tmp_path / "tweets.txt").write_text("# comment\n🚨 One\nline2\n---\nTwo\n", encoding="utf-8")
    style = StyleProfile.load(tmp_path)
    assert style.examples == ["🚨 One\nline2", "Two"]
    assert style.guide == ""


def test_article_parse_og_image_relative():
    html = '<meta property="og:image" content="/img/p.jpg"><p>' + "x" * 50 + "</p><p>short</p>"
    art = ArticleFetcher(None).parse(html, "https://news.ex.com/a/b")
    assert art.image_url == "https://news.ex.com/img/p.jpg"
    assert art.text == "x" * 50


class FakeLookup:
    def __init__(self, info):
        self.info = info

    def lookup(self, name, club=None):
        return self.info


def story(age_in_text=None, score=8, name="Kid", category="performance", link="https://ex.com/a") -> StoryFacts:
    return StoryFacts(item=item(link=link), player_name=name, category=category, facts=["2 goals"],
                      stats=[], score=score, age_in_text=age_in_text)


@pytest.mark.parametrize(
    ("birth", "age_in_text", "accepted", "verified"),
    [
        (date(2007, 1, 1), None, True, 19),     # Wikidata confirma
        (date(1995, 1, 1), None, False, None),  # Wikidata diz 31: rejeita
        (date(1995, 1, 1), 18, True, None),     # conflito (homónimo): confia no texto
        (None, 25, False, None),                # sem Wikidata, texto diz 25
        (None, None, True, None),               # nada se sabe: segue com aviso
    ],
)
def test_age_verifier(birth, age_in_text, accepted, verified):
    info = PlayerInfo("Q1", "Kid", birth, None) if birth else None
    s = story(age_in_text=age_in_text)
    assert AgeVerifier(FakeLookup(info), 23).apply(s, date(2026, 12, 9)) is accepted
    assert s.verified_age == verified


# ---------- pipeline com dobles ----------

class FakeCollector:
    def __init__(self, items):
        self.items = items

    def collect(self, hours, now):
        return self.items


class FakeAnalyst:
    def __init__(self, stories):
        self.stories = stories
        self.prefiltered = []

    def prefilter(self, items):
        self.prefiltered = items
        return [i for i in items if i.link in self.stories]

    def extract(self, it, text, image, now=None):
        found = self.stories[it.link]
        found.image_url = image
        return found


class FakeFetcher:
    def fetch(self, url):
        from u23scout.article import Article
        return Article("", "https://img/a.jpg")


class FakeMedia:
    def build(self, story):
        return [story.image_url.encode()] if story.image_url else []


class FakeCopy:
    def write(self, s):
        from u23scout.copywriter import CopyResult
        return CopyResult(f"COPY {s.player_name}")


class Recorder(Notifier):
    def __init__(self):
        self.sent: list[Notification] = []

    def send(self, n):
        self.sent.append(n)
        return True


def build(tmp_path, items, stories):
    rec = Recorder()
    p = ScoutPipeline(FakeCollector(items), FakeAnalyst(stories), FakeFetcher(),
                      AgeVerifier(FakeLookup(PlayerInfo("Q", "K", date(2007, 1, 1), "https://wiki/k.jpg")), 23),
                      FakeCopy(), FakeMedia(), rec, SeenStore(tmp_path / "s.json"), max_item_age_hours=12,
                      min_score=6, max_notifications=5)
    return p, rec


def test_pipeline_dedups_same_story_and_keeps_best(tmp_path):
    a, b, c = item(link="https://ex.com/a"), item(link="https://ex.com/b"), item(link="https://ex.com/c")
    stories = {a.link: story(score=7, link=a.link), b.link: story(score=9, link=b.link),
               c.link: story(score=3, name="Low", link=c.link)}
    p, rec = build(tmp_path, [a, b, c], stories)
    assert p.run(NOW) == 1
    assert rec.sent[0].copy == "COPY Kid" and "9/10" in rec.sent[0].details
    assert rec.sent[0].photos == [b"https://img/a.jpg"]
    # segunda execução: nada é repetido
    p2, rec2 = build(tmp_path, [a, b, c], stories)
    assert p2.run(NOW) == 0 and rec2.sent == []


class ScriptedLookup(PlayerLookup):
    """PlayerLookup sem rede: regista a ordem das pesquisas."""

    def __init__(self):
        super().__init__(session=None)
        self.calls = []

    def _wikidata_ids(self, name):
        self.calls.append(("name", name))
        return []

    def _wikipedia_ids(self, query):
        self.calls.append(("club", query))
        return []


@pytest.mark.parametrize(("name", "club", "expected"), [
    ("Schjelderup", "Benfica", ["club", "name"]),         # com clube: clube primeiro
    ("Will Wright", "Salford City", ["club", "name"]),     # nome comum: clube evita homónimos
    ("Trey Nyoni", None, ["name"]),                        # sem clube: só nome
])
def test_player_lookup_search_order(name, club, expected):
    lookup = ScriptedLookup()
    assert lookup.lookup(name, club) is None
    assert [kind for kind, _ in lookup.calls] == expected


@pytest.mark.parametrize(("a", "b"), [
    ("Suleiman", "Mubarak Suleiman"),
    ("Nicolò Tresoldi", "Tresoldi"),
    ("Iñigo Pérez", "PEREZ"),
])
def test_story_key_ignores_name_variants(a, b):
    assert same_story(story_key(a, NOW), story_key(b, NOW))


@pytest.mark.parametrize(("a", "b"), [
    ("Diego Gómez", "Eloi Gómez"),          # dois jogadores com o mesmo apelido no mesmo dia
    ("Jobe Bellingham", "Jude Bellingham"),
])
def test_story_key_separates_players_with_same_surname(a, b):
    assert not same_story(story_key(a, NOW), story_key(b, NOW))


def test_story_key_initial_matches_full_first_name():
    assert same_story(story_key("J. Bellingham", NOW), story_key("Jude Bellingham", NOW))


def test_story_key_differs_by_player_and_day():
    assert story_key("Gruda", NOW) != story_key("Nyoni", NOW)
    assert story_key("Gruda", NOW) != story_key("Gruda", NOW.replace(day=10))


def test_pipeline_one_notification_per_player_per_day_across_categories(tmp_path):
    a, b = item(link="https://ex.com/a"), item(link="https://ex.com/b")
    stories = {a.link: story(name="Suleiman", category="record", link=a.link),
               b.link: story(name="Mubarak Suleiman", category="performance", link=b.link)}
    p, rec = build(tmp_path, [a], stories)
    assert p.run(NOW) == 1
    p2, rec2 = build(tmp_path, [b], stories)   # execução seguinte, outra notícia do mesmo feito
    assert p2.run(NOW) == 0


def test_competition_priority_bonus_and_aliases():
    from u23scout.pipeline import CompetitionPriority
    rule = CompetitionPriority([["UEFA Youth League", "Youth League"], ["Liga Portugal", "Primeira Liga"]], 2)
    assert rule.matches("UEFA Youth League") and rule.matches("primeira liga")
    assert not rule.matches("Championship") and not rule.matches(None)
    s = story(score=5)
    s.competition = "UEFA Youth League"
    rule.apply(s)
    assert s.score == 7 and any("prioritária" in n for n in s.notes)
    s.score = 9
    rule.apply(s)
    assert s.score == 10


def test_pipeline_priority_lifts_story_above_threshold(tmp_path):
    from u23scout.pipeline import CompetitionPriority
    a, b = item(link="https://ex.com/a"), item(link="https://ex.com/b")
    youth = story(score=5, name="Youth Kid", link=a.link)
    youth.competition = "UEFA Youth League"
    other = story(score=5, name="Other Kid", link=b.link)
    other.competition = "Championship"
    p, rec = build(tmp_path, [a, b], {a.link: youth, b.link: other})
    p.priority = CompetitionPriority([["Youth League"]], 2)
    assert p.run(NOW) == 1 and "Youth League" in rec.sent[0].details


@pytest.mark.parametrize(("raw", "expected"), [
    ("B. Gruda", "Gruda"), ("J. P. Silva", "Silva"), ("Lamine Yamal", "Lamine Yamal"), ("Ç. Söyüncü", "Söyüncü"),
])
def test_strip_initials(raw, expected):
    from u23scout.players import strip_initials
    assert strip_initials(raw) == expected


def test_verified_age_required_for_match_stats():
    s = story(age_in_text=None)
    s.requires_verified_age = True
    assert AgeVerifier(FakeLookup(None), 23).apply(s, date(2026, 12, 9)) is False
    assert AgeVerifier(FakeLookup(PlayerInfo("Q", "Kid", date(2007, 1, 1), None, nationality="Spain")), 23).apply(
        s, date(2026, 12, 9)) is True
    assert s.nationality == "Spain" and s.full_name == "Kid"


class FakeMatchSource:
    def __init__(self, stories):
        self.stories = stories
        self.deferred = []

    def collect(self, now):
        return self.stories

    def defer(self, stories):
        self.deferred += stories


def test_pipeline_uses_match_threshold_and_sends_stats_first(tmp_path):
    weak, strong = story(score=6, name="Weak Stat"), story(score=8, name="Strong Stat")
    p, rec = build(tmp_path, [], {})
    p.match_source, p.match_min_score = FakeMatchSource([weak, strong]), 7
    assert p.run(NOW) == 1 and rec.sent[0].copy == "COPY Strong Stat"



class EntityLookup(PlayerLookup):
    """PlayerLookup sem rede que devolve entidades pré-definidas."""

    def __init__(self, entities):
        super().__init__(session=None)
        self.entities = entities

    def _get(self, params):
        return {"entities": self.entities}


def test_lookup_requires_matching_surname():
    entities = {"Q1": _entity("Q937857", "+2004-01-01T00:00:00Z"), "Q2": _entity("Q937857", "+2006-01-01T00:00:00Z")}
    entities["Q1"]["labels"]["en"]["value"] = "Teammate Other"
    entities["Q2"]["labels"]["en"]["value"] = "Will Wright"
    lookup = EntityLookup(entities)
    assert lookup._by_ids(["Q1", "Q2"], "Will Wright").qid == "Q2"
    assert lookup._by_ids(["Q1"], "W. Wright") is None
    assert lookup._by_ids(["Q2"], "Iñigo WRIGHT").qid == "Q2"


@pytest.mark.parametrize("value", [None, "null", " None ", "unknown", "N/A"])
def test_llm_null_words_are_empty(value):
    from u23scout.analyst import _text
    assert _text(value) == ""
