"""Testes de 11/12/2026: notícias só do dia e copy completo (todas as estatísticas, comparações e rankings com valores).

Classes de problema cobertas:
- notícias publicadas hoje sobre acontecimentos de há dias (ou sem data) chegavam como atuais;
- tweets de jogo com 2-3 marcadores quando os factos tinham mais números;
- dados de estudos (CIES, Opta) com o copy a deixar números de fora, e rankings sem o valor de cada jogador.
Cada regra é testada em mais de um caso/domínio (jogo de clube, formação, guarda-redes, transferência, ranking).
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from u23scout.analyst import RankedPlayer, StoryAnalyst, StoryFacts
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.flags import flag_emoji
from u23scout.matchstats import PerformanceStoryFactory, mark_top_rated, player_lines
from u23scout.posts import (
    ComparisonFormat,
    FormatError,
    HighlightFormat,
    MatchFormat,
    PostContext,
    RankEntry,
    RankingFormat,
    allowed_formats,
    missing_stats,
)
from u23scout.sources import NewsItem, make_uid

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


class ScriptedLLM:
    """LLM falso: devolve as respostas pela ordem e guarda os pedidos."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def json(self, system, user, temperature=0.2):
        self.prompts.append((system, user))
        return self.answers.pop(0)


def item(published: datetime = NOW, title: str = "Title") -> NewsItem:
    return NewsItem(make_uid(f"https://ex.com/{title}"), title, f"https://ex.com/{title}", "s", "Src", published)


def extraction(**over) -> dict:
    data = {"sport": "football", "is_current": True, "event_date": "2026-12-10", "is_young_player_story": True,
            "player_name": "Kid", "category": "performance", "newsworthiness": 8, "facts": ["2 goals"],
            "stats": [["Goals", "2"]]}
    data.update(over)
    return data


# ---------- notícias do dia ----------

@pytest.mark.parametrize(("published", "event", "category", "accepted"), [
    (NOW, "2026-12-11", "transfer", True),                                   # notícia de hoje
    (NOW, "2026-12-10", "performance", True),                                # jogo de ontem à noite
    (NOW, "2026-12-08", "performance", False),                               # publicada hoje, jogo de há 3 dias
    (NOW, "2026-12-07", "stats", False),                                     # estudo/estatísticas antigos
    (datetime(2026, 12, 8, 20, tzinfo=UTC), "2026-12-08", "transfer", False),  # publicada e passada há 3 dias
    (None, "2026-12-11", "callup", True),                                    # sem data de publicação, de hoje
])
def test_only_news_of_the_day(published, event, category, accepted):
    analyst = StoryAnalyst(ScriptedLLM([extraction(event_date=event, category=category)]), 23)
    story = analyst.extract(item(published), "text", None, now=NOW)
    assert (story is not None) is accepted
    if story:
        assert story.event_date == date.fromisoformat(event)


def test_story_without_event_date_is_rejected():
    for category in ("performance", "transfer"):
        analyst = StoryAnalyst(ScriptedLLM([extraction(event_date=None, category=category)]), 23)
        assert analyst.extract(item(), "text", None, now=NOW) is None


def test_event_age_is_configurable():
    analyst = StoryAnalyst(ScriptedLLM([extraction(event_date="2026-12-09")]), 23, max_event_age_days=2)
    assert analyst.extract(item(), "text", None, now=NOW) is not None


def test_extraction_prompt_asks_for_every_stat_and_todays_events():
    llm = ScriptedLLM([extraction()])
    StoryAnalyst(llm, 23).extract(item(), "text", None, now=NOW)
    system = llm.prompts[0][0]
    assert "EVERY numeric stat" in system and "never only the top 2-3" in system
    assert "Today is 2026-12-11" in system and "news of the day" in system


def test_ranking_values_are_extracted():
    data = extraction(category="stats", ranking=[{"name": "A", "nationality_code": "hr", "value": "€80M"},
                                                 {"name": "B", "value": None}],
                      ranking_metric="Transfer value", ranking_age_limit=23)
    story = StoryAnalyst(ScriptedLLM([data]), 23).extract(item(), "text", None, now=NOW)
    assert story.ranking == [RankedPlayer("A", "HR", "€80M"), RankedPlayer("B", None, None)]
    assert story.ranking_metric == "Transfer value"


# ---------- tweet de jogo com todas as estatísticas ----------

JURASEK_STATS = [{"value": "100%", "label": "Aerial Duels Won, 2/2"}, {"value": "3/9", "label": "Ground Duels Won"},
                 {"value": "5", "label": "Ball Recoveries"}, {"value": "4", "label": "Clearances"},
                 {"value": "3", "label": "Tackles"}, {"value": "2/4", "label": "Successful Long Balls"},
                 {"value": "2/3", "label": "Successful Crosses"}]


