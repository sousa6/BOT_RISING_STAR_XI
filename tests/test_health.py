"""Testes do resumo diário: recolha das falhas no log, segredos, contagem por dia, envio e texto da mensagem."""

from __future__ import annotations

import dataclasses
import json
import logging
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from test_core import FakeMedia, story

from u23scout import main as main_module
from u23scout.config import HealthReportConfig, load_settings
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.health import COUNTERS, LLM_CALLS, MAX_KINDS, HealthHandler, HealthLog, sanitize
from u23scout.health_report import HealthMonitor, build_report
from u23scout.llm import LLMClient, LLMError
from u23scout.notifier import TelegramNotifier
from u23scout.publisher import StoryPublisher
from u23scout.state import SeenStore

TOKEN = "1234567890:AAH-fake_Token0123456789abcdefghij"
DAY = date(2026, 12, 15)
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
NEXT_MORNING = datetime(2026, 12, 16, 7, 4, tzinfo=UTC)
CONFIG = HealthReportConfig(enabled=True)
GOOGLE_429 = "429 Client Error: Too Many Requests for url: https://news.google.com/rss/search?q=x"


class Chat:
    """Canal falso: guarda as mensagens e pode recusá-las."""

    def __init__(self, ok: bool = True):
        self.ok, self.texts, self.topics = ok, [], []

    def send_text(self, text, topic=None):
        self.texts.append(text)
        self.topics.append(topic)
        return self.ok

    def send(self, notification):
        return self.ok


def warn(module: str, template: str, *args) -> None:
    """Escreve um aviso como um módulo do bot."""
    logging.getLogger(f"u23scout.{module}").warning(template, *args)


def run(store, chat, when, config=CONFIG, error=None, secrets=(), body=lambda: None) -> None:
    """Uma execução completa do bot, vista pelo monitor."""
    with HealthMonitor(store, chat, config, secrets, now=when):
        body()
        if error:
            raise error


def health_of(days: dict[date, dict], since: str = "2026-12-01T00:00+00:00") -> HealthLog:
    """Registo com os dias indicados."""
    full = {d.isoformat(): {"runs": 144, "llm": 900, "sent": {}, "issues": {}, **t} for d, t in days.items()}
    return HealthLog({"since": since, "days": full})


def issue(n: int, runs: int, who: dict | None = None, ex: str = "") -> dict:
    return {"n": n, "runs": runs, "who": who or {}, "ex": ex}


@pytest.fixture
def store(tmp_path):
    return SeenStore(tmp_path / "seen.json")


# ---------- segredos ----------

@pytest.mark.parametrize("text", [
    f"404 Client Error for url: https://api.telegram.org/bot{TOKEN}/sendMessage",
    f"HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded with url: /bot{TOKEN}/sendPhoto (x)",
    f"https%3A%2F%2Fapi.telegram.org%2Fbot{TOKEN.replace(':', '%3A')}%2FsendMessage",
    f"bot{TOKEN}",
    f"'url': 'https://api.telegram.org/bot{TOKEN[:24]}",  # cortado a meio por quem escreveu o aviso
    f"https://user:{TOKEN}@host.com/x?q=(a)&key={TOKEN}",
])
def test_telegram_token_never_survives(text):
    clean = sanitize(text)
    assert "AAH-fake" not in clean and "1234567890" not in clean


@pytest.mark.parametrize(("text", "secret"), [
    ("Incorrect API key provided: sk-proj-abc123DEF", "abc123DEF"),
    ("Rate limit reached in organization org-AbCdEf123456 on requests", "AbCdEf"),
    ('{"migrate_to_chat_id": -1001234567890}', "1001234567890"),
    ("Authorization: Bearer abc.def", "abc.def"),
    ('{"access_token": "curto1", "x": 1}', "curto1"),
    ("GET /v3?api_key=curto2&x=1", "curto2"),
    ("chave 0123456789abcdef0123456789abcdef recusada", "0123456789abcdef"),
])
def test_other_keys_never_survive(text, secret):
    assert secret not in sanitize(text)


