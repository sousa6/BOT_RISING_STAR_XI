"""Testes do filtro de interesse internacional (triagem e extração).

Classe de problema (10 a 15/12/2026, 77 a 107 histórias por dia): notícias verdadeiras sobre jovens, mas só de interesse
local (clubes amadores, divisões secundárias, entrevistas de circunstância), passavam porque a triagem só perguntava
se era um jogador jovem. O LLM é falso: aqui testa-se o que o código faz com a avaliação, não a avaliação.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_completeness import ScriptedLLM, extraction
from test_core import FakeCollector, FakeFetcher

from u23scout.analyst import StoryAnalyst
from u23scout.config import load_settings
from u23scout.interest import INTEREST_SCALE, InterestFilter, to_int
from u23scout.main import build_pipeline
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.sources import NewsItem, make_uid
from u23scout.state import SeenStore

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)

AMATEUR = "Orgoglio Tolfa, Sgamma spicca il volo: dal vivaio biancorosso alla Tor Tre Teste"
DISTRICT = "Jovem promessa da AD local assina pelo vizinho da distrital"
INTERVIEW = "Albini: «Prego e vivo di calcio. Nel vecchio Brescia sarei rimasto pure in C»"
YOUTH_CHAMPION = "Landi, la Lazio si gode il suo campione del mondo U17"
ACADEMY = "Inter, Galliera: nuovo accordo dopo il Mondiale U17"
TARGET = "Liverpool eye Monaco midfielder previously targeted by Chelsea"


def news(title: str) -> NewsItem:
    """Notícia com o título dado."""
    link = f"https://ex.com/{title[:20]}"
    return NewsItem(make_uid(link), title, link, "summary", "Paper", NOW)


def triage(*scores: object) -> dict:
    """Resposta da triagem que escolhe todas as notícias, pela ordem, com o interesse dado."""
    return {"relevant": [{"item": n, "interest": s, "why": f"why {n}"} for n, s in enumerate(scores, start=1)]}


@pytest.mark.parametrize(("value", "expected"), [
    (7, 7), (7.0, 7), ("7", 7), ("7/10", 7), (None, None), ("high", None), (True, None), ([7], None),
])
def test_to_int_reads_what_the_llm_sends(value, expected):
    assert to_int(value) == expected


@pytest.mark.parametrize(("minimum", "interest", "rejected"), [
    (5, 4, True), (5, 5, False), (7, 6, True), (0, 1, False), (5, None, False), (5, "unknown", False),
])
def test_filter_uses_the_configured_minimum_and_keeps_unscored_news(minimum, interest, rejected):
    assert (InterestFilter(minimum).rejection(interest, "x") is not None) is rejected


def test_triage_drops_local_news_and_keeps_youth_internationals_and_big_clubs(caplog):
    items = [news(t) for t in (AMATEUR, YOUTH_CHAMPION, DISTRICT, ACADEMY, INTERVIEW, TARGET)]
    llm = ScriptedLLM([triage(1, 7, 1, 7, 3, 9)])
    with caplog.at_level(logging.INFO):
        kept = StoryAnalyst(llm, 23, min_interest=5).prefilter(items)
    assert [i.title for i in kept] == [YOUTH_CHAMPION, ACADEMY, TARGET]
    assert len(llm.prompts) == 1                                           # na mesma chamada da triagem
    rejected = [r.getMessage() for r in caplog.records if "Rejeitado na triagem" in r.getMessage()]
    assert len(rejected) == 3 and "interesse internacional 1 < 5 (why 1)" in rejected[0] and "Tolfa" in rejected[0]


def test_triage_threshold_is_a_setting():
    items = [news(AMATEUR), news(INTERVIEW), news(TARGET)]
    kept = {minimum: len(StoryAnalyst(ScriptedLLM([triage(1, 3, 9)]), 23, min_interest=minimum).prefilter(items))
            for minimum in (0, 3, 5, 10)}
    assert kept == {0: 3, 3: 2, 5: 1, 10: 0}


@pytest.mark.parametrize("answer", [
    {"relevant": [1, 2]},                                                       # só números (formato antigo)
    {"relevant": [{"item": 1, "interest": None}, {"item": "2"}]},               # título não chega para avaliar
    {"relevant": [{"item": 1}, {"item": 1}, {"item": 2}, {"item": 9}, {"item": None}, "x", None]},  # repetidos e lixo
])
def test_triage_without_a_score_leaves_the_decision_to_the_extraction(answer):
    items = [news(TARGET), news(ACADEMY)]
    assert StoryAnalyst(ScriptedLLM([answer]), 23, min_interest=5).prefilter(items) == items


@pytest.mark.parametrize("answer", [{}, {"relevant": None}, {"relevant": "none"}])
def test_triage_without_a_list_selects_nothing(answer):
    assert StoryAnalyst(ScriptedLLM([answer]), 23, min_interest=5).prefilter([news(TARGET)]) == []


@pytest.mark.parametrize(("title", "over", "accepted"), [
    (AMATEUR, {"audience_interest": 1, "category": "transfer"}, False),
    (INTERVIEW, {"audience_interest": 3, "category": "quote", "newsworthiness": 8}, False),
    ("Debut in the third tier", {"audience_interest": 4, "category": "debut", "competition": "Serie A"}, False),
    (YOUTH_CHAMPION, {"audience_interest": 7, "age_group": 17}, True),
    (TARGET, {"audience_interest": 9, "category": "transfer"}, True),
    ("No score", {}, True),                                                     # o LLM não avaliou: segue
])
def test_extraction_rejects_low_interest_whatever_the_newsworthiness(title, over, accepted, caplog):
    llm = ScriptedLLM([extraction(interest_reason="local club", **over)])
    with caplog.at_level(logging.INFO):
        story = StoryAnalyst(llm, 23, min_interest=5).extract(news(title), "text", None, now=NOW)
    assert (story is not None) is accepted and len(llm.prompts) == 1
    assert ("(local club)" in caplog.text) is not accepted


def test_both_prompts_share_the_scale_and_name_no_club_or_league():
    llm = ScriptedLLM([triage(9), extraction()])
    analyst = StoryAnalyst(llm, 23, min_interest=5)
    analyst.prefilter([news(TARGET)])
    analyst.extract(news(TARGET), "text", None, now=NOW)
    assert all(INTEREST_SCALE in system for system, _ in llm.prompts)
    names = [n for group in load_settings("config.yaml").priority_competitions for n in group]
    assert not [n for n in names if n.lower() in INTEREST_SCALE.lower()]


def test_low_interest_news_is_not_read_again(tmp_path):
    items = [news(AMATEUR), news(INTERVIEW)]
    llm = ScriptedLLM([triage(1, None), extraction(audience_interest=3)])       # uma cai na triagem, outra na extração
    store = SeenStore(tmp_path / "s.json")
    p = ScoutPipeline(FakeCollector(items), StoryAnalyst(llm, 23, min_interest=5), FakeFetcher(),
                      AgeVerifier(None, 23), None, None, None, store,
                      max_item_age_hours=12, min_score=6, max_notifications=5)
    assert p.run(NOW) == 0 and all(store.has_item(i.uid) for i in items)
    assert p.run(NOW) == 0 and llm.answers == []                                # segunda execução: nenhuma chamada


def test_settings_have_defaults_and_reach_the_pipeline(tmp_path):
    (tmp_path / "config.yaml").write_text("feeds: []\n", encoding="utf-8")
    defaults = load_settings(tmp_path / "config.yaml")
    assert (defaults.min_interest, defaults.repeat_news_days) == (5, 4)
    assert defaults.feedback_path == tmp_path / "state" / "feedback.json"

    (tmp_path / "state").mkdir()
    defaults.feedback_path.write_text('{"rejected": [{"title": "Local derby"}]}', encoding="utf-8")
    (tmp_path / "config.yaml").write_text("min_interest: 7\nrepeat_news_days: 2\n", encoding="utf-8")
    settings = load_settings(tmp_path / "config.yaml")
    object.__setattr__(settings, "llm_api_key", "test")
    object.__setattr__(settings, "style_dir", Path("style").resolve())
    pipeline = build_pipeline(settings, dry_run=True)
    assert pipeline.analyst.interest.min_interest == 7 and pipeline.repeat_guard.window.days == 2
    assert [r.title for r in pipeline.analyst.rejections] == ["Local derby"]
    assert pipeline.repeat_guard.meta is pipeline.store.meta
