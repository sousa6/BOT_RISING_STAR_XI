"""Testes das listas de talentos sub-23: escolha do assunto, fonte FotMob (índice) e fonte Transfermarkt."""

from __future__ import annotations

from datetime import UTC, date, datetime

from u23scout.copywriter import Copywriter
from u23scout.fotmob import SquadPlayer
from u23scout.posts import TalentListFormat, allowed_formats
from u23scout.talent_providers import FotmobTalentIndex, TransfermarktTalents
from u23scout.talents import CLUB, NATION, Subject, TalentListSource, TalentSettings
from u23scout.transfermarkt import TmPlayer, parse_rows, parse_value, squad_path

NATION_DAY = date(2026, 12, 15)   # ordinal ímpar → dia de seleção
CLUB_DAY = date(2026, 12, 16)     # ordinal par → dia de clube
NOON = datetime(2026, 12, 15, 11, 5, tzinfo=UTC)


# --- FotMob (índice construído aos poucos) -------------------------------------------------------------------------

def _players(team_id: int, team: str, cc: str, country: str, count: int, base_id: int) -> list[SquadPlayer]:
    """Plantel de teste: `count` jogadores sub-23 de uma seleção, todos acima do valor mínimo."""
    return [SquadPlayer(base_id + i, f"{team} {i}", 19 + i % 4, cc, country, "CM", team, team_id,
                        5_000_000 + i * 1_000_000) for i in range(count)]


class FakeFotmob:
    """Cliente do FotMob de teste: uma liga com três equipas de três países."""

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


def _fotmob(squads_per_run: int, subjects: tuple[str, ...] = ()) -> tuple[FotmobTalentIndex, TalentListSource]:
    """Índice do FotMob e fonte de teste, com o estado vazio."""
    meta: dict = {}
    settings = TalentSettings(source="fotmob", leagues=(1,), squads_per_run=squads_per_run, subjects=subjects)
    index = FotmobTalentIndex(FakeFotmob(), meta, settings)
    return index, TalentListSource(index, meta, settings)


def test_index_is_incomplete_until_every_squad_was_read():
    index, _ = _fotmob(squads_per_run=2)
    index.refresh(NATION_DAY)
    assert not index.complete
    index.refresh(NATION_DAY)
    assert index.complete


def test_nation_day_with_partial_index_falls_back_to_a_club():
    index, source = _fotmob(squads_per_run=1)
    index.refresh(NATION_DAY)                      # só o plantel do Boca: a Argentina estaria incompleta
    subject = source.choose(NATION_DAY)
    assert subject is not None and subject.kind == CLUB


def test_nation_day_with_complete_index_picks_a_nation():
    index, source = _fotmob(squads_per_run=3)
    index.refresh(NATION_DAY)
    subject = source.choose(NATION_DAY)
    assert subject is not None and subject.kind == NATION


def test_club_list_only_for_clubs_whose_squad_was_read():
    index, source = _fotmob(squads_per_run=1)
    index.refresh(CLUB_DAY)
    assert index.covers(Subject(CLUB, "1", "Boca Juniors"))
    assert not index.covers(Subject(CLUB, "2", "Brighton"))
    assert source.choose(CLUB_DAY).key == "1"


def test_fixed_nation_subject_waits_for_complete_index():
    index, source = _fotmob(squads_per_run=1, subjects=("nation:ENG", "club:Boca Juniors"))
    index.refresh(NATION_DAY)
    assert source.choose(NATION_DAY) == Subject(CLUB, "1", "Boca Juniors")
    index.refresh(NATION_DAY)
    index.refresh(NATION_DAY)
    assert source.choose(NATION_DAY).ident == "nation:ENG"


def test_collect_sends_club_list_on_nation_day_with_partial_index():
    _, source = _fotmob(squads_per_run=1)
    stories = source.collect(NOON)
    assert len(stories) == 1 and stories[0].club == "Boca Juniors" and stories[0].nationality is None
    assert stories[0].talents_for_llm


# --- Transfermarkt: leitura das páginas ----------------------------------------------------------------------------

def _ranking_row(rank: int, pid: int, name: str, position: str, age: int, flags: list[tuple[str, int]],
                 club: tuple[str, int], value: str) -> str:
    """Linha do ranking «Most valuable players», com a mesma estrutura da página."""
    imgs = "<br/>".join(f'<img class="flaggenrahmen" title="{n}" src="https://x/flagge/verysmall/{i}.png"/>'
                        for n, i in flags)
    return (f'<tr class="odd"><td class="zentriert">{rank}</td><td class=""><table class="inline-table">'
            f'<tr><td rowspan="2"><img title="{name}"/></td><td class="hauptlink">'
            f'<a href="/x/profil/spieler/{pid}">{name}</a></td></tr><tr><td>{position}</td></tr></table></td>'
            f'<td class="zentriert">{age}</td><td class="zentriert">{imgs}</td>'
            f'<td class="zentriert"><a href="/c/startseite/verein/{club[1]}" title="{club[0]}"><img/></a></td>'
            f'<td class="rechts hauptlink"><a href="#">{value}</a></td></tr>')