def test_known_secrets_are_removed_whatever_their_shape():
    assert sanitize("chat -100777 e palavra passe/1 e passe%2F1", ["-100777", "passe/1"]) == \
        "chat *** e palavra *** e ***"


def test_sanitize_keeps_what_helps():
    text = f"Feed Google News en-GB (\"17-year-old\" football) falhou: {GOOGLE_429}"
    assert sanitize(text) == ('Feed Google News en-GB ("17-year-old" football) falhou: '
                              "429 Client Error: Too Many Requests for url: news.google.com")


def test_every_secret_setting_is_protected():
    """Um segredo novo (repr=False) que falte em Settings.secrets faz este teste falhar."""
    settings = load_settings(Path(__file__).parent.parent / "config.yaml")
    hidden = [f.name for f in dataclasses.fields(settings) if not f.repr] + ["telegram_chat_id", "llm_base_url"]
    filled = dataclasses.replace(settings, **{name: f"valor-{name}" for name in hidden})
    assert {f"valor-{name}" for name in hidden} <= set(filled.secrets)


def test_telegram_failure_leaves_no_token_in_the_state_or_the_message(store, tmp_path):
    """De ponta a ponta: o erro real do requests, com o token no endereço, até ao ficheiro e à mensagem."""
    class Broken:
        def post(self, url, **kwargs):
            raise requests.ConnectionError(f"Max retries exceeded with url: {url.removeprefix('https://host')}")

    def body():
        TelegramNotifier(TOKEN, "-100777", Broken()).send_text("olá")
        warn("novo", f"aviso já preenchido com bot{TOKEN} e -100777")

    chat = Chat()
    with pytest.raises(RuntimeError):
        run(store, chat, NOON, body=body, error=RuntimeError(f"rebentou em /bot{TOKEN}/x"), secrets=["-100777"])
    run(store, chat, NEXT_MORNING)
    saved = (tmp_path / "seen.json").read_text(encoding="utf-8")
    assert "api.telegram.org" in saved and "O Telegram não aceitou uma mensagem" in chat.texts[0]
    for text in (saved, chat.texts[0]):
        assert "AAH-fake" not in text and "1234567890" not in text and "100777" not in text


# ---------- recolha ----------

def handled(*calls) -> dict[str, dict]:
    """Falhas contadas numa execução com estes avisos."""
    handler = HealthHandler()
    logger = logging.getLogger("u23scout.sources")
    logger.addHandler(handler)
    try:
        for template, *args in calls:
            logger.warning(template, *args)
    finally:
        logger.removeHandler(handler)
    return handler.issues


def test_warnings_are_grouped_by_template_and_http_error():
    issues = handled(("Feed %s falhou: %s", "BBC", GOOGLE_429), ("Feed %s falhou: %s", "ESPN", GOOGLE_429),
                     ("Feed %s falhou: %s", "BBC", "timeout"))
    assert {k: (v["n"], v["who"]) for k, v in issues.items()} == {
        "sources|429|Feed %s falhou: %s": (2, {"BBC", "ESPN"}), "sources||Feed %s falhou: %s": (1, {"BBC"})}


@pytest.mark.parametrize("first", [12345, "12345", "https://www.fotmob.com/matches/a", ValueError("x")])
def test_ids_links_and_errors_are_not_names(first):
    (found,) = handled(("%s correu mal", first)).values()
    assert found["who"] == set()


def test_only_warnings_and_errors_count(store, caplog):
    caplog.set_level(logging.INFO, "u23scout")  # como em produção
    logger = logging.getLogger("u23scout.sources")
    run(store, Chat(), NOON, body=lambda: [logger.info("nada"), logger.warning("aviso"), logger.error("erro")])
    assert set(store.meta["health"]["days"]["2026-12-15"]["issues"]) == {"sources||aviso", "sources||erro"}


def test_a_malformed_warning_does_not_stop_the_bot(capsys):
    handler = HealthHandler()
    handler.handle(logging.LogRecord("u23scout.x", logging.WARNING, "x.py", 1, "faltam valores %s %s", ("um",), None))
    assert handler.issues == {} and "faltam valores" in capsys.readouterr().err


