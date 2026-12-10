"""Testes do negrito Unicode, dos gráficos, da escolha de imagens, do álbum do Telegram e do redator."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime

import pytest
from PIL import Image

from u23scout.analyst import StoryAnalyst, StoryFacts
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.graphics import CardStat, StatCardRenderer, crest_tile, to_jpeg
from u23scout.media import MediaBuilder
from u23scout.notifier import ConsoleNotifier, Notification, TelegramNotifier
from u23scout.sources import NewsItem
from u23scout.textstyle import bold_age_bracket, render_bold_markers, to_unicode_bold, x_length


def jpeg(size=(800, 600), colour=(200, 30, 30), mode="RGB", fmt="JPEG") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, format=fmt)
    return out.getvalue()


def make_story(category="performance", card=2, related=None, image="https://a/1.jpg", wiki="https://w/2.jpg"):
    item = NewsItem("u", "Title", "https://ex.com", "s", "Src", datetime(2026, 12, 9, tzinfo=UTC))
    return StoryFacts(item=item, player_name="Kid", category=category, facts=[], stats=[], score=8,
                      related_club=related, image_url=image, wikimedia_image=wiki,
                      card_stats=[CardStat(str(n), f"L{n}") for n in range(card)])


# ---------- negrito / tamanho ----------

def test_unicode_bold_keeps_accents_and_symbols():
    assert to_unicode_bold("GRUDA 22") == "𝗚𝗥𝗨𝗗𝗔 𝟮𝟮"
    assert to_unicode_bold("NICOLÒ", "serif") == "𝐍𝐈𝐂𝐎𝐋Ò"


@pytest.mark.parametrize(("style", "expected"), [("sans", "𝗠𝗕𝗔𝗬𝗘 (18)"), ("none", "MBAYE (18)")])
def test_render_bold_markers(style, expected):
    assert render_bold_markers("**MBAYE** (18)", style) == expected


def test_x_length_counts_heavy_chars_double():
    assert x_length("abc") == 3
    assert x_length("𝗔") == 2
    assert x_length("🇫🇷") == 4  # dois indicadores regionais


# ---------- gráficos ----------

def test_stat_card_size_and_validation():
    card = Image.open(io.BytesIO(StatCardRenderer().render(jpeg(), [CardStat("21", "GAMES"),
                                                                   CardStat("83", "MINUTES PER GOAL")])))
    assert card.size == (1080, 1350)
    with pytest.raises(ValueError):
        StatCardRenderer().render(jpeg(), [CardStat("1", "X")])
    with pytest.raises(ValueError):
        StatCardRenderer().render(b"not an image", [CardStat("1", "X"), CardStat("2", "Y")])


def test_crest_tile_is_white_square():
    tile = Image.open(io.BytesIO(crest_tile(jpeg((300, 400), (0, 0, 255, 0), "RGBA", "PNG"))))
    assert tile.size == (1080, 1080)
    assert tile.getpixel((5, 5)) == (255, 255, 255)


def test_to_jpeg_converts_png_and_shrinks():
    out = Image.open(io.BytesIO(to_jpeg(jpeg((4000, 1000), fmt="PNG"), max_side=2000)))
    assert out.format == "JPEG" and out.size == (2000, 500)


# ---------- escolha de imagens ----------

class FakeClubs:
    def __init__(self, url):
        self.url = url

    def crest_url(self, club):
        return self.url


class OfflineMedia(MediaBuilder):
    """MediaBuilder com downloads falsos: cada URL devolve uma imagem de cor diferente."""

    def __init__(self, clubs_url="https://crest", downloads=None, **kw):
        super().__init__(None, StatCardRenderer(), FakeClubs(clubs_url), ["article", "wikimedia"], **kw)
        self.downloads = downloads or {}

    def download(self, url):
        return self.downloads.get(url, jpeg())


def sizes(images):
    return [Image.open(io.BytesIO(i)).size for i in images]


def test_media_stat_card_first_then_photo():
    assert sizes(OfflineMedia().build(make_story(card=3))) == [(1080, 1350), (800, 600)]


def test_media_transfer_uses_crest():
    assert sizes(OfflineMedia().build(make_story("transfer", card=0, related="Inter"))) == [(800, 600), (1080, 1080)]


def test_media_falls_back_to_photos_without_numbers():
    assert len(OfflineMedia().build(make_story("news", card=0))) == 2
    assert OfflineMedia(stat_cards=False).build(make_story(card=3))[0] != b""


def test_media_skips_unreadable_photo():
    media = OfflineMedia(downloads={"https://a/1.jpg": b"garbage"})
    assert sizes(media.build(make_story("news", card=0))) == [(800, 600)]


# ---------- notificadores ----------

class FakeResponse:
    def __init__(self, ok=True):
        self.ok, self.status_code, self.text = ok, 200 if ok else 400, ""


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, data, files, timeout):
        self.calls.append((url.rsplit("/", 1)[1], data, files))
        return FakeResponse()


def test_telegram_album_puts_caption_on_first_photo():
    session = FakeSession()
    assert TelegramNotifier("T", "1", session).send(Notification("COPY", "DETAILS", [b"a", b"b"]))
    method, data, files = session.calls[0]
    media = json.loads(data["media"])
    assert method == "sendMediaGroup" and media[0]["caption"] == "COPY" and "caption" not in media[1]
    assert set(files) == {"p0", "p1"}
    assert session.calls[1][0] == "sendMessage" and session.calls[1][1]["text"] == "DETAILS"


def test_telegram_without_photos_sends_text():
    session = FakeSession()
    TelegramNotifier("T", "1", session).send(Notification("COPY", "DETAILS"))
    assert [c[0] for c in session.calls] == ["sendMessage", "sendMessage"]


def test_console_writes_previews(tmp_path, capsys):
    ConsoleNotifier(tmp_path).send(Notification("C", "D", [b"x"], slug="Nicolò Tresoldi"))
    assert (tmp_path / "nicol-tresoldi-1.jpg").read_bytes() == b"x"


# ---------- analista e redator ----------

def test_analyst_normalises_stats_and_card_numbers():
    assert StoryAnalyst._pairs({"Goals": 2}) == [("Goals", "2")]
    assert StoryAnalyst._pairs([["Goals", "2"], ["bad"]]) == [("Goals", "2")]
    cards = StoryAnalyst._card_stats([{"value": "18", "label": "GOALS"}, {"value": "many", "label": "X"},
                                      {"value": "1234567", "label": "Y"}, "junk"])
    assert cards == [CardStat("18", "GOALS")]


class ScriptedLLM:
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def json(self, system, user, temperature=0.2):
        self.prompts.append((system, user))
        return {"copy": self.answers.pop(0)}


def test_copywriter_applies_bold_and_retries_when_too_long():
    llm = ScriptedLLM(["x" * 50, "🇩🇪💥 **GRUDA** (22)"])
    story = make_story()
    story.verified_age = 22
    result = Copywriter(llm, StyleProfile(["ex"], "guide"), "en", max_chars=40).write(story)
    assert result.text == "🇩🇪💥 𝗚𝗥𝗨𝗗𝗔 (𝟮𝟮)" and result.warnings == []  # a idade também a negrito
    assert len(llm.prompts) == 2 and "Too long" in llm.prompts[1][1]


def test_copywriter_flags_invented_numbers():
    story = make_story()
    story.stats = [("Votes", "24,24%")]
    llm = ScriptedLLM(["**KID** 24.24% ✅ 1-0 vs Team", "**KID** 24.24% ✅ 1-0 vs Team"])
    result = Copywriter(llm, StyleProfile([], ""), "en", max_chars=600).write(story)
    assert "Numbers not in the facts: 0, 1" in llm.prompts[1][1]
    assert result.warnings and "0, 1" in result.warnings[0]


def test_copywriter_accepts_numbers_from_facts():
    story = make_story()
    story.facts = ["2 assists vs Farense"]
    llm = ScriptedLLM(["**KID** • 2 ASSISTS"])
    assert Copywriter(llm, StyleProfile([], ""), "en", max_chars=600).write(story).warnings == []
    assert len(llm.prompts) == 1


def test_copywriter_payload_hides_unknown_age():
    story = make_story()
    assert Copywriter.facts_payload(story)["age"] is None
    story.verified_age = 19
    assert Copywriter.facts_payload(story)["age"] == 19


@pytest.mark.parametrize(("text", "credit", "expected"), [
    ("🇳🇬😳 **X** (19) record!\n\n📸 @VanguardNews\n\nUNREAL. 🥶", "Vanguard News",
     "🇳🇬😳 **X** (19) record!\n\n[Vanguard News]\n\nUNREAL. 🥶"),
    ("Line one\n• 2 GOALS", "CIES", "Line one\n• 2 GOALS\n\n[CIES]"),
    ("Line\n\n[@fake]\n\nMAGICIAN 🪄", None, "Line\n\nMAGICIAN 🪄"),
    ("A.\u200b\n\u00a0\n\n\nB", None, "A.\n\nB"),
])
def test_apply_credit(text, credit, expected):
    from u23scout.copywriter import apply_credit
    assert apply_credit(text, credit) == expected



@pytest.mark.parametrize(("draft", "facts", "expected"), [
    ("• MOST SHOTS (3)", '{"facts": ["MOST CHANCES CREATED in the match (5)"]}', ["MOST SHOTS"]),
    ("• **MOST CHANCES CREATED** (5)", '{"facts": ["MOST CHANCES CREATED in the match (5)"]}', []),
    ("The YOUNGEST scorer ever", '{"headline": "Kid becomes youngest scorer"}', []),
    ("FIRST player to do it", '{"facts": ["2 goals"]}', ["FIRST"]),
    ("UNREAL PERFORMANCE 🥶", '{"facts": []}', []),
])
def test_unsupported_claims(draft, facts, expected):
    from u23scout.copywriter import unsupported_claims
    assert unsupported_claims(draft, facts) == expected


def test_copywriter_retries_on_invented_superlative():
    story = make_story()
    story.facts = ["3 shots", "MOST CHANCES CREATED in the match (5)"]
    llm = ScriptedLLM(["**KID** • MOST SHOTS (3)", "**KID** • 3 SHOTS • MOST CHANCES CREATED (5)"])
    result = Copywriter(llm, StyleProfile([], ""), "en", max_chars=600).write(story)
    assert "MOST SHOTS" in llm.prompts[1][1] and result.warnings == []


@pytest.mark.parametrize(("draft", "age", "expected"), [
    ("🇩🇪💥 **BRAJAN GRUDA** (22) vs Man United:", 22, "🇩🇪💥 **BRAJAN GRUDA (22)** vs Man United:"),
    ("🏴📊 **TREY NYONI** (19, CM) vs Premier League", 19, "🏴📊 **TREY NYONI (19, CM)** vs Premier League"),
    ("🇪🇸🚨 **IÑIGO PÉREZ**(38)'s Villarreal", 38, "🇪🇸🚨 **IÑIGO PÉREZ(38)**'s Villarreal"),
    ("for **GUSTAVO VARELA** (21).", 21, "for **GUSTAVO VARELA (21)**."),
    ("**KID (19)** already right", 19, "**KID (19)** already right"),
    # contagens de estatísticas e outros números não são a idade: ficam iguais
    ("**KID** (19) • **MOST CHANCES CREATED** (6)", 19, "**KID (19)** • **MOST CHANCES CREATED** (6)"),
    ("**MOST TOUCHES** (19)", None, "**MOST TOUCHES** (19)"),
    ("**KID** (190 mins)", 19, "**KID** (190 mins)"),
    ("**KID**\n(19)", 19, "**KID**\n(19)"),
])
def test_bold_age_bracket(draft, age, expected):
    assert bold_age_bracket(draft, age) == expected


def test_copywriter_bolds_age_even_when_llm_leaves_it_out():
    """Regressão: o LLM seguia o guia antigo ("**NAME** (age)") e a idade saía sem negrito."""
    story = make_story()
    story.verified_age = 19
    story.facts = ["2 goals"]
    llm = ScriptedLLM(["🇪🇸💥 **KID** (19, ST) vs Team:\n• 2 GOALS"])
    text = Copywriter(llm, StyleProfile([], ""), "en", max_chars=600).write(story).text
    assert text.startswith("🇪🇸💥 𝗞𝗜𝗗 (𝟭𝟵, 𝗦𝗧) vs")