def test_match_post_takes_ten_bullets_like_the_account():
    ctx = PostContext("David Jurasek", 21, "LB", flag_emoji("CZ"), opponent="Bayern Munich")
    post = MatchFormat().render({"achievements": ["MOTM", "2 GOALS", "2 ASSISTS"], "stats": JURASEK_STATS,
                                 "closer": "UNREAL.", "closer_emoji": "🥶"}, ctx)
    assert post.text.count("• ") == 10
    assert "• MOTM\n• 2 GOALS\n• 2 ASSISTS\n• 100% Aerial Duels Won, 2/2" in post.text


def test_match_post_limits():
    ctx = PostContext("Kid", 19, None, "", opponent="X")
    too_many = [{"value": str(n), "label": f"Stat {n}"} for n in range(13)]
    with pytest.raises(FormatError):
        MatchFormat().render({"stats": too_many}, ctx)


def match_story(**over) -> StoryFacts:
    base = dict(item=item(title="kid"), player_name="Kid", full_name="Rui Kid", category="performance", score=9,
                facts=["Benfica U19 3-0 Ajax U19"], verified_age=18, nationality_code="PT", opponent="Ajax U19",
                position="AM",
                stats=[("Goals", "2"), ("Assists", "1"), ("Chances created", "4"), ("Successful dribbles", "5/7"),
                       ("Pass accuracy", "91%"), ("Tackles", "3"), ("Season goals", "9")])
    base.update(over)
    return StoryFacts(**base)


SHORT_MATCH = {"format": "match", "fields": {"achievements": ["2 GOALS", "1 ASSIST"],
                                             "stats": [{"value": "4", "label": "Chances Created"},
                                                       {"value": "5/7", "label": "Successful Dribbles"}]}}
FULL_MATCH = {"format": "match", "fields": {
    "achievements": ["2 GOALS", "1 ASSIST"],
    "stats": [{"value": "4", "label": "Chances Created"}, {"value": "5/7", "label": "Successful Dribbles"},
              {"value": "91%", "label": "Pass Accuracy"}, {"value": "3", "label": "Tackles"}],
    "closer": "STARBOY", "closer_emoji": "⭐"}}


def writer(answers):
    llm = ScriptedLLM(answers)
    return Copywriter(llm, StyleProfile(["ex"], "guide"), "en", 600), llm


def test_short_match_post_is_sent_back_with_the_missing_stats():
    copy, llm = writer([SHORT_MATCH, FULL_MATCH])
    result = copy.write(match_story())
    assert len(llm.prompts) == 2
    retry = llm.prompts[1][1]
    assert "Pass accuracy 91%" in retry and "Tackles 3" in retry and "Season goals 9" in retry
    assert "leave out only season/career totals" in retry
    assert result.text.count("• ") == 6
    # o total da época fica de fora (é de outro âmbito) e o aviso diz o que ficou por usar
    assert [w for w in result.warnings if "Season goals 9" in w] and not [w for w in result.warnings if "91%" in w]


def test_goalkeeper_match_post_also_needs_every_stat():
    keeper = match_story(position="GK", stats=[("Saves", "7"), ("Penalties saved", "1"), ("Accurate passes", "24/30")])
    answer = {"format": "match", "fields": {"achievements": ["CLEAN SHEET"],
                                            "stats": [{"value": "7", "label": "Saves"},
                                                      {"value": "1", "label": "Penalty Saved"}]}}
    copy, llm = writer([answer, answer])
    result = copy.write(keeper)
    assert "Accurate passes 24/30" in llm.prompts[1][1]
    assert result.text and any("24/30" in w for w in result.warnings)


def test_failed_correction_keeps_the_first_valid_post():
    copy, _ = writer([SHORT_MATCH, {"format": "match", "fields": {"stats": []}}])
    result = copy.write(match_story())
    assert result.format == "match" and "• 2 GOALS" in result.text


def test_missing_stats_compares_numbers():
    facts = {"stats": [["Goals", "2"], ["Dribbles", "5/7"], ["Rating", "8.4"], ["Note", "n/a"]]}
    assert missing_stats("2 GOALS\n5/7 Dribbles", facts) == ["Rating 8.4"]
    assert missing_stats("2 GOALS\n5 Dribbles\n8,4 Rating", facts) == ["Dribbles 5/7"]


# ---------- dados de estudos (CIES, Opta): comparação com os pares, destaques e rankings ----------