# ---------- contagem por dia ----------

def test_runs_are_added_to_the_day(store):
    def body():
        COUNTERS[LLM_CALLS] += 2
        COUNTERS["sent:news"] += 1
        warn("copywriter", "Sem tweet válido para %s: %s", "A", "motivo")
        warn("copywriter", "Sem tweet válido para %s: %s", "A", "motivo")

    for minutes in (0, 10):
        run(store, Chat(), NOON + timedelta(minutes=minutes), body=body)
    day = SeenStore(store.path).meta["health"]["days"]["2026-12-15"]  # lido do ficheiro
    assert (day["runs"], day["llm"], day["sent"]) == (2, 4, {"news": 2})
    (found,) = day["issues"].values()
    assert (found["n"], found["runs"], found["who"]) == (4, 2, {"A": 2})


@pytest.mark.parametrize(("error", "text"), [
    (LLMError("Error code: 401 - chave errada"), "O bot parou a meio porque a IA falhou, 1 vez"),
    (KeyError("x"), "O bot parou a meio por um erro inesperado, 1 vez: KeyError ×1"),
    (KeyboardInterrupt(), "O bot foi interrompido antes de acabar, 1 vez"),
])
def test_aborted_runs_count_and_the_error_goes_on(store, error, text):
    with pytest.raises(type(error)):
        run(store, Chat(), NOON, error=error)
    saved = SeenStore(store.path)
    assert saved.meta["health"]["days"]["2026-12-15"]["runs"] == 1
    assert f"• {text}" in build_report(HealthLog(saved.meta["health"]), DAY, 144)


def test_old_days_are_dropped_and_lose_the_detail(store):
    for n in range(12):
        run(store, Chat(), NOON + timedelta(days=n), body=lambda: warn("x", "falha"))
    days = store.meta["health"]["days"]
    assert len(days) == 9 and min(days) == "2026-12-18"
    assert [d for d, totals in sorted(days.items()) if "issues" in totals] == [
        "2026-12-24", "2026-12-25", "2026-12-26"]


def test_number_of_kinds_per_day_is_limited(store):
    run(store, Chat(), NOON, body=lambda: [warn("x", f"aviso {n}") for n in range(MAX_KINDS + 20)])
    issues = store.meta["health"]["days"]["2026-12-15"]["issues"]
    assert len(issues) == MAX_KINDS + 1 and sum(i["n"] for i in issues.values()) == MAX_KINDS + 20


def test_handler_is_removed_after_the_run(store):
    before = list(logging.getLogger("u23scout").handlers)
    run(store, Chat(), NOON)
    assert logging.getLogger("u23scout").handlers == before


# ---------- contadores nos sítios certos ----------

def test_every_llm_request_counts_including_repeats():
    answers = iter(["isto não é JSON", "{}"])
    create = lambda **_: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=next(answers)))])  # noqa: E731
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    COUNTERS.clear()
    assert LLMClient("k", "m", client=client).json("s", "u") == {}
    assert COUNTERS[LLM_CALLS] == 2


@pytest.mark.parametrize(("accepted", "expected"), [(True, {"sent:news": 1}), (False, {})])
def test_only_delivered_stories_count_by_topic(accepted, expected):
    copy = SimpleNamespace(write=lambda s: SimpleNamespace(text="T", warnings=[], card=None, format="transfer"))
    COUNTERS.clear()
    assert bool(StoryPublisher(copy, FakeMedia(), Chat(accepted)).publish(story(category="transfer"))) is accepted
    assert dict(COUNTERS) == expected


def test_a_story_without_copy_appears_once_with_the_player(store):
    """Com o redator e o publicador reais: os dois avisam da mesma falha, o resumo mostra uma linha."""
    copywriter = Copywriter(SimpleNamespace(json=lambda *a, **k: {}), StyleProfile([], ""), "en", 600, "sans")
    run(store, Chat(), NOON, body=lambda: StoryPublisher(copywriter, FakeMedia(), Chat()).publish(story()))
    report = build_report(HealthLog(store.meta["health"]), DAY, 144)
    failures = report.split("\n\n")[1].splitlines()[1:]
    assert failures == [f"• A IA não conseguiu escrever o texto, 1 vez: {story().player_name} ×1"]


