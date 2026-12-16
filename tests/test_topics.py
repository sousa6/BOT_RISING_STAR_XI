"""Testes dos tópicos do chat: assunto de cada história, envio no tópico certo e recurso ao chat geral."""

from __future__ import annotations

import json

import pytest
from test_core import story

from u23scout.analyst import RankedPlayer
from u23scout.notifier import Notification, TelegramNotifier
from u23scout.topics import TOPIC_NAMES, load_topics, save_topics, topic_of


class Response:
    """Resposta falsa da Bot API."""

    def __init__(self, status=200, text="{}"):
        self.status_code, self.text, self.ok = status, text, status < 400

    def json(self):
        return json.loads(self.text)


class Session:
    """Regista os pedidos; recusa os que têm tópico se `error` estiver definido."""

    def __init__(self, error=None, answer=None):
        self.calls, self.error, self.answer = [], error, answer

    def post(self, url, data=None, files=None, timeout=None):
        self.calls.append((url.rsplit("/", 1)[1], data))
        if self.error and "message_thread_id" in data:
            return Response(400, self.error)
        return self.answer or Response()


@pytest.mark.parametrize(("category", "extra", "post_format", "topic"), [
    ("performance", {}, "match", "performances"),
    ("record", {}, "highlight", "performances"),
    ("news", {"talents": ["x"]}, "talents", "talents"),
    ("stats", {"season_totals": [("GOALS", "9")]}, "season", "season"),
    ("performance", {}, "season", "season"),                      # notícia com totais da época
    ("stats", {"leads": [("Assists", "9")]}, "leader", "statistical"),
    ("stats", {}, "highlight", "statistical"),
    ("news", {"ranking": [RankedPlayer("A", None, None)]}, "ranking", "statistical"),
    ("transfer", {}, "transfer", "news"),
    ("debut", {}, "news", "news"),
])
def test_topic_of_each_story(category, extra, post_format, topic):
    facts = story(category=category)
    for key, value in extra.items():
        setattr(facts, key, value)
    assert topic_of(facts, post_format) == topic


@pytest.mark.parametrize("photos", [[], [b"a"], [b"a", b"b"]])
def test_every_message_goes_to_the_topic(photos):
    session = Session()
    assert TelegramNotifier("T", "1", session, {"news": 7}).send(Notification("C", "D", photos, topic="news"))
    assert len(session.calls) == 2 and all(data["message_thread_id"] == 7 for _, data in session.calls)


def test_without_topics_goes_to_the_general_chat():
    session = Session()
    TelegramNotifier("T", "1", session).send(Notification("C", "D", topic="news"))
    assert all("message_thread_id" not in data for _, data in session.calls)


@pytest.mark.parametrize("error", ["Bad Request: message thread not found", "Bad Request: TOPIC_DELETED"])
def test_missing_topic_falls_back_to_the_general_chat(error):
    session = Session(error)
    assert TelegramNotifier("T", "1", session, {"news": 7}).send_text("olá", "news")
    assert "message_thread_id" not in session.calls[-1][1]


def test_other_errors_are_not_retried():
    session = Session("Bad Request: message is too long")
    assert not TelegramNotifier("T", "1", session, {"news": 7}).send_text("olá", "news")
    assert len(session.calls) == 1


def test_create_topic():
    ok = Session(answer=Response(200, '{"result": {"message_thread_id": 12}}'))
    assert TelegramNotifier("T", "1", ok).create_topic("X") == 12
    with pytest.raises(RuntimeError, match="não criou"):
        TelegramNotifier("T", "1", Session(answer=Response(400, "not a forum"))).create_topic("X")


def test_topics_file_roundtrip(tmp_path):
    path = tmp_path / "state" / "topics.json"
    assert load_topics(path) == {}
    save_topics(path, {"news": 3})
    assert load_topics(path) == {"news": 3}
    assert len(TOPIC_NAMES) == 5
