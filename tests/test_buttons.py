"""Testes dos botões das histórias: teclado, registo das histórias, outra versão, rejeição e respostas no chat."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from unicodedata import normalize
from urllib.parse import parse_qs, urlparse

import pytest
import yaml
from test_core import story
from test_performance_command import Chat as PerformanceChat
from test_performance_command import FakeClient, NoLookup, NoPhotos
from test_topics import Response, Session

from u23scout import main as main_module
from u23scout.analyst import RankedPlayer, StoryFacts, TalentEntry
from u23scout.button_command import EXPIRED, POLL_SECONDS, ButtonCommand
from u23scout.buttons import MAX_URL, CommandButtons, KnownPostButtons, NewPostButtons, PostButtons, share_button
from u23scout.copywriter import CopyResult, Copywriter, StyleProfile
from u23scout.feedback import MAX_REJECTED, FeedbackStore
from u23scout.llm import LLMError
from u23scout.notifier import ConsoleNotifier, Notification, Notifier, TelegramNotifier
from u23scout.performance_command import PerformanceCommand
from u23scout.performances import FotmobStoryFactory
from u23scout.pipeline import AgeVerifier
from u23scout.player_command import ANY_AGE
from u23scout.posts import repeats
from u23scout.poststore import MAX_POSTS, PostStore, decode, encode, new_post_id, sent_at
from u23scout.publisher import StoryPublisher
from u23scout.seasonstats import SeasonPlayer, SeasonTotals, season_story

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
COPY = "🇪🇸💥 𝗬𝗔𝗠𝗔𝗟 (𝟭𝟵) vs Getafe & Co:\n\n• 100% Passes + 1\n\nSTARBOY ⭐"


def squad_list(for_llm=False) -> StoryFacts:
    facts = story(name="Liverpool", category="news")
    facts.talents = [TalentEntry("Kieran Morrison", 18, "LW", "GB-ENG", "Liverpool", "https://img/r.jpg"),
                     TalentEntry("Amara Nallo", 19, "CM"), TalentEntry("Wellity Lucky", 19, "CB", "IT")]
    facts.talents_for_llm = for_llm
    return facts


class Chat(Notifier):
    """Guarda o que seria enviado."""

    def __init__(self):
        self.sent, self.texts = [], []

    def send(self, notification):
        self.sent.append(notification)
        return True

    def send_text(self, text, topic=None):
        self.texts.append((text, topic))
        return True


class Writer:
    """Redator falso: regista as histórias e devolve o resultado (ou o erro) definido no teste."""

    def __init__(self, text="NEW", error=None):
        self.text, self.error, self.stories = text, error, []

    def write(self, facts):
        self.stories.append(facts)
        if self.error:
            raise self.error
        return CopyResult(text=self.text, warnings=["⚠️ aviso deste copy"], format="match")


class LLM:
    """LLM falso: devolve as respostas por ordem e guarda os pedidos."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def json(self, system, user, temperature=0.2):
        self.prompts.append(system + user)
        return self.answers.pop(0)


# ---------- teclado ----------

def test_share_button_carries_the_exact_copy():
    url = share_button(COPY)["url"]
    assert urlparse(url).netloc == "x.com" and parse_qs(urlparse(url).query)["text"] == [COPY]
    assert not set(" \n&+") & set(url.partition("text=")[2])


def test_share_button_is_left_out_when_the_link_is_too_long():
    assert share_button("x" * MAX_URL) is None
    assert PostButtons().keyboard(story(), "x" * MAX_URL, None) == []
    rows = KnownPostButtons("a" * 12).keyboard(story(), "x" * MAX_URL, None)
    assert [b["text"] for row in rows for b in row] == ["Outra versão", "Não interessa"]


def test_new_posts_get_the_three_buttons_and_are_stored(tmp_path):
    posts = PostStore(tmp_path / "posts.json")
    chat = Chat()
    facts = story()
    facts.notes = ["nota da idade"]
    assert StoryPublisher(Writer(COPY), NoPhotos(), chat, NewPostButtons(posts)).publish(facts)
    share, version, reject = [b for row in chat.sent[0].buttons for b in row]
    assert (share["text"], version["text"], reject["text"]) == ("Publicar no X", "Outra versão", "Não interessa")
    post_id = version["callback_data"].removeprefix("version:")
    assert reject["callback_data"] == f"reject:{post_id}" and len(version["callback_data"].encode()) <= 64
    stored = PostStore(tmp_path / "posts.json").get(post_id)
    assert stored.copy == COPY and stored.topic == chat.sent[0].topic
    assert stored.story.notes == ["nota da idade"] and "⚠️ aviso deste copy" in chat.sent[0].details


