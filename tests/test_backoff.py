"""Testes da espera depois de um copy falhado (backoff.py) e da sua ligação ao pipeline e às fontes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from test_seasonstats import names, player_page
from test_seasonstats import source as season_source
from test_talents import _transfermarkt
from test_throttling import Collect, CountingLookup, Media, Recorder

from u23scout.analyst import StoryFacts
from u23scout.backoff import CopyBackoff, stable_key
from u23scout.copywriter import Copywriter, StyleProfile
from u23scout.pipeline import AgeVerifier, ScoutPipeline
from u23scout.sources import NewsItem
from u23scout.state import SeenStore

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
UID = "statleaders-54-777-2026-12-16"


@pytest.mark.parametrize(("uid", "key"), [
    ("statleaders-53-12345-2026-12-16", "statleaders-53-12345"),
    ("season-9134-12-2026-12-16", "season-9134-12"),              # ids que parecem o início de uma data
    ("talents-2026-12-16|club:1047", "talents|club:1047"),
    ("fm5795557-p1520063", "fm5795557-p1520063"),                 # sem data: fica igual
])
def test_stable_key_drops_only_the_date(uid, key):
    assert stable_key(uid) == key


def test_wait_grows_with_each_failure_and_survives_the_change_of_day():
    meta: dict = {}
    now, waits = NOW, []
    for _ in range(4):
        uid = f"statleaders-54-777-{now.date().isoformat()}"
        CopyBackoff(meta).record(uid, False, now)
        hours = next(h for h in range(1, 100) if not CopyBackoff(meta).waiting(uid, now + timedelta(hours=h)))
        assert CopyBackoff(meta).waiting(uid, now + timedelta(hours=hours, seconds=-1))
        waits.append(hours)
        now += timedelta(hours=hours)
    assert waits == [1, 6, 24, 24]


def test_written_copy_forgets_the_failures():
    meta: dict = {}
    backoff = CopyBackoff(meta)
    backoff.record(UID, False, NOW)
    backoff.record(UID, False, NOW + timedelta(hours=1))
    backoff.record(UID, True, NOW + timedelta(hours=8))
    assert meta["copy_backoff"] == {}


def test_old_entries_are_pruned_and_do_not_count():
    meta: dict = {}
    backoff = CopyBackoff(meta)
    backoff.record(UID, False, NOW)
    backoff.record("season-87-1-2026-12-16", True, NOW + timedelta(days=6))
    assert list(meta["copy_backoff"]) == ["statleaders-54-777"]
    backoff.record(UID, False, NOW + timedelta(days=9))             # passou demasiado tempo: volta a contar do início
    assert meta["copy_backoff"]["statleaders-54-777"]["count"] == 1


# ---------- pipeline ----------

class ScriptedLLM:
    """LLM de teste: responde sempre com a mesma frase de liderança e conta as chamadas."""

    def __init__(self, claim: str) -> None:
        """Guarda a frase."""
        self.claim, self.calls = claim, 0

    def json(self, system: str, user: str, temperature: float = 0.2) -> dict:
        """Campos do formato "leader"."""
        self.calls += 1
        return {"format": "leader", "fields": {"emoji": "📊", "claim": self.claim}}


class Leaders:
    """Fonte que volta a oferecer as lideranças em cada execução, com o dia no uid (como StatLeaderSource)."""

    def __init__(self, *players: str) -> None:
        """Jogadores com uma liderança por publicar."""
        self.players, self.posted = players, []

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Uma história por jogador ainda por publicar."""
        return [StoryFacts(
            item=NewsItem(f"statleaders-146-{p}-{now.date().isoformat()}", "t", "", "", "FotMob", now), player_name=p,
            category="stats", facts=["Most Clearances per 90 in the 2. Bundesliga this season: 9.1"],
            stats=[("Clearances per 90", "9.1")], score=8, verified_age=21, age_source="FotMob", age_limit=24,
            leads=[("Clearances per 90", "9.1")], competition="2. Bundesliga",
        ) for p in self.players if p not in self.posted]

    def mark_posted(self, story: StoryFacts, now: datetime) -> None:
        """Regista a publicação."""
        self.posted.append(story.player_name)


