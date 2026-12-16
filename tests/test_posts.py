"""Testes dos tipos de tweet, da montagem pelo código, do crédito, da atualidade e das bandeiras. Sem rede.

Os textos esperados são os exemplos reais da conta (enviados pelo utilizador a 10/12/2026); os casos de regressão são
os dois alertas errados desse dia (Max Dowman com marcadores sem números e bandeiras partidas; Will Wright com
números da época misturados e crédito a um utilizador do Bluesky).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from u23scout.analyst import RankedPlayer, StoryAnalyst, StoryFacts, TalentEntry, clean_credit
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.flags import flag_emoji
from u23scout.graphics import CardStat
from u23scout.pipeline import AgeVerifier
from u23scout.players import PlayerInfo
from u23scout.posts import (
    FormatError,
    HighlightFormat,
    MatchFormat,
    NewsFormat,
    PostContext,
    QuoteFormat,
    RankEntry,
    RankingFormat,
    SeasonFormat,
    TransferFormat,
    allowed_formats,
    card_from_lines,
    mentions_name,
)
from u23scout.sources import NewsItem, make_uid

NOW = datetime(2026, 12, 10, 16, 0, tzinfo=UTC)
ENG = flag_emoji("GB-ENG")


# ---------- bandeiras ----------

@pytest.mark.parametrize(("code", "expected"), [
    ("ES", "🇪🇸"), ("ma", "🇲🇦"), ("GB-ENG", "🏴\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F"),
    ("GB-SCT", "🏴\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F"), ("GB-NIR", ""), ("GB", "🇬🇧"),
    ("Spain", ""), ("E5", ""), (None, ""), ("", ""),
])
def test_flag_emoji(code, expected):
    assert flag_emoji(code) == expected


# ---------- montagem de cada tipo (exemplos reais da conta) ----------

def test_match_post_like_jacobo_ramon():
    ctx = PostContext("Jacobo Ramón", 21, "CB", flag_emoji("ES"), opponent="Real Betis")
    fields = {"emoji": "💥", "achievements": ["Clean sheet", "MOST DEF. CONTRIBUTIONS (9)"],
              "stats": [{"value": "93%", "label": "Pass Accuracy"}, {"value": "65", "label": "Passes Completed"},
                        {"value": "17", "label": "Line-Breaking Passes"},
                        {"value": "5/7", "label": "Ground Duels Won"}],
              "closer": "What a player", "closer_emoji": "⭐️"}
    post = MatchFormat().render(fields, ctx)
    assert post.text == ("🇪🇸💥 **JACOBO RAMÓN (21)** vs Real Betis:\n\n• CLEAN SHEET\n"
                         "• MOST DEF. CONTRIBUTIONS (9)\n• 93% Pass Accuracy\n• 65 Passes Completed\n"
                         "• 17 Line-Breaking Passes\n• 5/7 Ground Duels Won\n\nWHAT A PLAYER ⭐️")
    assert [c.value for c in post.card] == ["17", "65", "93%", "9"]  # o mais forte (liderança) fica por último
    assert "JACOBO" not in post.written and "Real Betis" not in post.written


@pytest.mark.parametrize("bad_stats", [
    [{"value": "76th", "label": "Came on in the 76th minute of the game"}],         # frase, não estatística
    [{"value": "late", "label": "Hit the post"}, {"value": "2-4", "label": "Result"}],  # sem número / poucos
])
def test_match_post_rejects_narrative_bullets_like_max_dowman(bad_stats):
    ctx = PostContext("Max Dowman", 16, None, ENG, opponent="Real Madrid")
    with pytest.raises(FormatError):
        MatchFormat().render({"achievements": ["HIT THE RIGHT POST IN THE CLOSING MOMENTS"], "stats": bad_stats}, ctx)


def test_match_format_needs_opponent_and_three_match_numbers():
    dowman = {"opponent": "Real Madrid", "stats": [["Came on", "76th minute"], ["Result", "2-4"]]}
    wright = {"opponent": "Porto", "stats": [["Goals", "2"], ["Season goals", "17"], ["Season assists", "3"]]}
    assert "match" not in [f.key for f in allowed_formats(dowman)]
    assert "match" in [f.key for f in allowed_formats(wright)]
    assert "match" not in [f.key for f in allowed_formats({**wright, "opponent": None})]


def test_season_post_like_rayane_bounida():
    ctx = PostContext("Rayane Bounida", 20, flag=flag_emoji("MA"))
    post = SeasonFormat().render({"lines": [{"value": "2", "label": "starts"}, {"value": "4", "label": "Goals"},
                                            {"value": "1", "label": "ASSIST"}], "emoji": "🔥"}, ctx)
    assert post.text == "2 STARTS.\n4 GOALS.\n1 ASSIST.\n\n**RAYANE BOUNIDA (20)** 🇲🇦🔥"
    assert [(c.value, c.label) for c in post.card] == [("2", "STARTS"), ("4", "GOALS"), ("1", "ASSIST")]


def test_quote_post_like_nicolo_tresoldi_only_with_real_quotes():
    quotes = ("You know which team I support. Serie A has always been a dream of mine.",
              "We'll see what happens in January. I'm happy here, though.")
    ctx = PostContext("Nicolò Tresoldi", 22, flag=flag_emoji("DE"), quotes=quotes)
    post = QuoteFormat().render({"quotes": ["You know which team I SUPPORT. Serie A has ALWAYS been a dream of mine.",
                                            "We'll see what happens in JANUARY. I'm happy here, though."]}, ctx)
    assert post.text == ('"You know which team I SUPPORT. Serie A has ALWAYS been a dream of mine."\n\n'
                         '"We\'ll see what happens in JANUARY. I\'m happy here, though."\n\n'
                         '🇩🇪🗣️ **NICOLÒ TRESOLDI (22)**')
    with pytest.raises(FormatError):
        QuoteFormat().render({"quotes": ["I will sign for Inter in JANUARY."]}, ctx)  # citação inventada


def test_highlight_post_like_emanuel_emegha():
    ctx = PostContext("Emanuel Emegha", 23, flag=flag_emoji("NL"))
    post = HighlightFormat().render({
        "emoji": "😳", "headline": "{player} scores a Premier League Goal **EVERY 60 MINUTES** on the pitch.",
        "lines": ["238 MINUTES PLAYED.", "4 GOALS."], "closer": "**Phenomenal**", "closer_emoji": "👏"}, ctx)
    assert post.text == ("🇳🇱😳 **EMANUEL EMEGHA (23)** scores a Premier League Goal **EVERY 60 MINUTES** on the pitch."
                         "\n\n238 MINUTES PLAYED.\n4 GOALS.\n\n**PHENOMENAL** 👏")
    assert [(c.value, c.label) for c in post.card] == [("238", "MINUTES PLAYED"), ("4", "GOALS")]


@pytest.mark.parametrize("lines", [["LIVERPOOL U19S LOST 3-2."], ["THEY STILL QUALIFIED FOR THE ROUND OF 32."],
                                   ["4 GOALS.", "What a season"]])
def test_highlight_lines_must_be_numbers_not_narrative(lines):
    """Regressão (Will Wright, 10/12): linhas de apoio com frases em vez de números."""
    with pytest.raises(FormatError):
        HighlightFormat().render({"headline": "{player} reaches **10 GOALS**.", "lines": lines},
                                 PostContext("Will Wright", 19))


@pytest.mark.parametrize("headline", ["Emegha scores every 60 minutes.", "{player} and {player}"])
def test_sentence_formats_need_the_player_placeholder_once(headline):
    with pytest.raises(FormatError):
        HighlightFormat().render({"headline": headline}, PostContext("Emanuel Emegha", 23))


def test_transfer_and_news_posts():
    varela = PostContext("Gustavo Varela", 21, flag=flag_emoji("PT"))
    post = TransferFormat().render({"emoji": "🚨", "headline": "Inter Milan are prepared to offer **€25M** to AC Monza "
                                                               "for {player}."}, varela)
    assert post.text == "🇵🇹🚨 Inter Milan are prepared to offer **€25M** to AC Monza for **GUSTAVO VARELA (21)**."
    assert post.card == []
    leoni = NewsFormat().render({"headline": "{player} got another 60 minutes under his belt."},
                                PostContext("Giovanni Leoni", 19, flag=flag_emoji("IT")))
    assert leoni.text == "🇮🇹📸 **GIOVANNI LEONI (19)** got another 60 minutes under his belt."


def test_ranking_post_like_cies_list():
    entries = tuple(RankEntry(n, flag_emoji(c)) for n, c in [
        ("Luka Vuskovic", "HR"), ("Lewis Hall", "GB-ENG"), ("Antonio Nusa", "NO"), ("Rayan", "BR"),
        ("Ibrahim Maza", "DZ"), ("Lewis Miley", "GB-ENG"), ("Victor Froholdt", "DK"), ("Aaron Bouwman", "NL"),
        ("Johan Manzambi", "CH"), ("Francesco Pio Esposito", "IT"), ("Extra Player", "ES")])
    headline = ("The **10 U23s** most likely to join one of the **10 richest clubs in the world** in the near future "
                "according to CIES:")
    ctx = PostContext("Luka Vuskovic", ranking=entries)
    post = RankingFormat().render({"emoji": "🌍🔝", "headline": headline}, ctx)
    lines = post.text.split("\n")
    assert lines[0] == f"🌍🔝 {headline}"
    assert lines[2] == "1️⃣ Luka Vuskovic 🇭🇷" and lines[3] == f"2️⃣ Lewis Hall {ENG}"
    assert lines[-1] == "🔟 Francesco Pio Esposito 🇮🇹" and "Extra Player" not in post.text  # no máximo 10
    assert [f.key for f in allowed_formats({"ranking": ["a", "b", "c"], "quotes": ["x"]})] == ["ranking"]


def test_llm_cannot_write_flags_or_repeat_the_name():
    ctx = PostContext("Will Wright", 19, flag=ENG)
    post = NewsFormat().render({"emoji": "🏴🏴💥", "headline": "{player} 🏴 scored twice vs Porto."}, ctx)
    assert post.text.startswith(f"{ENG}💥 **WILL WRIGHT (19)** scored")
    assert "🏴 🏴" not in post.text and post.text.count("🏴") == 1
    assert mentions_name("Wright scored twice", "Will Wright") and not mentions_name("scored twice", "Will Wright")


def test_card_from_lines():
    assert card_from_lines(["**35.8 KM/H** of Maximum Speed Reach.", "MOST CHANCES CREATED (6)", "CLEAN SHEET"]) == [
        CardStat("35.8 KM/H", "OF MAXIMUM SPEED REACH"), CardStat("6", "MOST CHANCES CREATED")]


# ---------- Copywriter: o LLM escolhe e preenche, o código monta ----------

class ScriptedLLM:
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def json(self, system, user, temperature=0.2):
        self.prompts.append((system, user))
        return self.answers.pop(0)


def story(**over) -> StoryFacts:
    item = NewsItem(make_uid("https://ex.com/a"), "Title", "https://ex.com/a", "s", "Src", NOW)
    base = dict(item=item, player_name="Gadou", full_name="Joane Gadou", category="record", score=9,
                facts=["Fastest U22 center-back in the world: 35.8 km/h maximum speed (CIES)"],
                stats=[["Maximum speed", "35.8 km/h"]], verified_age=19, nationality_code="FR", credit="CIES")
    base.update(over)
    return StoryFacts(**base)


def copywriter(answers, max_chars=600):
    llm = ScriptedLLM(answers)
    return Copywriter(llm, StyleProfile(["ex"], "guide"), "en", max_chars, bold_style="sans"), llm


@pytest.mark.parametrize(("over", "answer"), [
    ({"category": "transfer", "club": "Schalke 04", "facts": ["Schalke 04 want €5M"], "stats": []},
     {"format": "transfer", "fields": {"headline": "Schalke 04 want **€5M** for {player}."}}),
    ({"category": "performance", "opponent": "Mainz 05", "bullets": ["2 GOALS", "1 ASSIST"], "exceptional": True},
     {"format": "match", "fields": {"intro": "Nobody does this to Mainz 05...", "verb": "completely DESTROYED"}}),
    ({"category": "talents", "player_name": "Hannover 96", "full_name": None, "club": "Hannover 96", "facts": [],
      "stats": [], "talents": [TalentEntry(f"P{i}", 19, "CM", "DE") for i in range(3)], "talents_for_llm": False},
     {"format": "talents", "fields": {"closer": "Hannover 96 have a serious future"}}),
])
def test_club_names_with_digits_are_not_treated_as_invented_numbers(over, answer):
    writer, llm = copywriter([answer])
    result = writer.write(story(credit=None, **over))
    assert result.text and result.warnings == [] and len(llm.prompts) == 1


def test_copywriter_builds_gadou_post_with_bold_and_credit_at_the_end():
    writer, llm = copywriter([{"format": "highlight", "fields": {
        "emoji": "🏎️", "headline": "{player} is the **FASTEST U22 CENTER-BACK** in the WORLD.",
        "lines": ["**35.8 KM/H** of Maximum Speed Reach."]}}])
    result = writer.write(story())
    assert result.text == ("🇫🇷🏎️ 𝗝𝗢𝗔𝗡𝗘 𝗚𝗔𝗗𝗢𝗨 (𝟭𝟵) is the 𝗙𝗔𝗦𝗧𝗘𝗦𝗧 𝗨𝟮𝟮 𝗖𝗘𝗡𝗧𝗘𝗥-𝗕𝗔𝗖𝗞 in the WORLD.\n\n"
                           "𝟯𝟱.𝟴 𝗞𝗠/𝗛 of Maximum Speed Reach.\n\n[CIES]")
    assert result.warnings == [] and result.format == "highlight" and len(llm.prompts) == 1
    assert 'FORMAT "highlight"' in llm.prompts[0][0] and 'FORMAT "quote"' not in llm.prompts[0][0]


def test_copywriter_retries_bad_format_then_gives_up():
    bad = {"format": "match", "fields": {"stats": [{"value": "76th", "label": "Came on in the 76th minute"}]}}
    writer, llm = copywriter([bad, bad])
    result = writer.write(story(opponent="Real Madrid", stats=[["Came on", "76"], ["Result", "2-4"]]))
    assert result.text == "" and len(llm.prompts) == 2
    assert "Unknown or unavailable format" in llm.prompts[1][1]  # "match" nem é permitido sem 3 números do jogo


def test_copywriter_fixes_invented_numbers_on_retry():
    first = {"format": "highlight", "fields": {"headline": "{player} hit **36.5 KM/H**."}}
    second = {"format": "highlight", "fields": {"headline": "{player} hit **35.8 KM/H**."}}
    writer, llm = copywriter([first, second])
    result = writer.write(story(credit=None))
    assert "Numbers not in the facts: 36.5" in llm.prompts[1][1]
    assert result.warnings == [] and "𝟯𝟱.𝟴" in result.text


def test_copywriter_passes_card_numbers_from_the_post_only():
    writer, _ = copywriter([{"format": "season", "fields": {"lines": [{"value": "17", "label": "GOALS"},
                                                                     {"value": "14", "label": "GAMES"}]}}])
    result = writer.write(story(stats=[["Season goals", "17"], ["Games", "14"]], credit=None))
    assert [c.value for c in result.card] == ["17", "14"]  # nada de "16 YEARS OLD" nem minutos


# ---------- crédito, atualidade e desporto ----------

@pytest.mark.parametrize(("credit", "source", "text", "expected"), [
    ("CIES", "BBC Sport", "According to CIES data, Gadou...", "CIES"),
    ("@FabrizioRomano", "Reddit r/soccer", "[Fabrizio Romano] Here we go", None),        # @ não está no texto
    ("Fabrizio Romano", "Reddit r/soccer", "[Fabrizio Romano] Here we go", "Fabrizio Romano"),
    ("@footballspotlight.bsky.social", "Bluesky @footballspotlight.bsky.social", "Will Wright hits ten", None),
    ("Bluesky @btodd.bsky.social", "Bluesky @btodd.bsky.social", "Will Wright scored another 2", None),
    ("Reddit", "Reddit r/soccer", "posted on reddit", None),
    ("Opta", "Google News", "The teenager was brilliant", None),                          # não citado no texto
    ("Gradient Sports", "Bluesky @stats.bsky.social", "17 tackles (data: @gradientsports.bsky.social)",
     "Gradient Sports"),                                                                   # citado pela conta
    ("Gradient Sports", "Reddit r/soccer", "most dribbles (@Squawka_Live)", None),         # outra conta
    ("Stat Man", "Bluesky @stat-man.bsky.social", "17 tackles, via @stat-man.bsky.social", None),  # quem publicou
])
def test_clean_credit(credit, source, text, expected):
    assert clean_credit(credit, source, text) == expected


class FakeLLM:
    def __init__(self, data):
        self.data = data

    def json(self, system, user, temperature=0.2):
        return self.data


def extracted(**over):
    data = {"sport": "football", "is_current": True, "event_date": "2026-12-09", "is_young_player_story": True,
            "player_name": "Will Wright", "category": "performance", "newsworthiness": 8, "facts": ["2 goals"],
            "stats": [["Goals", "2"]], "credit": None}
    data.update(over)
    return data


@pytest.mark.parametrize(("over", "accepted"), [
    ({}, True),
    ({"sport": "cycling"}, False),
    ({"sport": "Soccer"}, True),
    ({"is_current": False}, False),
    ({"event_date": "2026-11-20"}, False),       # acontecimento antigo publicado agora
    ({"event_date": "2026-12-10"}, True),        # hoje
    ({"event_date": "2026-12-09"}, True),        # ontem (jogo da noite anterior)
    ({"event_date": "2026-12-08"}, False),       # há dois dias: já não é do dia
    ({"event_date": None}, False),               # sem data não se garante que é do dia
    ({"event_date": "não sei"}, False),
])
def test_extract_rejects_other_sports_and_old_events(over, accepted):
    item = NewsItem(make_uid("https://b/1"), "Will Wright hits ten", "https://b/1", "s", "Bluesky @x", NOW)
    story_ = StoryAnalyst(FakeLLM(extracted(**over)), 23).extract(item, "text", None, now=NOW)
    assert (story_ is not None) is accepted


def test_extract_ranking_and_codes():
    data = extracted(category="stats", player_name="Luka Vuskovic", nationality_code="hr", credit="CIES",
                     ranking=[{"name": "Luka Vuskovic", "nationality_code": "HR"}, {"name": "Lewis Hall"}, "junk"],
                     ranking_age_limit=23)
    item = NewsItem(make_uid("https://c/1"), "CIES: U23s", "https://c/1", "s", "Paper", NOW)
    s = StoryAnalyst(FakeLLM(data), 23).extract(item, "The CIES Football Observatory ranking...", None, now=NOW)
    assert s.ranking == [RankedPlayer("Luka Vuskovic", "HR"), RankedPlayer("Lewis Hall", None)]
    assert s.ranking_age_limit == 23 and s.nationality_code == "HR" and s.credit == "CIES"


# ---------- verificação: rankings e bandeira da Wikidata ----------

class Lookup:
    def __init__(self, info):
        self.info = info
        self.calls = 0

    def lookup(self, name, club=None):
        self.calls += 1
        return self.info


@pytest.mark.parametrize(("limit", "accepted"), [(23, True), (21, True), (25, False), (None, False)])
def test_rankings_are_checked_by_their_age_group(limit, accepted):
    lookup = Lookup(None)
    s = story(ranking=[RankedPlayer("A"), RankedPlayer("B"), RankedPlayer("C")], ranking_age_limit=limit)
    assert AgeVerifier(lookup, 23).apply(s, date(2026, 12, 10)) is accepted and lookup.calls == 0


def test_wikidata_country_code_wins_only_for_the_confirmed_player():
    confirmed = PlayerInfo("Q1", "Will Wright", date(2007, 1, 1), "https://w/img.jpg", "Q21", "England", "GB-ENG")
    s = story(nationality="English", nationality_code="GB", verified_age=None)
    assert AgeVerifier(Lookup(confirmed), 23).apply(s, date(2026, 12, 10))
    assert (s.nationality, s.nationality_code, s.wikimedia_image) == ("England", "GB-ENG", "https://w/img.jpg")
    namesake = PlayerInfo("Q2", "Will Wright", date(1980, 1, 1), "https://w/old.jpg", "Q30", "United States", "US")
    s2 = story(nationality_code="GB-ENG", age_in_text=19, verified_age=None)
    assert AgeVerifier(Lookup(namesake), 23).apply(s2, date(2026, 12, 10))
    assert s2.nationality_code == "GB-ENG" and s2.wikimedia_image is None  # homónimo: não se usa nada dele


def test_facts_payload_is_json_serialisable_with_ranking():
    s = story(ranking=[RankedPlayer("A", "ES")])
    assert json.loads(json.dumps(Copywriter.facts_payload(s)))["ranking"] == ["A"]


# ---------- vários jovens, escalões e motivo da rejeição ----------

def test_extract_logs_the_reject_reason(caplog):
    caplog.set_level("INFO")
    item = NewsItem(make_uid("https://d/1"), "Once ideal de las semifinales", "https://d/1", "s", "365Scores", NOW)
    data = extracted(is_young_player_story=False, player_name=None, reject_reason="team of the round, no main player")
    assert StoryAnalyst(FakeLLM(data), 23).extract(item, "", None, now=NOW) is None
    assert "team of the round, no main player" in caplog.text and "Once ideal" in caplog.text


def test_extract_keeps_age_group():
    item = NewsItem(make_uid("https://d/2"), "Guille Ponce vuelve a ser el héroe", "https://d/2", "s", "OkDiario", NOW)
    s = StoryAnalyst(FakeLLM(extracted(player_name="Guille Ponce", age_group=17)), 23).extract(item, "", None, now=NOW)
    assert s.age_group == 17 and s.age_in_text is None


@pytest.mark.parametrize(("age_group", "wiki_birth", "accepted", "note"), [
    (17, None, True, "Sub-17"),                    # sem Wikidata: o escalão basta
    (20, None, True, "Sub-20"),
    (17, date(1990, 1, 1), True, "homónimo"),      # Wikidata encontra um homónimo mais velho: o escalão protege
    (None, date(1990, 1, 1), False, None),         # sem escalão nem idade no texto: rejeitado
    (25, None, True, "não verificada"),            # escalão acima do limite não confirma nada
])
def test_age_group_counts_as_young(age_group, wiki_birth, accepted, note):
    info = PlayerInfo("Q9", "Guille Ponce", wiki_birth, None) if wiki_birth else None
    s = story(verified_age=None, age_group=age_group)
    assert AgeVerifier(Lookup(info), 23).apply(s, date(2026, 12, 10)) is accepted
    if note:
        assert any(note in n for n in s.notes)


def test_extraction_prompt_covers_several_players_and_youth_teams():
    from u23scout.analyst import EXTRACT_SYSTEM
    for phrase in ("most prominent", "age-group team", "disciplinary", "transfer interest", "reject_reason"):
        assert phrase in EXTRACT_SYSTEM


@pytest.mark.parametrize(("category", "fmt", "bad", "good"), [
    ("debut", "news", "{player} starts the final against {opponent}.", "{player} starts the final against Getafe."),
    ("transfer", "transfer", "{club} want to sign {player}.", "Porto want to sign {player}."),
])
def test_invented_placeholders_never_reach_the_post(category, fmt, bad, good):
    facts = StoryFacts(item=NewsItem("u", "t", "", "", "S", None), player_name="Senny Mayulu", category=category,
                       facts=["Porto want to sign him", "He starts the final against Getafe"], stats=[], score=8,
                       opponent="Getafe", related_club="Porto")

    class LLM:
        def __init__(self, *headlines):
            self.headlines, self.prompts = list(headlines), []

        def json(self, system, user, temperature=0.2):
            self.prompts.append(user)
            return {"format": fmt, "fields": {"emoji": "📸", "headline": self.headlines.pop(0), "lines": []}}

    llm = LLM(bad, good)
    result = Copywriter(llm, StyleProfile([], ""), "en", 600, "none").write(facts)
    assert "{" not in result.text and result.text and "Unknown placeholders" in llm.prompts[1]
    assert Copywriter(LLM(bad, bad), StyleProfile([], ""), "en", 600, "none").write(facts).text == ""


# ---------- idade que o texto não diz ----------

@pytest.mark.parametrize(("basis", "born", "passes"), [
    ("knowledge", None, True),                # o LLM conhece o jogador: segue como até aqui, com aviso
    ("unknown", None, False),                    # ninguém sabe a idade: só com a Wikidata
    ("unknown", date(2007, 1, 1), True),
    ("unknown", date(1995, 1, 1), False),
    ("knowledge", date(1995, 1, 1), False),   # a Wikidata desmente o LLM
    (None, None, True),                       # resposta sem o campo
])
def test_age_not_in_the_text_is_left_to_the_verifier(basis, born, passes):
    item = NewsItem("u", "Will Wright hits ten", "", "", "S", None)
    facts = StoryAnalyst(FakeLLM(extracted(age_basis=basis)), 23).extract(item, "text", None,
                                                                        now=datetime(2026, 12, 9, 12, tzinfo=UTC))
    info = PlayerInfo("Q1", "Will Wright", born, None) if born else None

    class Lookup:
        def lookup(self, name, club=None):
            return info

    assert AgeVerifier(Lookup(), 23).apply(facts, date(2026, 12, 9)) is passes


def test_prompt_never_rejects_for_a_missing_age():
    prompts = []

    class LLM:
        def json(self, system, user, temperature=0.2):
            prompts.append(system)
            return {"is_young_player_story": False}

    item = NewsItem("u", "t", "", "", "S", None)
    StoryAnalyst(LLM(), 23).extract(item, "text", None)
    assert "NEVER false just because the text does not say how" in prompts[0] and '"age_basis"' in prompts[0]