def test_comparison_post_like_trey_nyoni():
    ctx = PostContext("Trey Nyoni", 19, "CM", flag_emoji("GB-ENG"))
    post = ComparisonFormat().render({"group": "Premier League Midfielders, per 90", "lines": [
        {"label": "Forward passes", "rank": "1st"}, {"label": "Short pass completion %", "rank": "1st"},
        {"label": "Passes to final third", "rank": "2nd"}, {"label": "Progressive passes completed", "rank": "3rd"}],
        "closer": "**STARBOY**", "closer_emoji": "⭐"}, ctx)
    assert post.text == (f"{flag_emoji('GB-ENG')}📊 **TREY NYONI (19, CM)** vs Premier League Midfielders, per 90\n\n"
                         "◉ Forward passes – 1st\n◉ Short pass completion % – 1st\n◎ Passes to final third – 2nd\n"
                         "◎ Progressive passes completed – 3rd\n\n**STARBOY** ⭐")


def test_comparison_with_percentiles_for_a_goalkeeper():
    ctx = PostContext("Kid Keeper", 20, "GK", "")
    post = ComparisonFormat().render({"group": "U21 goalkeepers in Europe", "lines": [
        {"label": "Saves", "rank": "top 1%"}, {"label": "Claims", "rank": "95th percentile"},
        {"label": "Long passes", "rank": "top 10%"}]}, ctx)
    assert "◉ Saves – top 1%\n◎ Claims – 95th percentile\n◎ Long passes – top 10%" in post.text


def test_comparison_needs_ranks_and_group():
    ctx = PostContext("Kid", 19, None, "")
    with pytest.raises(FormatError):
        ComparisonFormat().render({"group": "X", "lines": [{"label": "A", "rank": "12 passes"}] * 3}, ctx)
    with pytest.raises(FormatError):
        ComparisonFormat().render({"lines": [{"label": "A", "rank": "1st"}] * 3}, ctx)


def test_comparison_offered_only_with_three_ranks():
    ranked = {"stats": [["Forward passes", "1st"], ["Passes completed", "3rd"], ["Duels", "top 5%"]]}
    assert "comparison" in [f.key for f in allowed_formats(ranked)]
    assert "comparison" not in [f.key for f in allowed_formats({"stats": [["Goals", "4"], ["Minutes", "238"]]})]


def test_cies_highlight_takes_six_supporting_lines():
    ctx = PostContext("Joane Gadou", 19, None, flag_emoji("FR"))
    lines = ["**35.8 KM/H** of Maximum Speed Reach.", "92% Aerial Duels Won.", "1,240 MINUTES PLAYED.",
             "14 MATCHES.", "3 GOALS.", "2 ASSISTS."]
    post = HighlightFormat().render({"emoji": "🏎️", "headline": "{player} is the **FASTEST U22 CENTER-BACK** in "
                                     "the WORLD.", "lines": lines}, ctx)
    assert all(line in post.text for line in lines)


def test_cies_highlight_missing_figures_are_requested():
    record = StoryFacts(item=item(title="cies"), player_name="Gadou", category="record", score=9,
                        facts=["Fastest U22 centre-back in 50 leagues (CIES)"], verified_age=19,
                        stats=[("Maximum speed", "35.8 km/h"), ("Sprints per 90", "21")], credit="CIES")
    short = {"format": "highlight", "fields": {"headline": "{player} is the **FASTEST U22 CB**.",
                                               "lines": ["**35.8 KM/H** of Maximum Speed Reach."]}}
    full = {"format": "highlight", "fields": {"headline": "{player} is the **FASTEST U22 CB**.",
                                              "lines": ["**35.8 KM/H** of Maximum Speed Reach.",
                                                        "21 SPRINTS per 90."]}}
    copy, llm = writer([short, full])
    result = copy.write(record)
    assert "Sprints per 90 21" in llm.prompts[1][1]
    assert "21 SPRINTS per 90." in result.text and not result.warnings


@pytest.mark.parametrize(("entries", "row"), [
    ((RankEntry("Luka Vuskovic", flag_emoji("HR"), "€80M"),), f"1️⃣ Luka Vuskovic {flag_emoji('HR')} – €80M"),
    ((RankEntry("Lewis Hall", "", "2,345'"),), "1️⃣ Lewis Hall – 2,345'"),
    ((RankEntry("Antonio Nusa", flag_emoji("NO")),), f"1️⃣ Antonio Nusa {flag_emoji('NO')}"),
])
def test_ranking_rows_show_the_value_when_the_source_gives_it(entries, row):
    ctx = PostContext("x", ranking=entries + (RankEntry("B"), RankEntry("C")))
    post = RankingFormat().render({"headline": "The most valuable U23s according to CIES:"}, ctx)
    assert row in post.text.splitlines()