class FlakyNotifier(Recorder):
    """Canal de envio que pode estar em baixo."""

    def __init__(self, up: bool = True) -> None:
        """Estado inicial do canal."""
        super().__init__()
        self.up, self.tries = up, 0

    def send(self, notification) -> bool:
        """Envia só se o canal estiver de pé."""
        self.tries += 1
        return self.up and super().send(notification)


GOOD = "is the player with the **MOST CLEARANCES** per 90 in the 2. Bundesliga"
BAD = "is the **BEST U22 DEFENDER** by clearances in the 2. Bundesliga"


class NoPhoto(CountingLookup):
    """Wikidata de teste: não conhece ninguém."""

    def lookup(self, name, club=None):
        """Regista o pedido."""
        self.names.append(name)
        return None


def _run(tmp_path, now, llm, leaders, notifier, limit=5) -> int:
    """Uma execução completa com o estado lido do disco, como no GitHub Actions."""
    writer = Copywriter(llm, StyleProfile([], ""), "English", 600)
    return ScoutPipeline(Collect(), None, None, AgeVerifier(NoPhoto({}), 23), writer, Media(), notifier,
                         SeenStore(tmp_path / "s.json"), max_item_age_hours=12, min_score=6, max_notifications=limit,
                         stat_leader_source=leaders).run(now)


def test_failed_copy_is_not_retried_on_every_run(tmp_path):
    """Caso real: 3 lideranças impossíveis de escrever gastaram 78 chamadas ao LLM em 17 execuções."""
    llm, leaders, notifier = ScriptedLLM(BAD), Leaders("Ana"), FlakyNotifier()
    for run in range(24):                                          # 20h00 → 23h50, de 10 em 10 minutos
        _run(tmp_path, NOW + timedelta(minutes=10 * run), llm, leaders, notifier)
    assert llm.calls == 2 * 2 and notifier.tries == 0              # às 20h e às 21h; a seguir só às 3h
    _run(tmp_path, NOW + timedelta(hours=6, minutes=50), llm, leaders, notifier)     # já é outro dia
    assert llm.calls == 4
    llm.claim = GOOD
    assert _run(tmp_path, NOW + timedelta(hours=7), llm, leaders, notifier) == 1 and leaders.posted == ["Ana"]
    assert llm.calls == 5                                          # frase certa à primeira: uma só chamada
    assert SeenStore(tmp_path / "s.json").meta["copy_backoff"] == {}


def test_waiting_story_leaves_its_place_to_the_next_one(tmp_path):
    llm, notifier = ScriptedLLM(BAD), FlakyNotifier()
    leaders = Leaders("Ana", "Bo")
    _run(tmp_path, NOW, llm, leaders, notifier, limit=1)           # só cabe a Ana, e o copy dela falha
    llm.claim = GOOD
    assert _run(tmp_path, NOW + timedelta(minutes=10), llm, leaders, notifier, limit=1) == 1
    assert leaders.posted == ["Bo"]


def test_sending_failure_is_retried_on_the_next_run(tmp_path):
    llm, leaders, notifier = ScriptedLLM(GOOD), Leaders("Ana"), FlakyNotifier(up=False)
    assert _run(tmp_path, NOW, llm, leaders, notifier) == 0 and notifier.tries == 1
    assert SeenStore(tmp_path / "s.json").meta["copy_backoff"] == {}
    notifier.up = True
    assert _run(tmp_path, NOW + timedelta(minutes=10), llm, leaders, notifier) == 1


# ---------- fontes que escolhem uma só história ----------

def test_season_stats_offer_the_next_player_while_the_first_waits():
    meta: dict = {}
    _, src = season_source({1: player_page(minutes=1000), 2: player_page(minutes=1500)}, meta)
    [first] = src.collect(NOW)
    CopyBackoff(meta).record(first.item.uid, False, NOW)
    assert first.player_name == "Player 1"
    assert names(src.collect(NOW + timedelta(minutes=10))) == ["Player 2"]
    assert names(src.collect(NOW + timedelta(hours=1))) == ["Player 1"]


def test_talent_list_tries_another_subject_while_the_first_waits():
    _, _, src, meta = _transfermarkt()
    [first] = src.collect(NOW)
    CopyBackoff(meta).record(first.item.uid, False, NOW)
    [second] = src.collect(NOW + timedelta(minutes=10))
    assert second.player_name != first.player_name
    assert src.choose(NOW.date(), NOW + timedelta(hours=1)).name == first.player_name   # acabada a espera, volta
