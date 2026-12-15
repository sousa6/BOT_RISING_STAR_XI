"""Testes das listas de talentos sub-23 (talents.py): cobertura do índice e escolha do assunto do dia."""

from __future__ import annotations

from datetime import UTC, date, datetime

from u23scout.fotmob import SquadPlayer
from u23scout.talents import CLUB, NATION, Subject, TalentIndex, TalentListSource, TalentSettings

NATION_DAY = date(2026, 12, 15)   # ordinal ímpar → dia de seleção
CLUB_DAY = date(2026, 12, 16)     # ordinal par → dia de clube


def _players(team_id: int, team: str, cc: str, country: str, count: int, base_id: int) -> list[SquadPlayer]:
    """Plantel de teste: `count` jogadores sub-23 de uma seleção, todos acima do valor mínimo."""
    return [SquadPlayer(base_id + i, f"{team} {i}", 19 + i % 4, cc, country, "CM", team, team_id,
                        5_000_000 + i * 1_000_000) for i in range(count)]


class FakeClient:
    """Cliente do FotMob de teste: uma liga com três equipas (duas argentinas e uma inglesa)."""

    SQUADS = {
        1: _players(1, "Boca Juniors", "ARG", "Argentina", 6, 100),
        2: _players(2, "Brighton", "ENG", "England", 6, 200),
        3: _players(3, "Benfica", "POR", "Portugal", 6, 300),
    }

    def league_teams(self, league_id: int) -> list[tuple[int, str]]:
        """Equipas da liga."""
        return [(tid, squad[0].team) for tid, squad in self.SQUADS.items()]

    def squad(self, team_id: int) -> list[SquadPlayer]:
        """Plantel de uma equipa."""
        return self.SQUADS[team_id]


def _source(squads_per_run: int, subjects: tuple[str, ...] = ()) -> tuple[TalentIndex, TalentListSource]:
    """Índice e fonte de teste, com o estado vazio."""
    meta: dict = {}
    settings = TalentSettings(leagues=(1,), squads_per_run=squads_per_run, subjects=subjects)
    index = TalentIndex(FakeClient(), meta, settings)
    return index, TalentListSource(index, meta, settings)


def test_index_is_incomplete_until_every_squad_was_read():
    index, _ = _source(squads_per_run=2)
    index.refresh(NATION_DAY)
    assert not index.complete
    index.refresh(NATION_DAY)
    assert index.complete


def test_nation_day_with_partial_index_falls_back_to_a_club():
    index, source = _source(squads_per_run=1)
    index.refresh(NATION_DAY)                      # só o plantel do Boca: a Argentina estaria incompleta
    subject = source.choose(NATION_DAY)
    assert subject is not None and subject.kind == CLUB


def test_nation_day_with_complete_index_picks_a_nation():
    index, source = _source(squads_per_run=3)
    index.refresh(NATION_DAY)
    subject = source.choose(NATION_DAY)
    assert subject is not None and subject.kind == NATION


def test_club_list_only_for_clubs_whose_squad_was_read():
    index, source = _source(squads_per_run=1)
    index.refresh(CLUB_DAY)
    assert index.covers(Subject(CLUB, "1", "Boca Juniors"))
    assert not index.covers(Subject(CLUB, "2", "Brighton"))
    assert source.choose(CLUB_DAY).key == "1"


def test_fixed_nation_subject_waits_for_complete_index():
    index, source = _source(squads_per_run=1, subjects=("nation:ENG", "club:Boca Juniors"))
    index.refresh(NATION_DAY)
    assert source.choose(NATION_DAY) == Subject(CLUB, "1", "Boca Juniors")
    index.refresh(NATION_DAY)
    index.refresh(NATION_DAY)
    assert source.choose(NATION_DAY).ident == "nation:ENG"


def test_collect_sends_club_list_on_nation_day_with_partial_index():
    _, source = _source(squads_per_run=1)
    stories = source.collect(datetime(2026, 12, 15, 11, 5, tzinfo=UTC))
    assert len(stories) == 1 and stories[0].club == "Boca Juniors" and stories[0].nationality is None