# ---------- mensagem do Telegram ----------

def test_buttons_go_on_the_details_message_and_survive_a_missing_topic():
    session = Session("Bad Request: message thread not found")
    buttons = KnownPostButtons("a" * 12).keyboard(story(), COPY, None)
    assert TelegramNotifier("T", "1", session, {"news": 7}).send(
        Notification("C", "D", [b"a", b"b"], topic="news", buttons=buttons))
    (album, first), (details, last) = session.calls[1], session.calls[-1]
    assert album == "sendMediaGroup" and "reply_markup" not in first
    assert details == "sendMessage" and last["text"] == "D" and "message_thread_id" not in last
    assert json.loads(last["reply_markup"]) == {"inline_keyboard": buttons}


def test_refused_buttons_do_not_lose_the_message():
    class Refuses(Session):
        def post(self, url, data=None, files=None, timeout=None):
            super().post(url, data, files, timeout)
            return Response(400, "Bad Request: BUTTON_URL_INVALID") if "reply_markup" in data else Response()
    session = Refuses()
    assert TelegramNotifier("T", "1", session).send(Notification("C", "D", buttons=[[share_button("C")]]))
    assert "reply_markup" not in session.calls[-1][1] and session.calls[-1][1]["text"] == "D"


def test_console_shows_the_buttons(capsys):
    ConsoleNotifier().send(Notification("C", "D", buttons=KnownPostButtons("a" * 12).keyboard(story(), "C", None)))
    assert "BOTÃO: Outra versão → version:aaaaaaaaaaaa" in capsys.readouterr().out


# ---------- registo das histórias ----------

def test_story_survives_the_json_file():
    facts = squad_list()
    facts.event_date, facts.verified_age, facts.rating = date(2026, 12, 15), 0, 8.5
    facts.stats, facts.leads = [("Goals", "2")], [("Assists", "9")]
    facts.ranking = [RankedPlayer("A", "ES", None)]
    again = decode(StoryFacts, json.loads(json.dumps(encode(facts))))
    assert again == facts and again.talents_for_llm is False and again.stats[0] == ("Goals", "2")


def test_unknown_fields_are_ignored():
    data = {**encode(story()), "removed_field": 1}
    assert decode(StoryFacts, data) == story()


def test_store_drops_the_article_text_and_prunes(tmp_path):
    posts = PostStore(tmp_path / "posts.json")
    old = posts.add(story(), "old", None, NOW - timedelta(days=4))
    recent = posts.add(story(), "recent", "news", NOW - timedelta(days=2))
    last = posts.add(story(), "last", "news", NOW)
    assert list(posts.posts) == [recent, last] and posts.get(old) is None
    assert posts.get(last).story.item.summary == ""
    for minute in range(MAX_POSTS):
        posts.add(story(), "x", None, NOW + timedelta(seconds=minute + 1))
    assert len(posts.posts) == MAX_POSTS and last not in posts.posts


def test_dry_run_does_not_write(tmp_path):
    posts = PostStore(tmp_path / "posts.json", persist=False)
    assert posts.get(posts.add(story(), "C", None, NOW)) and not posts.path.exists()
    assert FeedbackStore(tmp_path / "feedback.json", persist=False).reject(story(), NOW.date())
    assert not (tmp_path / "feedback.json").exists()


def test_post_id_carries_the_time():
    assert sent_at(new_post_id(NOW)) == NOW
    assert sent_at("") is None and sent_at("../../etc") is None


# ---------- rejeições ----------

def test_rejections_follow_the_shared_contract(tmp_path):
    store = FeedbackStore(tmp_path / "feedback.json")
    first, second = story(name="A", category="transfer"), story(name="B")
    assert store.reject(first, date(2026, 12, 15)) and store.reject(second, date(2026, 12, 16))
    assert store.reject(first, date(2026, 12, 16)) is False
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["rejected"][0] == {"title": first.item.title, "player": "A", "category": "transfer", "reason": None,
                                   "on": "2026-12-15"}
    assert [entry["player"] for entry in data["rejected"]] == ["A", "B"]


def test_rejections_are_capped_and_keep_the_newest(tmp_path):
    store = FeedbackStore(tmp_path / "feedback.json")
    for number in range(MAX_REJECTED + 5):
        store.reject(story(name=f"P{number}"), NOW.date())
    players = [entry["player"] for entry in json.loads(store.path.read_text(encoding="utf-8"))["rejected"]]
    assert len(players) == MAX_REJECTED and players[-1] == f"P{MAX_REJECTED + 4}"


# ---------- outra versão: redator ----------

def copywriter(*answers):
    llm = LLM(*answers)
    return Copywriter(llm, StyleProfile(["ex"], "guide"), "en", 600), llm


