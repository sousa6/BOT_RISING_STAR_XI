"""Testes das histórias marcadas «Não interessa»: leitura tolerante do ficheiro e exemplos na triagem."""

from __future__ import annotations

import json

import pytest
from test_completeness import NOW, ScriptedLLM, extraction, item

from u23scout.analyst import StoryAnalyst
from u23scout.owner_feedback import MAX_EXAMPLES, RejectedStory, feedback_prompt, load_rejections


def entry(title: str, player: str = "Kid", category: str = "news", reason: str | None = None) -> dict:
    """Entrada do feedback.json, como o botão a grava."""
    return {"title": title, "player": player, "category": category, "reason": reason, "on": "2026-12-15"}


def write(tmp_path, content: object):
    """Grava o ficheiro (texto tal e qual, ou um objeto em JSON)."""
    path = tmp_path / "feedback.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_most_recent_rejections_come_first_and_are_capped(tmp_path):
    path = write(tmp_path, {"rejected": [entry(f"Story {n}") for n in range(50)]})
    titles = [r.title for r in load_rejections(path)]
    assert len(titles) == MAX_EXAMPLES == 20 and titles[0] == "Story 49" and titles[-1] == "Story 30"
    assert [r.title for r in load_rejections(path, limit=2)] == ["Story 49", "Story 48"]


@pytest.mark.parametrize("content", [
    "", "  \n", "{", "null", "[]", "{}", '"text"', '{"rejected": null}', '{"rejected": {}}', '{"rejected": []}',
    '{"rejected": [null, 3, "x", {}, {"title": null}, {"title": "  "}]}',
])
def test_unusable_file_means_no_feedback(tmp_path, content):
    assert load_rejections(write(tmp_path, content)) == []


def test_missing_or_unreadable_file_means_no_feedback(tmp_path):
    assert load_rejections(tmp_path / "none.json") == []
    assert load_rejections(tmp_path) == []                                # uma pasta
    (tmp_path / "bin.json").write_bytes(b"\xff\xfe\x00")
    assert load_rejections(tmp_path / "bin.json") == []


def test_bad_entries_do_not_hide_the_good_ones(tmp_path):
    path = write(tmp_path, {"rejected": [entry("Good one"), 7, {"title": "Only title", "player": None, "extra": 1}]})
    assert load_rejections(path) == [RejectedStory("Only title"), RejectedStory("Good one", "Kid", "news")]


def test_prompt_lists_the_examples_on_one_line_each(tmp_path):
    path = write(tmp_path, {"rejected": [entry("Local club\n\nsigns  {boy}", "A. Boy", "transfer", "amateur club"),
                                         entry("x" * 500, "", "quote")]})
    prompt = feedback_prompt(load_rejections(path))
    assert "- [transfer] Local club signs {boy} (player: A. Boy) — owner's reason: amateur club" in prompt
    assert "x" * 200 in prompt and "x" * 201 not in prompt
    assert "TYPE of story" in prompt and "Do not ban the player" in prompt
    assert feedback_prompt([]) == ""


@pytest.mark.parametrize("rejection", [
    RejectedStory("Veteran of the parish cup turns 18", "Kid", "news"),
    RejectedStory("Striker opens up about his {favourite} food", "Star", "quote"),
])
def test_triage_gets_the_examples_and_the_extraction_does_not(rejection):
    llm = ScriptedLLM([{"relevant": [1]}, {"relevant": [1]}, extraction()])
    StoryAnalyst(llm, 23).prefilter([item()])
    analyst = StoryAnalyst(llm, 23, rejections=[rejection])
    analyst.prefilter([item()])
    analyst.extract(item(), "text", None, now=NOW)
    without, triage, extract = (system for system, _ in llm.prompts)
    assert triage.startswith(without) and rejection.title in triage and "NOT INTERESTING" not in without
    assert rejection.title not in extract
