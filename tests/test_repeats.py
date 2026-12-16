"""Testes das notícias repetidas em dias seguidos: a mesma novidade contada por outro jornal.

Regressão de 15-16/12/2026: «Lamine Yamal becomes most valuable footballer in Transfermarkt history» e, no dia seguinte,
«Lamine Yamal Hits Record €250m Transfermarkt Value At Barcelona» saíram as duas, porque só se comparava o próprio dia.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from openai import OpenAIError
from test_core import NOW, FakeLookup, build, item, story
from test_match_priority import FakeLeaders, FakeMatches, leader, performance

from u23scout.llm import LLMClient, LLMError, LLMResponseError
from u23scout.pipeline import AgeVerifier
from u23scout.repeats import META_KEY, NewsRepeatGuard, same_player

REPEAT = {"repeat": True, "of": 1, "reason": "same record value"}
NEW = {"repeat": False, "of": None, "reason": "new bid"}


class JudgeLLM:
    """LLM falso da comparação: devolve (ou levanta) as respostas pela ordem e guarda os pedidos."""

    def __init__(self, *answers: object) -> None:
        """Guarda as respostas."""
        self.answers = list(answers)
        self.questions: list[str] = []

    def json(self, system: str, user: str, temperature: float = 0.2) -> object:
        """Resposta seguinte."""
        self.questions.append(user)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def news(name: str, title: str, category: str = "news", **fields):
    """Notícia de um jogador com o título dado."""
    link = f"https://ex.com/{title}"
    s = story(name=name, category=category, link=link)
    s.item = item(title=title, link=link)
    for key, value in fields.items():
        setattr(s, key, value)
    return s


def send(tmp_path, llm, stories, now=NOW, *, days=4, matches=(), leaders=(), publishes=True) -> list[str]:
    """Corre uma execução com as notícias dadas (o estado fica em tmp_path) e devolve os títulos enviados."""
    p, rec = build(tmp_path, [s.item for s in stories], {s.item.link: s for s in stories})
    p.verifier = AgeVerifier(FakeLookup(None), 23)                              # sem Wikidata: fica o nome da notícia
    p.repeat_guard = NewsRepeatGuard(llm, p.store.meta, days)
    p.match_source = FakeMatches(list(matches)) if matches else None
    p.stat_leader_source = FakeLeaders(list(leaders)) if leaders else None
    if not publishes:
        p.publisher.notifier.send = lambda n: False
    p.run(now)
    sources = [next(line for line in n.details.splitlines() if line.startswith("📰")) for n in rec.sent]
    return [line.split(": ", 1)[1] for line in sources]


def saved(tmp_path) -> list[dict]:
    """Notícias guardadas no estado."""
    return json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["meta"].get(META_KEY, [])


YAMAL_1 = ("Lamine Yamal", "Yamal becomes most valuable footballer in Transfermarkt history")
YAMAL_2 = ("Yamal", "Yamal Hits Record 250m Transfermarkt Value At Barcelona")


@pytest.mark.parametrize(("first", "second", "categories"), [
    (YAMAL_1, YAMAL_2, ("record", "stats")),                                     # o LLM muda a categoria
    (YAMAL_1, YAMAL_2, ("news", "news")),
    (("Carlo Galliera", "Inter, nuovo accordo"), ("Carlo Galliera", "Inter renew U17 winner"), ("transfer", "news")),
    (("Kenan Yıldız", "Yildiz'den kötü haber"), ("Kenan Yildiz", "Yildiz out for a month"), ("injury", "injury")),
])
def test_same_news_from_another_outlet_the_next_day_is_not_sent(tmp_path, caplog, first, second, categories):
    llm = JudgeLLM(REPEAT)
    assert send(tmp_path, llm, [news(*first, categories[0])]) == [first[1]]
    with caplog.at_level(logging.INFO):
        assert send(tmp_path, llm, [news(*second, categories[1])], NOW + timedelta(days=1)) == []
    assert "repete a notícia enviada em 2026-12-09" in caplog.text and first[1] in caplog.text
    assert len(llm.questions) == 1 and [e["title"] for e in saved(tmp_path)] == [first[1]]


@pytest.mark.parametrize(("first", "second", "category"), [
    (("Lamine Camara", "Chelsea want Camara"), ("Lamine Camara", "Liverpool eye Camara"), "transfer"),
    (("Will Wright", "Wright scores in the cup"), ("Will Wright", "Wright scores in the league"), "performance"),
    (YAMAL_1, ("Lamine Yamal", "Yamal youngest to 100 caps"), "record"),
])
def test_new_development_is_sent_and_remembered(tmp_path, first, second, category):
    llm = JudgeLLM(NEW)
    send(tmp_path, llm, [news(*first, category)])
    assert send(tmp_path, llm, [news(*second, category)], NOW + timedelta(days=1)) == [second[1]]
    assert len(llm.questions) == 1 and [e["title"] for e in saved(tmp_path)] == [first[1], second[1]]


def test_llm_is_only_called_for_a_player_with_news_in_the_window(tmp_path):
    llm = JudgeLLM()                                                             # qualquer chamada falha o teste
    send(tmp_path, llm, [news("Diego Gómez", "A"), news("Trey Nyoni", "B")])
    later = NOW + timedelta(days=1)
    assert send(tmp_path, llm, [news("Eloi Gómez", "C"), news("Jobe Bellingham", "D")], later) == ["C", "D"]
    assert send(tmp_path, llm, [news("Trey Nyoni", "B again")], NOW + timedelta(days=5)) == ["B again"]
    assert llm.questions == []


@pytest.mark.parametrize(("days", "after", "asked"), [(4, 4, 1), (4, 5, 0), (1, 1, 1), (1, 2, 0), (0, 1, 0)])
def test_window_is_a_setting_and_old_entries_are_pruned(tmp_path, days, after, asked):
    llm = JudgeLLM(NEW)
    send(tmp_path, llm, [news("Kid", "First")], days=days)
    assert send(tmp_path, llm, [news("Kid", "Second")], NOW + timedelta(days=after), days=days) == ["Second"]
    assert len(llm.questions) == asked
    expected = ["First", "Second"] if asked else ["Second"] if days else []
    assert [e["title"] for e in saved(tmp_path)] == expected


def test_same_day_news_of_another_kind_is_also_compared(tmp_path):
    llm = JudgeLLM(REPEAT)
    send(tmp_path, llm, [news(*YAMAL_1, "record")])
    assert send(tmp_path, llm, [news(*YAMAL_2, "award")], NOW + timedelta(hours=1)) == []


@pytest.mark.parametrize("answer", [
    LLMResponseError("JSON inválido"), {}, [], {"repeat": None}, {"repeat": "yes"},
])
def test_unusable_answer_sends_the_story(tmp_path, answer):
    llm = JudgeLLM(answer)
    send(tmp_path, llm, [news("Kid", "First")])
    assert send(tmp_path, llm, [news("Kid", "Second")], NOW + timedelta(days=1)) == ["Second"]
    assert len(llm.questions) == 1


@pytest.mark.parametrize("number", [None, 0, 9, "1", True])
def test_repeat_without_a_valid_number_still_counts(tmp_path, number):
    llm = JudgeLLM({"repeat": True, "of": number})
    send(tmp_path, llm, [news("Kid", "First")])
    assert send(tmp_path, llm, [news("Kid", "Second")], NOW + timedelta(days=1)) == []


def test_api_failure_still_aborts_the_run(tmp_path):
    llm = JudgeLLM(LLMError("quota"))
    send(tmp_path, llm, [news("Kid", "First")])
    with pytest.raises(LLMError):
        send(tmp_path, llm, [news("Kid", "Second")], NOW + timedelta(days=1))


def test_only_stories_really_sent_are_remembered(tmp_path):
    llm = JudgeLLM()
    assert send(tmp_path, llm, [news("Kid", "Not delivered"), replace(news("Low", "Weak"), score=2)],
                publishes=False) == []
    assert saved(tmp_path) == []
    assert send(tmp_path, llm, [news("Kid", "Second try")], NOW + timedelta(days=1)) == ["Second try"]


def test_fotmob_stories_are_neither_compared_nor_remembered(tmp_path):
    llm = JudgeLLM()
    send(tmp_path, llm, [], matches=[performance("Joao Silva", 8.4, 8)], leaders=[leader("Leader One")])
    assert saved(tmp_path) == []
    next_day = NOW + timedelta(days=1)
    assert send(tmp_path, llm, [news("Joao Silva", "Silva wanted", "transfer"), news("Leader One", "Deal", "transfer")],
                next_day) == ["Silva wanted", "Deal"]                            # só havia histórias do FotMob
    sent = send(tmp_path, llm, [], next_day + timedelta(days=1), matches=[performance("Joao Silva", 8.4, 8, 2)],
                leaders=[leader("Leader One")])
    assert len(sent) == 2 and llm.questions == []                                # o FotMob segue sem comparação


def test_rejected_repeat_leaves_its_place_to_another_story(tmp_path):
    llm = JudgeLLM(REPEAT, NEW)
    send(tmp_path, llm, [news("Kid", "First bid", "transfer")])
    again = replace(news("Kid", "First bid, again", "transfer"), score=9)
    sent = send(tmp_path, llm, [again, news("Kid", "Second bid", "transfer")], NOW + timedelta(days=1))
    assert sent == ["Second bid"]


def test_question_has_the_facts_needed_to_compare(tmp_path):
    llm = JudgeLLM(NEW)
    first = news("Lamine Camara", "Chelsea bid", "transfer", club="Monaco", related_club="Chelsea",
                 event_date=date(2026, 12, 9), facts=["Bid of €40m", *(f"fact {n}" for n in range(9))])
    second = news("Camara", "Liverpool bid", "transfer", related_club="Liverpool", facts=["Bid of €55m"])
    send(tmp_path, llm, [first])
    send(tmp_path, llm, [second], NOW + timedelta(days=1))
    new, posted = llm.questions[0].split("ALREADY POSTED:")
    assert "Liverpool" in new and "€55m" in new and "Chelsea" not in new
    assert '1. {"posted_on": "2026-12-09", "player": "Lamine Camara"' in posted
    assert "€40m" in posted and '"event_date": "2026-12-09"' in posted and "fact 8" not in posted


@pytest.mark.parametrize(("a", "b", "same"), [
    (["Lamine Yamal"], ["Yamal"], True), (["Endrick"], ["Endrick Felipe"], True),
    (["Rasmus Højlund"], ["Hojlund"], True), (["Kenan Yıldız"], ["Kenan Yildiz"], True),
    (["J. Bellingham"], ["Jude Bellingham"], True), (["Zé Lucas", "José Lucas Silva"], ["José Silva"], True),
    (["Jobe Bellingham"], ["Jude Bellingham"], False), (["Diego Gómez"], ["Eloi Gómez"], False),
    (["Lamine Camara"], ["Lamine Yamal"], False), (["久保"], ["堂安"], False), ([], ["Yamal"], False),
])
def test_same_player_accepts_name_variants(a, b, same):
    assert same_player(a, b) is same and same_player(b, a) is same


def _client(*replies: object) -> LLMClient:
    """LLMClient com respostas da API pré-definidas (texto ou exceção)."""
    queue = list(replies)

    def create(**_kwargs):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])

    api = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return LLMClient("k", "m", retries=1, client=api)


def test_client_tells_a_bad_answer_from_an_api_failure():
    with pytest.raises(LLMResponseError):
        _client("not json", "still not").json("s", "u")
    with pytest.raises(LLMError) as failure:
        _client(OpenAIError("quota")).json("s", "u")
    assert not isinstance(failure.value, LLMResponseError)