def test_ranking_values_reach_the_llm_and_the_post():
    ranking = [RankedPlayer("A", "HR", "€80M"), RankedPlayer("B", None, "€70M"), RankedPlayer("C", "NO", None)]
    story = StoryFacts(item=item(title="rank"), player_name="A", category="stats", score=8, facts=[], stats=[],
                       ranking=ranking, ranking_metric="Transfer value", ranking_age_limit=23, credit="CIES")
    copy, llm = writer([{"format": "ranking", "fields": {"headline": "The **3 U23s** with the biggest transfer "
                                                                     "value according to CIES:"}}])
    result = copy.write(story)
    assert '"A (€80M)"' in llm.prompts[0][1] and '"ranking_metric": "Transfer value"' in llm.prompts[0][1]
    assert len(llm.prompts) == 1 and not result.warnings  # "3" e "U23" estão nos factos
    assert "– €70M" in result.text and "[CIES]" in result.text


# ---------- API-Football: todas as estatísticas do jogo ----------

def api_player(pid, name, position="D", rating="7.9", passes=(40, 36), blocks=2, team_stats=None):
    stats = {"games": {"minutes": 90, "rating": rating, "position": position},
             "goals": {"total": None, "assists": None, "saves": None},
             "passes": {"total": passes[0], "key": 1, "accuracy": str(passes[1])},
             "shots": {"total": None, "on": None}, "dribbles": {"success": None, "attempts": None},
             "tackles": {"total": 4, "interceptions": 3, "blocks": blocks},
             "duels": {"won": 7, "total": 9}, "fouls": {"drawn": 2}, "penalty": {"won": None, "saved": None}}
    stats.update(team_stats or {})
    return {"player": {"id": pid, "name": name}, "statistics": [stats]}


def api_fixture(home_goals=1, away_goals=0, players=None):
    return {
        "fixture": {"id": 7, "date": "2026-12-10T20:00:00+00:00", "status": {"short": "FT"}},
        "league": {"name": "Primeira Liga", "country": "Portugal"},
        "teams": {"home": {"name": "Sporting"}, "away": {"name": "Porto"}},
        "goals": {"home": home_goals, "away": away_goals},
        "players": players or [
            {"team": {"name": "Sporting"}, "players": [api_player(1, "G. Quaresma"),
                                                       api_player(2, "Mid", position="M", rating="7.1")]},
            {"team": {"name": "Porto"}, "players": [api_player(3, "Rival", rating="6.9")]},
        ],
    }


def test_api_football_story_has_every_stat_clean_sheet_and_top_rating():
    fixture = api_fixture()
    lines = player_lines(fixture)
    mark_top_rated(lines)
    story = PerformanceStoryFactory().build(lines[0], fixture, 8, NOW)
    stats = dict(story.stats)
    assert stats["Accurate passes"] == "36/40" and stats["Pass accuracy"] == "90%"
    assert stats["Blocks"] == "2" and stats["Interceptions"] == "3" and stats["Duels won"] == "7/9"
    assert stats["Fouls won"] == "2" and stats["Rating"] == "7.9"
    assert "Clean sheet for his team" in story.facts and "Highest rating in the match (7.9)" in story.facts
    assert story.event_date == NOW.date()


def test_no_clean_sheet_for_midfielders_or_when_conceding():
    fixture = api_fixture()
    mid = next(x for x in player_lines(fixture) if x.name == "Mid")
    assert "Clean sheet for his team" not in PerformanceStoryFactory().build(mid, fixture, 7, NOW).facts
    conceded = api_fixture(home_goals=1, away_goals=1)
    defender = player_lines(conceded)[0]
    assert "Clean sheet for his team" not in PerformanceStoryFactory().build(defender, conceded, 7, NOW).facts


def test_pass_accuracy_given_as_percentage_is_kept_as_percentage():
    players = [{"team": {"name": "Sporting"}, "players": [api_player(1, "Kid", passes=(30, 87))]},
               {"team": {"name": "Porto"}, "players": []}]
    fixture = api_fixture(players=players)
    stats = dict(PerformanceStoryFactory().build(player_lines(fixture)[0], fixture, 7, NOW).stats)
    assert stats["Pass accuracy"] == "87%" and "Accurate passes" not in stats


def test_top_rating_needs_a_unique_best():
    players = [{"team": {"name": "Sporting"}, "players": [api_player(1, "A", rating="8.0")]},
               {"team": {"name": "Porto"}, "players": [api_player(2, "B", rating="8.0")]}]
    lines = player_lines(api_fixture(players=players))
    mark_top_rated(lines)
    assert not any(line.top_rated for line in lines)
