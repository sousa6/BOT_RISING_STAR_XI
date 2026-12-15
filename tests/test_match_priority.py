"""Testes das exibições logo após os jogos: nota que sai sempre, limite próprio, prioridade e repetições por tipo."""

from __future__ import annotations

import zlib
from datetime import date

from test_core import NOW, FakeLookup, build, item, story

from u23scout.analyst import StoryFacts
from u23scout.players import PlayerInfo
from u23scout.sources import NewsItem


class FakeMatches:
    """Fonte de exibições de teste (como o FotmobMatchSource): devolve as histórias dadas e guarda as adiadas."""

    def __init__(self, stories: list[StoryFacts]) -> None:
        """Guarda as exibições a devolver."""
        self.stories = stories
        self.deferred: list[StoryFacts] = []

    def collect(self, now):
        """Exibições dos jogos acabados."""
        return self.stories

    def defer(self, stories):
        """Exibições que não couberam."""
        self.deferred += stories


class FakeLeaders:
    """Fonte de líderes de estatísticas de teste."""

    def __init__(self, stories: list[StoryFacts]) -> None:
        """Guarda as lideranças a devolver."""
        self.stories, self.posted = stories, []

    def collect(self, now):
        """Lideranças por publicar."""
        return self.stories

    def mark_posted(self, story, now):
        """Regista a publicação."""
        self.posted.append(story.player_name)


def performance(name: str, rating: float, score: int, match: int = 1) -> StoryFacts:
    """Exibição do FotMob (uid "fm<jogo>-p<jogador>") com idade confirmada."""
    pid = zlib.crc32(name.encode()) % 10_000
    return StoryFacts(item=NewsItem(f"fm{match}-p{pid}", f"{name} vs X", "", "", "FotMob", NOW), player_name=name,
                      category="performance", facts=[], stats=[], score=score, verified_age=20, age_source="FotMob",
                      rating=rating)


def leader(name: str) -> StoryFacts:
    """Liderança de uma estatística (pode esperar)."""
    return StoryFacts(item=NewsItem(f"statleaders-87-{name}", "t", "", "", "FotMob", NOW), player_name=name,
                      category="stats", facts=[], stats=[], score=10, verified_age=21, age_source="FotMob",
                      age_limit=24, leads=[("Assists", "9")])


def _pipeline(tmp_path, news=None, matches=(), leaders=(), **kw):
    """Pipeline de teste com as fontes dadas (limite geral 5, exibições com limiar 7 e nota automática 8.0)."""
    news = news or {}
    p, rec = build(tmp_path, [item(link=link) for link in news], news)
    p.verifier = type(p.verifier)(FakeLookup(PlayerInfo("Q", "K", date(2007, 1, 1), None)), 23)
    p.match_source, p.match_min_score = FakeMatches(list(matches)), 7
    p.match_always_rating, p.max_match_notifications = kw.get("always", 8.0), kw.get("match_cap", 25)
    p.stat_leader_source = FakeLeaders(list(leaders)) if leaders else None
    return p, rec


def test_rating_8_or_more_always_goes_out_below_8_needs_the_score(tmp_path):
    p, rec = _pipeline(tmp_path, matches=[performance("Rated Eight", 8.0, 6), performance("Rated Seven", 7.8, 6, 2)])
    assert p.run(NOW) == 1 and rec.sent[0].copy == "COPY Rated Eight"


def test_match_performances_have_their_own_cap_and_go_first(tmp_path):
    matches = [performance(f"Player {i}", 8.1, 7, i) for i in range(12)]
    news = {f"https://ex.com/{i}": story(name=f"News {i}", category="transfer", link=f"https://ex.com/{i}")
            for i in range(3)}
    p, rec = _pipeline(tmp_path, news=news, matches=matches, leaders=[leader("Leader One")])
    assert p.run(NOW) == 12 + 3 + 1                    # 12 exibições (limite 25) + notícias e líder (limite 5)
    copies = [n.copy for n in rec.sent]
    assert all(c.startswith("COPY Player") for c in copies[:12]) and copies[-1] == "COPY Leader One"


def test_overflow_performances_are_deferred_to_next_run(tmp_path):
    p, rec = _pipeline(tmp_path, matches=[performance(f"Player {i}", 8.5, 8, i) for i in range(4)], match_cap=3)
    assert p.run(NOW) == 3 and len(p.match_source.deferred) == 1


def test_leaders_wait_behind_news_when_the_general_cap_is_full(tmp_path):
    news = {f"https://ex.com/{i}": story(name=f"News {i}", category="transfer", link=f"https://ex.com/{i}")
            for i in range(5)}
    p, rec = _pipeline(tmp_path, news=news, leaders=[leader("Leader One")])
    assert p.run(NOW) == 5 and p.stat_leader_source.posted == []   # o líder volta na execução seguinte


def test_transfer_news_does_not_block_the_same_players_performance(tmp_path):
    news = {"https://ex.com/t": story(name="Joao Silva", category="transfer", link="https://ex.com/t")}
    p, rec = _pipeline(tmp_path, news=news)
    assert p.run(NOW) == 1
    p2, rec2 = _pipeline(tmp_path, matches=[performance("Joao Silva", 8.3, 8)])
    assert p2.run(NOW) == 1                            # outro tipo de história no mesmo dia: segue
    p3, rec3 = _pipeline(tmp_path, matches=[performance("João Silva", 8.3, 8, 9)])
    assert p3.run(NOW) == 0                            # a mesma exibição, com o nome escrito de outra forma


def _played(minutes: int, rating: float, age: int = 20, goals: int = 0):
    """Exibição de um jogador num jogo do FotMob."""
    from u23scout.fotmob import PlayerPerformance
    return PlayerPerformance(1, "Sub", "Team", "Rival", minutes, rating, age, "ESP", "Spain", "ST", "FWD", "9",
                             goals, 0)


def test_substitute_with_rating_8_counts_even_with_few_minutes():
    from u23scout.performances import StandoutRules
    rules = StandoutRules(max_age=23, min_minutes=30, min_rating=7.5, always_rating=8.0)
    assert rules.is_standout(_played(12, 8.0))            # suplente com nota 8.0: sai
    assert not rules.is_standout(_played(12, 7.9, goals=1))  # abaixo de 8.0 continua a precisar de 30 minutos
    assert rules.is_standout(_played(45, 7.6))
    assert not rules.is_standout(_played(12, 8.4, age=24))   # idade continua a contar
    assert not rules.is_standout(_played(0, 8.0))            # não jogou