# ---------- envio ----------

def test_report_goes_out_once_after_the_hour_to_the_general_chat(store):
    chat = Chat()
    run(store, chat, NOON)
    run(store, chat, NEXT_MORNING.replace(hour=6, minute=54))
    assert chat.texts == []
    run(store, chat, NEXT_MORNING)
    run(store, chat, NEXT_MORNING + timedelta(minutes=10))
    assert len(chat.texts) == 1 and chat.topics == [None] and "terça-feira, 15/12" in chat.texts[0]
    assert SeenStore(store.path).meta["health"]["reported"] == "2026-12-15"


def test_refused_report_is_tried_again(store):
    run(store, Chat(), NOON)
    refused, accepted = Chat(ok=False), Chat()
    run(store, refused, NEXT_MORNING)
    run(store, accepted, NEXT_MORNING + timedelta(minutes=10))
    assert len(refused.texts) == len(accepted.texts) == 1


def test_report_goes_out_even_if_the_run_aborts(store):
    """Com a IA em baixo o dia todo, é quando o resumo faz mais falta."""
    chat = Chat()
    run(store, chat, NOON)
    with pytest.raises(LLMError):
        run(store, chat, NEXT_MORNING, error=LLMError("sem saldo"))
    assert len(chat.texts) == 1


def test_cancelled_run_is_saved_without_sending(store):
    chat = Chat()
    run(store, chat, NOON)
    with pytest.raises(KeyboardInterrupt):
        run(store, chat, NEXT_MORNING, error=KeyboardInterrupt())
    assert chat.texts == [] and SeenStore(store.path).meta["health"]["days"]["2026-12-16"]["runs"] == 1


def test_a_failure_in_the_report_never_stops_the_bot(store, monkeypatch, caplog):
    run(store, Chat(), NOON)
    monkeypatch.setattr("u23scout.health_report.build_report", lambda *a: 1 / 0)
    run(store, Chat(), NEXT_MORNING)
    assert "O resumo diário falhou" in caplog.text
    assert SeenStore(store.path).meta["health"]["days"]["2026-12-16"]["runs"] == 1


def test_first_days_after_the_installation(store):
    """No dia da instalação não há véspera para contar; o resumo seguinte não se queixa do dia incompleto."""
    chat = Chat()
    run(store, chat, datetime(2026, 12, 15, 16, 20, tzinfo=UTC))
    assert chat.texts == []
    run(store, chat, NEXT_MORNING)
    assert chat.texts[0].startswith("✅ Tudo normal") and "só conta a partir das 16:20 (UTC)" in chat.texts[0]


def test_disabled_keeps_counting_without_sending(store):
    chat, off = Chat(), HealthReportConfig(enabled=False)
    run(store, chat, NOON, off)
    run(store, chat, NEXT_MORNING, off)
    assert chat.texts == [] and len(store.meta["health"]["days"]) == 2


@pytest.mark.parametrize("dry_run", [True, False])
def test_main_watches_the_run_except_in_dry_run(monkeypatch, store, dry_run):
    chat = Chat()
    pipeline = SimpleNamespace(store=store, publisher=SimpleNamespace(notifier=chat), run=lambda: None)
    monkeypatch.setattr(main_module, "build_pipeline", lambda *a: pipeline)
    config = Path(__file__).parent.parent / "config.yaml"
    assert main_module.main(["--config", str(config)] + ["--dry-run"] * dry_run) == 0
    assert ("health" in store.meta, store.path.exists()) == (not dry_run, not dry_run)
    assert isinstance(main_module.build_health_monitor(None, None, True), nullcontext)


def test_config(tmp_path):
    assert load_settings(Path(__file__).parent.parent / "config.yaml").health_report == CONFIG
    assert not HealthReportConfig.from_dict(None).enabled
    with pytest.raises(ValueError, match="0 a 23"):
        HealthReportConfig.from_dict({"hour": 24})


