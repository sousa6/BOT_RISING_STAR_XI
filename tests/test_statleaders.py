"""Testes dos líderes de estatísticas (statleaders.py), do formato do post e do limite de idade sub-24."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from u23scout.analyst import StoryFacts
from u23scout.copywriter import Copywriter
from u23scout.fotmob import SquadPlayer
from u23scout.pipeline import AgeVerifier
from u23scout.posts import FormatError, PostContext, StatLeaderFormat, allowed_formats
from u23scout.sources import NewsItem
from u23scout.statleaders import StatLeaderSettings, StatLeaderSource, format_value, is_rate_stat, parse_leaders

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _entry(header: str, stat: str, fmt: str, value: float, leader: tuple[int, str, int],
           second: tuple[int, float] | None = None, fractions: int = 1) -> dict:
    """Uma estatística da página /leagues/<id>/stats, com o líder e o 2.º classificado."""
    pid, name, team_id = leader
    top = {"id": pid, "name": name, "rank": 1, "ccode": "ESP", "teamId": team_id, "teamName": f"Team {team_id}",
           "value": value, "stat": {"name": stat, "value": value, "format": fmt, "fractions": fractions}}
    three = [top] + ([{"id": second[0], "rank": 2, "value": second[1]}] if second else [])
    return {"header": header, "participant": top, "topThree": three}


def _props(competition: str, entries: list[dict]) -> dict:
    """pageProps de uma página de estatísticas de uma liga."""
    return {"details": {"name": competition}, "stats": {"players": entries}}


class FakeFotmob:
    """Cliente do FotMob de teste: páginas de estatísticas, plantéis e páginas de jogadores."""

    def __init__(self, pages: dict[int, dict], ages: dict[int, int], minutes: dict[int, int]) -> None:
        """Guarda as páginas, as idades (por jogador) e os minutos na liga (por jogador)."""
        self.pages, self.ages, self.mins = pages, ages, minutes
        self.calls: list[str] = []

    def props(self, path: str) -> dict:
        """Página de estatísticas de uma liga ou página de um jogador."""
        self.calls.append(path)
        if path.startswith("/players/"):
            pid = int(path.split("/")[2])
            return {"data": {"mainLeague": {"leagueId": 87, "stats": [
                {"localizedTitleId": "minutes_played", "value": self.mins.get(pid, 0)}]}}}
        return self.pages[int(path.split("/")[2])]

    def squad(self, team_id: int) -> list[SquadPlayer]:
        """Plantel: todos os jogadores de teste dessa equipa."""
        self.calls.append(f"squad {team_id}")
        return [SquadPlayer(pid, f"P{pid}", age, "ESP", "Spain", "RW", f"Team {team_id}", team_id)
                for pid, age in self.ages.items() if pid // 100 == team_id]


YAMAL, ESPI, VETERAN, GUARD = (101, "Lamine Yamal", 1), (102, "Carlos Espí", 1), (201, "Old Striker", 2), \
    (301, "Young Keeper", 3)


def _source(entries: list[dict], ages: dict[int, int], minutes: dict[int, int] | None = None,
            **overrides) -> tuple[FakeFotmob, StatLeaderSource]:
    """Fonte de teste com uma liga (87) e o estado vazio."""
    client = FakeFotmob({87: _props("LaLiga", entries)}, ages, minutes or {})
    settings = StatLeaderSettings(leagues=(87,), excluded_stats=("yellow_card",), headline_stats=("goal_assist",),
                                  **overrides)
    return client, StatLeaderSource(client, {}, settings)


def test_format_value_follows_fotmob_format():
    assert format_value({"value": 82.5, "format": "percent", "fractions": 1}) == "82.5%"
    assert format_value({"value": 13, "format": "number", "fractions": 0}) == "13"
    assert format_value({"value": 0.4, "format": "fraction", "fractions": 2}) == "0.40"
    assert format_value({"value": 12394.2, "format": "meter", "fractions": 1}) == "12.4 km"
    assert format_value({"value": 36.2, "format": "kph", "fractions": 1}) == "36.2 km/h"


def test_parse_leaders_marks_ties_and_renames_top_scorer():
    _, leaders = parse_leaders(_props("LaLiga", [
        _entry("Top scorer", "goals", "number", 9, YAMAL, (999, 8), 0),
        _entry("Assists", "goal_assist", "number", 5, YAMAL, (999, 5), 0),
    ]))
    goals, assists = leaders
    assert goals.label == "Goals" and goals.sole
    assert not assists.sole                      # empatado com o 2.º: não é liderança


def test_rate_stats_are_per_90_percent_and_rating():
    assert is_rate_stat({"label": "Shots per 90"})
    assert is_rate_stat({"label": "Save percentage", "fmt": "percent"})
    assert is_rate_stat({"label": "FotMob rating", "stat": "rating"})
    assert not is_rate_stat({"label": "Chances created", "fmt": "number"})


def test_young_leader_of_several_stats_gives_one_story_with_age_limit_24():
    _, source = _source([
        _entry("Assists", "goal_assist", "number", 11, YAMAL, (999, 7), 0),
        _entry("Chances created", "total_att_assist", "number", 60, YAMAL, (999, 50), 0),
        _entry("Top scorer", "goals", "number", 15, VETERAN, (999, 10), 0),
    ], ages={101: 19, 201: 31})
    [story] = source.collect(NOW)
    assert story.player_name == "Lamine Yamal" and story.competition == "LaLiga"
    assert story.leads == [("Assists", "11"), ("Chances created", "60")]   # a principal primeiro
    assert (story.verified_age, story.age_source, story.age_limit) == (19, "FotMob", 24)


def test_24_year_old_counts_25_does_not():
    _, source = _source([
        _entry("Clean sheets", "clean_sheet", "number", 9, GUARD, (999, 7), 0),
        _entry("Top scorer", "goals", "number", 15, VETERAN, (999, 10), 0),
    ], ages={301: 24, 201: 25})
    assert [s.player_name for s in source.collect(NOW)] == ["Young Keeper"]


def test_excluded_and_tied_stats_never_give_a_post():
    _, source = _source([
        _entry("Yellow cards", "yellow_card", "number", 8, YAMAL, (999, 5), 0),
        _entry("Assists", "goal_assist", "number", 5, YAMAL, (999, 5), 0),
    ], ages={101: 19})
    assert source.collect(NOW) == []


def test_rate_stat_needs_minimum_league_minutes():
    entries = [_entry("Shots per 90", "total_scoring_att", "fraction", 13.4, ESPI, (999, 5.0)),
               _entry("Successful dribbles per 90", "won_contest", "fraction", 4.6, YAMAL, (999, 3.9))]
    _, source = _source(entries, ages={101: 19, 102: 21}, minutes={101: 1237, 102: 94})
    assert [s.player_name for s in source.collect(NOW)] == ["Lamine Yamal"]


def test_story_waits_for_minutes_before_leaving():
    entries = [_entry("Assists", "goal_assist", "number", 11, YAMAL, (999, 7), 0),
               _entry("Successful dribbles per 90", "won_contest", "fraction", 4.6, YAMAL, (999, 3.9))]
    _, source = _source(entries, ages={101: 19}, minutes={101: 1237}, players_per_run=0)
    assert source.collect(NOW) == []             # ainda sem os minutos: o post espera para sair completo
    source.settings = StatLeaderSettings(leagues=(87,), headline_stats=("goal_assist",))
    [story] = source.collect(NOW)
    assert len(story.leads) == 2


def test_posted_lead_is_not_repeated_until_lost_and_regained():
    client, source = _source([_entry("Assists", "goal_assist", "number", 11, YAMAL, (999, 7), 0)], ages={101: 19})
    [story] = source.collect(NOW)
    source.mark_posted(story, NOW)
    assert source.pending(NOW) == []
    # Outro jogador passa a liderar; quando o Yamal recupera a liderança, volta a sair.
    source._update("87", parse_leaders(_props("LaLiga", [
        _entry("Assists", "goal_assist", "number", 12, VETERAN, (101, 11), 0)]))[1])
    source._update("87", parse_leaders(_props("LaLiga", [
        _entry("Assists", "goal_assist", "number", 13, YAMAL, (201, 12), 0)]))[1])
    assert [s.player_name for s in source.pending(NOW)] == ["Lamine Yamal"]


def test_league_page_is_read_once_per_refresh_period():
    client, source = _source([_entry("Assists", "goal_assist", "number", 11, YAMAL, (999, 7), 0)], ages={101: 19})
    source.collect(NOW)
    source.collect(NOW)
    assert client.calls.count("/leagues/87/stats/x") == 1


# --- Post e idade ----------------------------------------------------------------------------------------------------

def test_stat_leader_post_lists_every_lead_and_is_the_only_format():
    ctx = PostContext(name="Lamine Yamal", age=19, position="RW", flag="🇪🇸", competition="LaLiga",
                      leads=(("Assists", "11"), ("Successful dribbles per 90", "4.6")))
    post = StatLeaderFormat().render({"emoji": "📊", "closer": "NOT NORMAL", "closer_emoji": "👽"}, ctx)
    assert post.text.startswith("🇪🇸📊 **LAMINE YAMAL (19, RW)** vs LaLiga:")
    assert "◉ Assists – 1st (11)" in post.text and "◉ Successful Dribbles per 90 – 1st (4.6)" in post.text
    story = StoryFacts(item=NewsItem(uid="x", title="t", link="", summary="", source="FotMob", published=NOW),
                       player_name="Y",
                       category="stats", facts=[], stats=[], score=9, leads=[("Assists", "11")])
    assert [type(f) for f in allowed_formats(Copywriter.facts_payload(story))] == [StatLeaderFormat]


class NoLookup:
    """Pesquisa da Wikidata de teste: nunca encontra ninguém."""

    def lookup(self, name, club=None):
        """Sem resultado."""
        return None


def _structured(age: int, limit: int | None) -> StoryFacts:
    """História com idade de fonte estruturada (FotMob) e, opcionalmente, o limite de uma liderança."""
    return StoryFacts(item=NewsItem(uid="x", title="t", link="", summary="", source="FotMob", published=NOW),
                       player_name="P",
                      category="stats", facts=[], stats=[], score=9, verified_age=age, age_source="FotMob",
                      age_limit=limit)


def test_age_verifier_accepts_24_only_for_leadership_stories():
    verifier = AgeVerifier(NoLookup(), max_age=23)
    assert verifier.apply(_structured(24, 24), date(2026, 12, 15))
    assert not verifier.apply(_structured(24, None), date(2026, 12, 15))
    assert not verifier.apply(_structured(25, 24), date(2026, 12, 15))


def test_news_leading_a_statistic_gets_the_sub24_limit():
    from u23scout.analyst import StoryAnalyst

    class FakeLLM:
        def __init__(self, leads: bool) -> None:
            self.leads = leads

        def json(self, system: str, user: str) -> dict:
            assert "aged 24 or" in system
            return {"sport": "football", "event_date": "2026-12-15", "is_current": True,
                    "is_young_player_story": True, "leads_statistic": self.leads, "player_name": "Joao Silva",
                    "age_in_text": 24, "category": "stats", "facts": ["1st in progressive carries (CIES)"],
                    "newsworthiness": 8}

    item = NewsItem(uid="n", title="CIES: Joao Silva leads", link="", summary="s", source="CIES", published=NOW)
    led = StoryAnalyst(FakeLLM(True), 23, lead_age=24).extract(item, "text", None, now=NOW)
    other = StoryAnalyst(FakeLLM(False), 23, lead_age=24).extract(item, "text", None, now=NOW)
    assert led.age_limit == 24 and other.age_limit is None


def test_configured_league_name_replaces_fotmob_name():
    client = FakeFotmob({40: _props("First Division A", [
        _entry("Assists", "goal_assist", "number", 9, YAMAL, (999, 5), 0)])}, {101: 19}, {})
    settings = StatLeaderSettings(leagues=(40,), league_names=((40, "Belgian Pro League"),))
    [story] = StatLeaderSource(client, {}, settings).collect(NOW)
    assert story.competition == "Belgian Pro League"


def test_config_accepts_league_ids_with_and_without_names():
    from u23scout.config import StatLeadersConfig
    cfg = StatLeadersConfig.from_dict({"enabled": True, "leagues": [47, {"id": 268, "name": "Brasileirão"}]})
    assert cfg.leagues == (47, 268) and cfg.league_names == ((268, "Brasileirão"),)


def _single(claim: str | None, competition: str = "Premier League", label: str = "Successful dribbles per 90"):
    """Post de uma liderança única com a frase dada."""
    ctx = PostContext(name="Jérémy Doku", age=24, position="LW", flag="🇧🇪", competition=competition,
                      leads=((label, "4.6"),))
    return StatLeaderFormat().render({"emoji": "⚡", "claim": claim, "closer": "BRILLIANT", "closer_emoji": "👏"}, ctx)


def test_single_lead_uses_claim_and_value_line():
    post = _single("is the player with the **MOST SUCCESSFUL DRIBBLES** per 90 in **the** Premier League")
    assert post.text == ("🇧🇪⚡ **JÉRÉMY DOKU (24)** is the player with the **MOST SUCCESSFUL DRIBBLES** per 90 in "
                         "**the** Premier League.\n\n**4.6** Successful Dribbles per 90.\n\nBRILLIANT 👏")


@pytest.mark.parametrize("claim", [
    None,                                                                      # sem frase
    "has the most dribbles per 90 in the Premier League",                      # não começa por "is the"
    "is the FASTEST U22 winger in the Premier League",                         # âmbito inventado (número)
    "is the player with the MOST SUCCESSFUL DRIBBLES in the WORLD",            # sem a liga
    "is the BEST WINGER in the Premier League",                                # sem a estatística
])
def test_single_lead_claim_is_validated(claim):
    with pytest.raises(FormatError):
        _single(claim)


@pytest.mark.parametrize(("claim", "competition", "label"), [
    ("is the player with the **MOST SUCCESSFUL DRIBBLES** per 90 in **Ligue 1**", "Ligue 1",
     "Successful dribbles per 90"),                                            # caso real (Martial Godo)
    ("is the player with the MOST PENALTIES WON in Ligue 1", "Ligue 1", "Penalties won"),
    ("is the defender with the MOST CLEARANCES per 90 in the 2. BUNDESLIGA", "2. Bundesliga", "Clearances per 90"),
    ("is the J1 League's player with the MOST ASSISTS", "J1 League", "Assists"),
    ("is the player who won the MOST POSSESSION in the FINAL 3RD, per 90, in the Premier League", "Premier League",
     "Possession won final 3rd per 90"),                                       # números do rótulo, noutra ordem
    ("is the player with the MOST GOALS from outside the 18-yard box in LaLiga 2", "LaLiga 2",
     "Goals from outside 18-yard box"),
])
def test_claim_accepts_numbers_of_the_league_and_of_the_statistic(claim, competition, label):
    assert claim in _single(claim, competition, label).text


@pytest.mark.parametrize(("claim", "competition", "label"), [
    ("is the U21 player with the MOST PENALTIES WON in Ligue 1", "Ligue 1", "Penalties won"),
    ("is the player with the MOST PENALTIES WON (1) in Ligue 1", "Ligue 1", "Penalties won"),   # o "1" da liga, solto
    ("is the player with the MOST PENALTIES WON in Ligue 10", "Ligue 1", "Penalties won"),
    ("is the player with the MOST PENALTIES WON per 90 in Ligue 1", "Ligue 1", "Penalties won"),  # não é por 90
    ("is the player with the MOST CLEARANCES (90) in the 2. Bundesliga", "2. Bundesliga", "Clearances per 90"),
    ("is the player with the MOST CLEARANCES per 90, 9.1, in the 2. Bundesliga", "2. Bundesliga",
     "Clearances per 90"),
    ("is the UNDER-23 with the MOST ASSISTS in the J1 League", "J1 League", "Assists"),
])
def test_claim_still_rejects_every_other_number(claim, competition, label):
    with pytest.raises(FormatError, match="must not contain numbers"):
        _single(claim, competition, label)


def test_leader_payload_gives_the_league_name_the_claim_must_use():
    _, source = _source([_entry("Assists", "goal_assist", "number", 11, YAMAL, (999, 7), 0)], ages={101: 19})
    [story] = source.collect(NOW)
    assert Copywriter.facts_payload(story)["competition"] == "LaLiga"


def test_lower_is_better_stats_say_lowest_not_most():
    _, source = _source([_entry("Goals conceded per 90", "goals_conceded", "fraction", 0.7, GUARD, (999, 0.9)),
                         _entry("Clean sheets", "clean_sheet", "number", 9, GUARD, (999, 7), 0)],
                        ages={301: 24}, minutes={301: 1350})
    [story] = source.collect(NOW)
    assert any(f.startswith("Lowest Goals conceded per 90 in the LaLiga") for f in story.facts)
    assert any(f.startswith("Most Clean sheets in the LaLiga") for f in story.facts)


def test_credit_goes_after_a_short_value_line_but_before_a_closer():
    from u23scout.copywriter import apply_credit
    value_last = "HEAD is the player with the MOST X in the Premier League.\n\n**47** Chances Created."
    assert apply_credit(value_last, "FotMob").endswith("**47** Chances Created.\n\n[FotMob]")
    with_closer = value_last + "\n\nBRILLIANT 👏"
    assert apply_credit(with_closer, "FotMob").endswith("Chances Created.\n\n[FotMob]\n\nBRILLIANT 👏")