def preset(closer):
    return {"format": "match", "fields": {"emoji": "💥", "closer": closer, "closer_emoji": "⭐"}}


def test_another_version_shows_the_previous_one_and_rejects_the_same_closer():
    facts = story(name="Lamine Yamal")
    facts.opponent, facts.bullets = "Getafe", ["1 GOAL", "93% Pass Accuracy"]
    writer, llm = copywriter(preset("STARBOY"))
    facts.previous_copies = [writer.write(facts).text]
    assert "ANOTHER version" not in llm.prompts[0]
    writer, llm = copywriter(preset("Starboy"), preset("GENERATIONAL"))
    result = writer.write(facts)
    assert facts.previous_copies[0] in llm.prompts[0] and "different closer" in llm.prompts[1]
    assert "GENERATIONAL" in result.text and "• 1 GOAL\n• 93% Pass Accuracy" in result.text
    assert result.warnings == []


@pytest.mark.parametrize(("written", "text", "expected"), [
    ("STARBOY ⭐", "x STARBOY ⭐", True),         # o mesmo remate
    ("STAR", "x STAR", False),                    # só parte de uma palavra
    ("", "x", True),                              # nada escrito pelo LLM: sairia igual
    ("scored for\nUNREAL", "YAMAL scored for\nUNREAL", False),
])
def test_repeats(written, text, expected):
    assert repeats(written, text, ["🇪🇸 𝗬𝗔𝗠𝗔𝗟\n\n𝗦𝗧𝗔𝗥𝗕𝗢𝗬 🔥"]) is expected
    assert repeats(written, text, []) is False


def test_players_from_a_restricted_source_never_reach_the_llm():
    def answer(closer):
        return {"format": "talents", "fields": {"headline": "Look at this", "closer": closer, "closer_emoji": "🔴"}}
    facts = squad_list(for_llm=False)
    writer, _ = copywriter(answer("SCARY FUTURE"))
    first = writer.write(facts).text
    assert "★ Kieran Morrison (18, LW)" in first
    facts.previous_copies = [first, first + "\n\n𝗡𝗔𝗟𝗟𝗢 IS NEXT"]
    writer, llm = copywriter(answer("SCARY FUTURE"), answer("ANFIELD IS SAFE"))
    assert "★ Amara Nallo" in writer.write(facts).text
    sent = "\n".join(llm.prompts)
    assert len(llm.prompts) == 2 and "VERSION ALREADY POSTED:\nLOOK AT THIS" in sent
    assert not any(name in normalize("NFKC", sent).lower() for name in ("morrison", "nallo", "lucky"))


# ---------- comando dos botões ----------

class Branch:
    """Ramo falso: cada refresh() pode trazer o ficheiro que outra execução gravou."""

    def __init__(self, on_refresh=lambda count: None, error=None):
        self.refreshed, self.on_refresh, self.error, self.messages = 0, on_refresh, error, []

    def refresh(self):
        self.refreshed += 1
        self.on_refresh(self.refreshed)
        return True

    def save(self, path, change, message):
        if self.error:
            raise self.error
        self.messages.append(message)
        return change()


def button_command(tmp_path, writer=None, branch=None, post=None, sent=NOW, now=NOW):
    """(comando, chat, id da história, esperas) com uma história enviada em `sent`."""
    store = PostStore(tmp_path / "posts.json")
    post_id = store.add(post or story(), "FIRST", "news", sent)
    chat, waits, clock = Chat(), [], [now]

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += timedelta(seconds=seconds)

    publisher = StoryPublisher(writer or Writer(), NoPhotos(), chat, KnownPostButtons(post_id))
    command = ButtonCommand(PostStore(store.path, persist=False), FeedbackStore(tmp_path / "feedback.json"),
                            publisher, chat, branch, clock=lambda: clock[0], sleep=sleep)
    return command, chat, post_id, waits


def test_version_goes_to_the_same_topic_with_the_same_buttons(tmp_path):
    writer = Writer()
    command, chat, post_id, _ = button_command(tmp_path, writer, post=story(category="performance"))
    before = (tmp_path / "posts.json").read_bytes()
    assert command.run("version", post_id, "SECOND")
    assert writer.stories[0].previous_copies == ["FIRST", "SECOND"]
    sent = chat.sent[0]
    assert (sent.copy, sent.topic) == ("NEW", "news") and chat.texts == []
    assert [b.get("callback_data") for row in sent.buttons for b in row] == [None, f"version:{post_id}",
                                                                           f"reject:{post_id}"]
    assert (tmp_path / "posts.json").read_bytes() == before  # só o scout.yml escreve este ficheiro