# ---------- texto ----------

SENT = {"performances": 12, "talents": 1, "season": 3, "statistical": 9, "news": 20}


def test_message_of_a_normal_day():
    health = health_of({DAY: {"llm": 1110, "sent": SENT, "issues": {
        "sources|429|Feed %s falhou: %s": issue(228, 98, {"Google News en-GB (x)": 18}),
        "http|429|Wikimedia pediu para abrandar (%d)": issue(3, 3)}}})
    assert build_report(health, DAY, 144) == """✅ Tudo normal · terça-feira, 15/12

O que falhou: sem problemas

Histórias enviadas: 45
⚽ Performances: 12
📋 Listas Sub-23: 1
📊 Season Stats: 3
🏅 Statistical Stats: 9
📰 News: 20

O bot correu 144 vezes e fez 1110 pedidos à IA.
De rotina, sem importância: pesquisas de notícias recusadas por excesso de pedidos (228); pedidos da Wikipédia para \
abrandar (3)."""


def test_message_of_a_day_with_problems():
    """Números reais de 15/12/2026: três textos sempre a falhar e o print avariado; o resto foi passageiro."""
    health = health_of({DAY: {"runs": 143, "llm": 1110, "sent": SENT, "issues": {
        "sources||Feed %s falhou: %s": issue(4, 4, {"Record": 4}),
        "snapshot||Print FotMob falhou (%s, jogador %s): %s": issue(11, 4),
        "publisher||Copy vazio para %s": issue(129, 44, {"Dembo Sylla": 44}),
        "copywriter||Sem tweet válido para %s: %s": issue(
            129, 44, {"Dembo Sylla": 44, "Martial Godo": 42, "Christ Makosso": 43, "Outro": 1}),
        "sources|429|Feed %s falhou: %s": issue(228, 98, {"Google News en-GB (x)": 18})}}})
    assert build_report(health, DAY, 144) == """⚠️ Há algo para ver · terça-feira, 15/12

O que falhou:
⚠️ A IA não conseguiu escrever o texto, 129 vezes: Dembo Sylla ×44, Christ Makosso ×43, Martial Godo ×42 e mais 1
⚠️ O print da nota do FotMob falhou, 11 vezes
• Fontes de notícias sem resposta, 4 vezes: Record ×4

Histórias enviadas: 45
⚽ Performances: 12
📋 Listas Sub-23: 1
📊 Season Stats: 3
🏅 Statistical Stats: 9
📰 News: 20

O bot correu 143 vezes e fez 1110 pedidos à IA.
De rotina, sem importância: pesquisas de notícias recusadas por excesso de pedidos (228)."""


def report(issues: dict | None = None, runs: int = 144, **kwargs) -> str:
    """Resumo de um dia com estas falhas."""
    return build_report(health_of({DAY: {"runs": runs, "sent": SENT, "issues": issues or {}}}, **kwargs), DAY, 144)


@pytest.mark.parametrize(("key", "found", "attention"), [
    ("sources||Feed %s falhou: %s", issue(8, 8, {"Record": 4, "BBC": 4}), False),       # várias fontes, de passagem
    ("sources|404|Feed %s falhou: %s", issue(140, 140, {"BBC": 140}), True),            # uma fonte morta
    ("sources|429|Feed %s falhou: %s", issue(300, 140, {"BBC": 140, "Google": 18}), True),  # recusada o dia todo
    ("statleaders|403|Plantel %s indisponível: %s", issue(90, 30), True),
    ("statleaders||Plantel %s indisponível: %s", issue(9, 2), False),
    ("notifier||Telegram %s devolveu %s: %s", issue(3, 3, {"sendPhoto": 3}), True),
    ("novo||Qualquer coisa %s", issue(5, 5, ex="Qualquer coisa nova"), True),
    ("novo||Qualquer coisa %s", issue(4, 4, ex="Qualquer coisa nova"), False),
])
def test_only_persistent_failures_ask_for_attention(key, found, attention):
    assert report({key: found}).startswith("⚠️ Há algo para ver" if attention else "✅ Tudo normal")