def _squad_row(number: int, pid: int, name: str, position: str, born: str, age: int, flag: tuple[str, int],
               came_from: tuple[str, int], value: str) -> str:
    """Linha do plantel detalhado (com o número da camisola e o clube anterior, que não são o clube atual)."""
    return (f'<tr class="even"><td class="zentriert rueckennummer"><div>{number}</div></td><td class="posrela">'
            f'<table class="inline-table"><tr><td rowspan="2"></td><td class="hauptlink">'
            f'<a href="/x/profil/spieler/{pid}">{name}</a></td></tr><tr><td>{position}</td></tr></table></td>'
            f'<td class="zentriert">{born} ({age})</td><td class="zentriert"><img class="flaggenrahmen" '
            f'title="{flag[0]}" src="https://x/flagge/verysmall/{flag[1]}.png"/></td><td class="zentriert">1,80m</td>'
            f'<td class="zentriert"><a href="/p/startseite/verein/{came_from[1]}" title="{came_from[0]}"><img/></a>'
            f'</td><td class="rechts hauptlink"><a href="#">{value}</a></td></tr>')


def _page(rows: list[str]) -> str:
    """Página com a tabela de jogadores."""
    return f'<html><body><table class="items"><thead></thead><tbody>{"".join(rows)}</tbody></table></body></html>'


def test_parse_value_handles_millions_thousands_and_missing():
    assert parse_value("€80.00M") == 80_000_000
    assert parse_value("€500k") == 500_000
    assert parse_value("€1.20bn") == 1_200_000_000
    assert parse_value("-") == 0


def test_parse_ranking_row_reads_age_not_rank_and_first_nationality():
    html = _page([_ranking_row(1, 948294, "Nico Paz", "Attacking Midfield", 22, [("Argentina", 9), ("Spain", 157)],
                               ("Como 1907", 1047), "€80.00M")])
    [player] = parse_rows(html)
    assert (player.age, player.position, player.nationality, player.nationality_id) == (22, "AM", "Argentina", 9)
    assert (player.club, player.club_id, player.value) == ("Como 1907", 1047, 80_000_000)


def test_parse_squad_row_uses_page_club_and_age_in_parentheses():
    html = _page([_squad_row(3, 867137, "Alessandro Circati", "Centre-Back", "10/10/2003", 23, ("Australia", 12),
                             ("Parma Calcio 1913", 130), "€16.00M")])
    [player] = parse_rows(html, ("SL Benfica", 294, "/benfica/startseite/verein/294"))
    assert (player.age, player.position, player.club, player.club_id) == (23, "CB", "SL Benfica", 294)


def test_squad_path_from_club_page():
    assert squad_path("/como-1907/startseite/verein/1047") == "/como-1907/kader/verein/1047/plus/1"


# --- Transfermarkt: escolha e grupos -------------------------------------------------------------------------------

def _tm(pid: int, name: str, age: int, nat: tuple[str, int], club: tuple[str, int], value_m: float) -> TmPlayer:
    """Jogador do Transfermarkt de teste."""
    return TmPlayer(pid, name, age, "CM", nat[0], nat[1], club[0], club[1], f"/c/startseite/verein/{club[1]}",
                    int(value_m * 1_000_000))


ARG, JPN, ESP = ("Argentina", 9), ("Japan", 77), ("Spain", 157)
COMO, KASHIMA = ("Como 1907", 1047), ("Kashima Antlers", 2000)