def test_reject_twice_records_once_and_always_answers(tmp_path):
    branch = Branch()
    command, chat, post_id, _ = button_command(tmp_path, branch=branch)
    assert command.run("reject", post_id) and command.run("reject", post_id)
    assert len(json.loads((tmp_path / "feedback.json").read_text(encoding="utf-8"))["rejected"]) == 1
    assert ["Já estava" in text for text, _ in chat.texts] == [False, True]
    assert {topic for _, topic in chat.texts} == {"news"} and "[skip ci]" in branch.messages[0]


@pytest.mark.parametrize("post_id", ["", "xyz", "0" * 12, new_post_id(NOW - timedelta(days=4))])
def test_old_or_unknown_posts_answer_at_once(tmp_path, post_id):
    command, chat, _, waits = button_command(tmp_path, branch=Branch())
    assert command.run("version", post_id) and command.run("reject", post_id)
    assert chat.texts == [(EXPIRED, None)] * 2 and chat.sent == [] and waits == []
    assert not (tmp_path / "feedback.json").exists()


def test_waits_for_the_run_that_sent_the_story_to_save_it(tmp_path):
    path = tmp_path / "posts.json"
    command, chat, post_id, waits = button_command(tmp_path)
    saved = path.read_text(encoding="utf-8")
    path.unlink()
    command.posts.reload()
    command.branch = Branch(lambda count: path.write_text(saved, encoding="utf-8") if count == 3 else None)
    assert command.run("version", post_id)
    assert waits == [POLL_SECONDS] * 2 and chat.sent[0].copy == "NEW"


def test_a_story_that_is_never_saved_ends_up_expired(tmp_path):
    command, chat, _, waits = button_command(tmp_path, branch=Branch())
    assert command.run("version", new_post_id(NOW))
    assert chat.texts == [(EXPIRED, None)] and 15 * 60 < sum(waits) < 20 * 60


@pytest.mark.parametrize(("action", "writer", "branch", "text"), [
    ("version", Writer(error=LLMError("quota")), None, "LLM"),
    ("version", Writer(error=RuntimeError("boom")), None, "falhou"),
    ("version", Writer(text=""), None, "Não consegui"),
    ("reject", None, Branch(error=RuntimeError("push")), "falhou"),
])
def test_every_failure_is_answered_in_the_topic(tmp_path, action, writer, branch, text):
    command, chat, post_id, _ = button_command(tmp_path, writer, branch)
    assert command.run(action, post_id) is False
    assert text in chat.texts[0][0] and chat.texts[0][1] == "news"


# ---------- /performance ----------

def test_performance_offers_another_version_by_player_id():
    chat, writer = PerformanceChat(), Writer()
    command = PerformanceCommand(FakeClient(), FotmobStoryFactory(), AgeVerifier(NoLookup(), ANY_AGE),
                                 StoryPublisher(writer, NoPhotos(), chat, CommandButtons()), chat)
    assert command.run("1", NOW, previous="FIRST") and command.run("1", NOW)
    assert [facts.previous_copies for facts in writer.stories] == [["FIRST"], []]
    buttons = [b for row in chat.sent[0].buttons for b in row]
    assert [b["text"] for b in buttons] == ["Publicar no X", "Outra versão"]
    assert buttons[1]["callback_data"] == "performance:1"


def test_season_offers_another_version_by_player_id():
    story = season_story(SeasonPlayer(1467236, "Lamine Yamal", "Barcelona", "ESP", None),
                         SeasonTotals(87, "2026/2027", 15, 12, 11, 1237), "LaLiga", NOW)
    rows = CommandButtons().keyboard(story, "COPY", "season")
    assert [b.get("callback_data") for row in rows for b in row] == [None, "season:1467236"]


# ---------- linha de comandos e workflows ----------

def test_command_line_passes_the_button(monkeypatch):
    calls = []

    class Command:
        def run(self, *args):
            calls.append(args)
            return True

    monkeypatch.setattr(main_module, "load_settings", lambda path: None)
    monkeypatch.setattr(main_module, "build_button_command", lambda *args: Command())
    assert main_module.main(["--button=version", "--post=abc", "--previous-copy=-a\nb"]) == 0
    assert calls == [("version", "abc", "-a\nb")]


@pytest.mark.parametrize(("name", "inputs"), [("buttons.yml", {"action", "post", "previous"}),
                                              ("performance.yml", {"query", "previous"})])
def test_workflow_inputs_never_go_inside_a_shell_command(name, inputs):
    workflow = yaml.safe_load(open(f".github/workflows/{name}", encoding="utf-8"))
    assert set(workflow[True]["workflow_dispatch"]["inputs"]) == inputs  # o YAML lê "on" como True
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    assert not any("${{" in step.get("run", "") for step in steps)