COPY, PRINT = "copywriter||Sem tweet válido para %s: %s", "snapshot||Print FotMob falhou (%s, jogador %s): %s"


@pytest.mark.parametrize(("key", "before", "found", "attention"), [
    (COPY, issue(1, 1, {"A": 1}), issue(1, 1, {"A": 1}), True),    # espera de 24 h entre tentativas: uma por dia
    (COPY, issue(1, 1, {"B": 1}), issue(1, 1, {"A": 1}), False),   # outro jogador
    (PRINT, issue(1, 1), issue(2, 1), True),                       # poucos jogos, mas falha sempre
    ("notifier||Telegram %s falhou: %s", issue(1, 1), issue(1, 1), False),
    ("sources||Feed %s falhou: %s", issue(4, 4, {"Record": 4}), issue(4, 4, {"Record": 4}), False),
])
def test_what_is_rarely_tried_alerts_when_it_fails_two_days_in_a_row(key, before, found, attention):
    health = health_of({DAY - timedelta(days=1): {"issues": {key: before}}, DAY: {"issues": {key: found}}})
    assert build_report(health, DAY, 144).startswith("⚠️" if attention else "✅")


def test_a_source_refused_all_day_is_separated_from_the_routine():
    text = report({"sources|429|Feed %s falhou: %s": issue(300, 140, {"BBC": 140, "Google": 18})})
    assert "⚠️ Fontes de notícias sem resposta, 140 vezes: BBC ×140" in text and "excesso de pedidos (160)" in text


def test_unknown_warnings_show_the_log_message():
    assert "• Outro aviso («Emblema de X não abriu»), 2 vezes" in report(
        {"media||Emblema de %s não abriu": issue(2, 1, {"X": 1}, "Emblema de X não abriu")})


def test_list_is_capped_with_the_most_repeated_first():
    issues = {f"novo||aviso {n}": issue(n, 1, ex=f"aviso {n}") for n in range(1, 9)}
    lines = report(issues).split("\n\n")[1].splitlines()
    assert lines[0] == "Falhas passageiras, nada a fazer:"
    assert lines[1].endswith("8 vezes") and len(lines) == 7 and lines[-1] == "• e mais 3 tipos de falha"


@pytest.mark.parametrize(("runs", "text"), [
    (60, "⚠️ O bot só correu 60 vezes (o normal são cerca de 144)"), (110, None)])
def test_few_runs(runs, text):
    assert report(runs=runs).startswith("⚠️" if text else "✅") and (text or "") in report(runs=runs)


def test_a_day_without_runs_is_reported():
    text = build_report(health_of({}), DAY, 144)
    assert text.startswith("⚠️ Há algo para ver") and "⚠️ O bot não correu\n" in text


@pytest.mark.parametrize(("quiet_day", "missing"), [(None, True), (3, False)])
def test_topic_that_stopped_is_reported_only_if_it_never_failed_before(quiet_day, missing):
    days = {DAY - timedelta(days=n): {"sent": {**SENT, "talents": 0 if n == quiet_day else 1}} for n in range(1, 8)}
    text = build_report(health_of({**days, DAY: {"sent": {**SENT, "talents": 0}}}), DAY, 144)
    assert ("⚠️ Não saiu nada em 📋 Listas Sub-23" in text) is missing
    assert text.startswith("⚠️" if missing else "✅")


def test_state_is_json_and_small(store):
    """O estado vai para o repositório a cada execução: um dia cheio de falhas não o pode encher."""
    for n in range(144):
        run(store, Chat(), NOON.replace(hour=0) + timedelta(minutes=10 * n), body=lambda n=n: [
            warn("sources", "Feed %s falhou: %s", f"Fonte número {n}-{i}", GOOGLE_429) for i in range(20)])
    assert len(json.dumps(store.meta["health"])) < 6000
    assert store.meta["health"]["days"]["2026-12-15"]["runs"] == 144
    assert Counter(COUNTERS) == Counter()