class FakeTransfermarkt:
    """Cliente do Transfermarkt de teste: ranking mundial, rankings por nacionalidade/ano e plantéis."""

    def __init__(self) -> None:
        """Dados de duas nacionalidades e dois clubes; regista os pedidos feitos."""
        self.calls: list[tuple] = []
        self.argentina_u23 = [_tm(i, f"Arg {i}", 18 + i % 5, ARG, COMO, 40 - i) for i in range(6)]
        # Um jogador com a Argentina como segunda nacionalidade não entra na lista da Argentina.
        self.argentina_u23.append(_tm(50, "Second Nationality", 20, ESP, COMO, 90))
        self.argentina_2003 = [_tm(60, "Arg Twenty Three", 23, ARG, COMO, 35),
                               _tm(61, "Arg Twenty Two", 22, ARG, COMO, 30)]
        self.japan_u23 = [_tm(100 + i, f"Jpn {i}", 19 + i % 4, JPN, KASHIMA, 8 - i) for i in range(6)]

    def most_valuable(self, *, age_group=None, birth_year=None, nationality_id=None, page=1) -> list[TmPlayer]:
        """Página do ranking com os filtros dados."""
        self.calls.append(("ranking", age_group, birth_year, nationality_id, page))
        if nationality_id == 9:
            return self.argentina_u23 if age_group == "u23" else (self.argentina_2003 if birth_year == 2003 else [])
        if nationality_id == 77:
            return self.japan_u23 if age_group == "u23" else []
        return (self.argentina_u23 + self.japan_u23) if page == 1 else []

    def squad(self, club_path: str, club_name: str | None = None) -> list[TmPlayer]:
        """Plantel: os jogadores do clube em todos os rankings, mais um veterano."""
        self.calls.append(("squad", club_path))
        everyone = self.argentina_u23 + self.argentina_2003 + self.japan_u23
        club_id = int(club_path.rsplit("/", 1)[-1])
        return [p for p in everyone if p.club_id == club_id] + [_tm(999, "Veteran", 31, ESP, COMO, 50)]


def _transfermarkt(**overrides) -> tuple[FakeTransfermarkt, TransfermarktTalents, TalentListSource, dict]:
    """Fonte do Transfermarkt de teste, com o estado vazio."""
    meta: dict = {}
    settings = TalentSettings(ranking_pages=2, **overrides)
    client = FakeTransfermarkt()
    provider = TransfermarktTalents(client, meta, settings)
    return client, provider, TalentListSource(provider, meta, settings), meta


def test_tm_ranking_is_refreshed_once_per_period():
    client, provider, _, _ = _transfermarkt()
    provider.refresh(NATION_DAY)
    provider.refresh(NATION_DAY)
    assert len([c for c in client.calls if c[0] == "ranking"]) == 2   # 2 páginas, só na primeira vez


def test_tm_nation_list_includes_23_year_olds_and_only_sporting_nationality():
    _, provider, source, _ = _transfermarkt()
    provider.refresh(NATION_DAY)
    subject = source.choose(NATION_DAY)
    assert subject == Subject(NATION, "9", "Argentina")
    names = {t.name for t in provider.group(subject)}
    assert "Arg Twenty Three" in names and "Second Nationality" not in names
    assert "Arg Twenty Two" not in names        # 22 anos vem do escalão «Under 23», não do ano de nascimento
    assert provider.flag(subject) == "AR"


def test_tm_club_list_drops_players_over_max_age():
    _, provider, source, _ = _transfermarkt()
    provider.refresh(CLUB_DAY)
    subject = source.choose(CLUB_DAY)
    assert subject.name == "Como 1907"
    assert all(t.age <= 23 for t in provider.group(subject))
    assert "Veteran" not in {t.name for t in provider.group(subject)}


def test_tm_skips_weak_groups_and_recently_posted_subjects():
    _, provider, source, _ = _transfermarkt(min_market_value=5_000_000)
    provider.refresh(NATION_DAY)
    source.posted["nation:9"] = NATION_DAY.isoformat()      # Argentina já saiu
    # O Japão tem só 4 jogadores acima de €5M (menos de min_players): sai um clube.
    subject = source.choose(NATION_DAY)
    assert subject is not None and subject.kind == CLUB


def test_tm_story_does_not_share_players_with_llm():
    _, _, source, _ = _transfermarkt()
    [story] = source.collect(NOON)
    assert story.item.source == "Transfermarkt" and not story.talents_for_llm
    payload = Copywriter.facts_payload(story)
    assert payload["talents"] == [] and payload["talent_count"] == len(story.talents)
    assert not any(t.name in str(payload) for t in story.talents)
    assert [type(f) for f in allowed_formats(payload)] == [TalentListFormat]


def test_tm_failure_gives_no_list_and_keeps_running():
    class Broken(FakeTransfermarkt):
        def most_valuable(self, **kwargs):
            from u23scout.transfermarkt import TransfermarktError
            raise TransfermarktError("403")

    meta: dict = {}
    settings = TalentSettings(ranking_pages=1)
    source = TalentListSource(TransfermarktTalents(Broken(), meta, settings), meta, settings)
    assert source.collect(NOON) == []


def test_tm_source_drops_old_fotmob_index_but_keeps_posted_lists():
    meta = {"talents": {"players": {"1": {}}, "teams": {"2": {}}, "leagues": {"47": ""}, "posted": {"club:1": "x"}}}
    TransfermarktTalents(FakeTransfermarkt(), meta, TalentSettings())
    assert meta["talents"] == {"posted": {"club:1": "x"}}
