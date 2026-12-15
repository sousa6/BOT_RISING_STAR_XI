"""Líderes de estatísticas das ligas (FotMob): um post quando um jogador sub-24 passa a liderar uma estatística.

A página de estatísticas de cada liga (``/leagues/<id>/stats/x``) traz, para cada uma das ~48 estatísticas da
época, o 1.º classificado e os três primeiros. O próprio FotMob só põe nos rankings quem jogou pelo menos metade
dos jogos (e 90 minutos nas estatísticas por 90), por isso não há líderes de amostras pequenas.

Regras (iguais para todas as ligas e estatísticas):

- só conta o 1.º lugar isolado: empatado com o 2.º não é liderança;
- ficam de fora as estatísticas da lista ``excluded_stats`` (negativas, como cartões e faltas, ou que não medem
  talento, como os minutos jogados);
- a idade (e a posição) vêm do plantel do FotMob e têm de ser até ``max_age`` (24: sub-24, 24 incluído);
- nas estatísticas de taxa (por 90, percentagens, nota média) o jogador tem de ter pelo menos
  ``min_minutes_rate_stats`` minutos na liga (página do jogador): o FotMob só exige ter jogado metade dos jogos,
  e um suplente com poucos minutos chega a liderar os remates por 90;
- cada liderança sai uma vez: enquanto o jogador continuar a liderar, não se repete; se a perder e a voltar a
  ganhar, sai outra vez;
- as estatísticas que o mesmo jogador lidera na mesma liga saem juntas, num só post.

As lideranças por publicar ficam no estado e voltam em cada execução até serem enviadas (não há limite próprio:
só o limite geral de notificações por execução).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .analyst import StoryFacts
from .countries import iso_code
from .fotmob import FotmobClient, FotmobError
from .sources import NewsItem

log = logging.getLogger(__name__)

# Títulos do FotMob que não são o nome da estatística ("Top scorer" é o ranking dos golos).
LABELS = {"goals": "Goals"}


@dataclass(frozen=True)
class StatLeaderSettings:
    """Configuração dos líderes de estatísticas (secção stat_leaders do config.yaml).

    Attributes:
        leagues: Ligas do FotMob a seguir.
        max_age: Idade máxima do líder (inclusive).
        excluded_stats: Estatísticas do FotMob que nunca dão post (nomes internos, ex.: "yellow_card").
        headline_stats: Estatísticas principais (golos, assistências, nota…): dão mais relevância ao post.
        refresh_hours: Horas até voltar a ler a página de estatísticas de uma liga.
        leagues_per_run: Páginas de estatísticas lidas por execução.
        squads_per_run: Plantéis lidos por execução para saber a idade e a posição dos líderes.
        age_cache_days: Dias em que a idade lida num plantel continua válida.
        league_names: Nome de cada liga nos posts (id → nome, ex.: 40 → "Belgian Pro League"); sem nome, fica o
            do FotMob ("First Division A").
        min_minutes_rate_stats: Minutos mínimos na liga para liderar uma estatística de taxa.
        players_per_run: Páginas de jogadores lidas por execução (minutos na liga).
        minutes_cache_days: Dias em que os minutos lidos continuam válidos.
    """

    leagues: tuple[int, ...] = ()
    max_age: int = 24
    excluded_stats: tuple[str, ...] = ()
    headline_stats: tuple[str, ...] = ()
    refresh_hours: int = 12
    leagues_per_run: int = 3
    squads_per_run: int = 6
    age_cache_days: int = 7
    league_names: tuple[tuple[int, str], ...] = ()
    min_minutes_rate_stats: int = 450
    players_per_run: int = 10
    minutes_cache_days: int = 2


def is_rate_stat(lead: dict) -> bool:
    """Se a estatística é uma taxa (por 90, percentagem ou nota média), que precisa de um mínimo de minutos."""
    label = str(lead.get("label", "")).lower()
    return "per 90" in label or lead.get("fmt") == "percent" or lead.get("stat") == "rating"


def league_minutes(props: dict, league: str) -> int | None:
    """Minutos do jogador na liga, a partir da página do jogador (só se for a liga principal dele na época)."""
    main = ((props.get("data") or {}).get("mainLeague")) or {}
    if str(main.get("leagueId")) != league:
        return None
    for stat in main.get("stats") or []:
        if stat.get("localizedTitleId") == "minutes_played" and isinstance(stat.get("value"), int | float):
            return int(stat["value"])
    return None


@dataclass(frozen=True)
class StatLeader:
    """Líder de uma estatística numa liga.

    Attributes:
        stat: Nome interno da estatística ("won_contest").
        label: Nome da estatística como o FotMob a mostra ("Successful dribbles per 90").
        player_id: Id do jogador no FotMob.
        name: Nome do jogador.
        country_code: Trigrama da seleção ("ESP").
        team_id: Id da equipa no FotMob.
        team: Nome da equipa.
        value: Valor já formatado para o post ("4.6", "82.5%", "36.2 km/h").
        sole: Se lidera sozinho (sem empate com o 2.º).
        fmt: Formato do valor no FotMob ("number", "fraction", "percent"…).
        lower_better: Se o 1.º é quem tem o valor mais baixo (ex.: golos sofridos por 90), visto pela ordem do top 3.
    """

    stat: str
    label: str
    player_id: int
    name: str
    country_code: str | None
    team_id: int | None
    team: str | None
    value: str
    sole: bool
    fmt: str = ""
    lower_better: bool = False


def format_value(stat: dict) -> str:
    """Valor de uma estatística do FotMob formatado para o post, segundo o formato que o FotMob indica."""
    value = stat.get("value")
    if not isinstance(value, int | float):
        return str(value or "")
    fmt, digits = stat.get("format"), int(stat.get("fractions") or 0)
    if fmt == "meter" and value >= 1000:
        return f"{value / 1000:.1f} km"
    text = f"{value:.{digits}f}" if digits else f"{round(value)}"
    return {"percent": f"{text}%", "kph": f"{text} km/h", "meter": f"{text} m"}.get(fmt, text)


def _num(value: object) -> float:
    """Valor numérico (0 se não for um número)."""
    return float(value) if isinstance(value, int | float) else 0.0


def parse_leaders(props: dict) -> tuple[str, list[StatLeader]]:
    """Nome da liga e líderes de cada estatística de jogadores (pageProps de /leagues/<id>/stats/x)."""
    competition = str((props.get("details") or {}).get("name") or "")
    leaders = []
    for entry in ((props.get("stats") or {}).get("players") or []):
        top = entry.get("participant") or {}
        stat = top.get("stat") or {}
        if top.get("id") is None or not stat.get("name"):
            continue
        three = entry.get("topThree") or []
        second = next((p for p in three if p.get("id") != top.get("id")), None)
        sole = top.get("rank") == 1 and (second is None or second.get("value") != top.get("value"))
        lower = second is not None and _num(second.get("value")) > _num(top.get("value"))
        name = str(stat["name"])
        leaders.append(StatLeader(
            stat=name, label=LABELS.get(name) or str(entry.get("header") or name), player_id=int(top["id"]),
            name=str(top.get("name") or ""), country_code=top.get("ccode"), team_id=top.get("teamId"),
            team=top.get("teamName"), value=format_value(stat), sole=sole, fmt=str(stat.get("format") or ""),
            lower_better=lower,
        ))
    return competition, leaders


class StatLeaderSource:
    """Lê os líderes das ligas configuradas e devolve as lideranças sub-24 por publicar, uma história por jogador."""

    def __init__(self, client: FotmobClient, meta: dict, settings: StatLeaderSettings) -> None:
        """Cria a fonte.

        Args:
            client: Cliente do FotMob.
            meta: Secção "meta" do estado (líderes, idades e publicações ficam em meta["stat_leaders"]).
            settings: Configuração.
        """
        self.client = client
        self.settings = settings
        state = meta.setdefault("stat_leaders", {})
        self.checked: dict[str, str] = state.setdefault("checked", {})   # liga → última leitura (ISO)
        self.leagues: dict[str, str] = state.setdefault("leagues", {})   # liga → nome
        self.leaders: dict[str, dict] = state.setdefault("leaders", {})  # "liga|estatística" → líder
        self.ages: dict[str, dict] = state.setdefault("ages", {})        # jogador → {age, pos, on}
        self.posted: dict[str, str] = state.setdefault("posted", {})     # "liga|estatística|jogador" → dia
        self.minutes: dict[str, dict] = state.setdefault("minutes", {})  # "liga|jogador" → {min, on}
        self._keys: dict[str, list[str]] = {}                            # história → lideranças que publica

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Atualiza algumas ligas e idades e devolve as lideranças por publicar. Nunca lança."""
        self._refresh_leagues(now)
        self._refresh_ages(now.date())
        self._refresh_minutes(now.date())
        return self.pending(now)

    def mark_posted(self, story: StoryFacts, now: datetime) -> None:
        """Regista as lideranças publicadas nesta história (não se repetem enquanto se mantiverem)."""
        for key in self._keys.get(story.item.uid, []):
            self.posted[key] = now.date().isoformat()

    def _refresh_leagues(self, now: datetime) -> None:
        """Relê as páginas de estatísticas mais antigas (até leagues_per_run) e atualiza os líderes."""
        stale = (now - timedelta(hours=self.settings.refresh_hours)).isoformat()
        due = sorted((self.checked.get(str(lg), ""), lg) for lg in self.settings.leagues
                     if self.checked.get(str(lg), "") <= stale)
        for _, league in due[: self.settings.leagues_per_run]:
            try:
                competition, leaders = parse_leaders(self.client.props(f"/leagues/{league}/stats/x"))
            except FotmobError as exc:
                log.warning("Estatísticas da liga %s indisponíveis: %s", league, exc)
                continue
            self.checked[str(league)] = now.isoformat()
            self.leagues[str(league)] = competition
            self._update(str(league), leaders)

    def _update(self, league: str, leaders: list[StatLeader]) -> None:
        """Guarda os líderes de uma liga; quando o líder de uma estatística muda, a liderança antiga é esquecida."""
        for leader in leaders:
            key = f"{league}|{leader.stat}"
            old = self.leaders.get(key)
            if old and old.get("player_id") != leader.player_id:
                self.posted.pop(f"{key}|{old['player_id']}", None)  # se a recuperar, volta a sair
            self.leaders[key] = {
                "stat": leader.stat, "label": leader.label, "player_id": leader.player_id, "name": leader.name,
                "cc": leader.country_code, "team_id": leader.team_id, "team": leader.team, "value": leader.value,
                "sole": leader.sole, "fmt": leader.fmt, "low": leader.lower_better,
            }

    def _candidates(self) -> list[tuple[str, dict]]:
        """Lideranças que podem dar post: 1.º isolado, estatística permitida e ainda por publicar."""
        excluded = set(self.settings.excluded_stats)
        return [(key, lead) for key, lead in self.leaders.items()
                if lead.get("sole") and lead.get("stat") not in excluded
                and f"{key}|{lead['player_id']}" not in self.posted]

    def _refresh_ages(self, today: date) -> None:
        """Lê os plantéis das equipas dos candidatos sem idade conhecida (até squads_per_run)."""
        stale = (today - timedelta(days=self.settings.age_cache_days)).isoformat()
        teams = []
        for _, lead in self._candidates():
            known = self.ages.get(str(lead["player_id"]))
            if (not known or known.get("on", "") < stale) and lead.get("team_id") and lead["team_id"] not in teams:
                teams.append(lead["team_id"])
        for team_id in teams[: self.settings.squads_per_run]:
            try:
                squad = self.client.squad(int(team_id))
            except FotmobError as exc:
                log.warning("Plantel %s indisponível: %s", team_id, exc)
                continue
            for player in squad:
                if player.age is not None:
                    self.ages[str(player.player_id)] = {"age": player.age, "pos": player.position,
                                                        "on": today.isoformat()}

    def _young(self, lead: dict) -> bool:
        """Se a idade do líder é conhecida e até max_age."""
        age = (self.ages.get(str(lead["player_id"])) or {}).get("age")
        return age is not None and age <= self.settings.max_age

    def _refresh_minutes(self, today: date) -> None:
        """Lê os minutos na liga dos líderes jovens de estatísticas de taxa (até players_per_run páginas)."""
        stale = (today - timedelta(days=self.settings.minutes_cache_days)).isoformat()
        wanted = []
        for key, lead in self._candidates():
            mkey = f"{key.split('|', 1)[0]}|{lead['player_id']}"
            known = self.minutes.get(mkey)
            if is_rate_stat(lead) and self._young(lead) and (not known or known.get("on", "") < stale) \
                    and mkey not in wanted:
                wanted.append(mkey)
        for mkey in wanted[: self.settings.players_per_run]:
            league, pid = mkey.split("|", 1)
            try:
                minutes = league_minutes(self.client.props(f"/players/{pid}/x"), league)
            except FotmobError as exc:
                log.warning("Página do jogador %s indisponível: %s", pid, exc)
                continue
            self.minutes[mkey] = {"min": minutes, "on": today.isoformat()}

    def _qualifies(self, league: str, lead: dict) -> bool | None:
        """Se a liderança conta: True, False, ou None se ainda faltam os minutos (estatística de taxa)."""
        if not is_rate_stat(lead):
            return True
        known = self.minutes.get(f"{league}|{lead['player_id']}")
        if known is None:
            return None
        return (known.get("min") or 0) >= self.settings.min_minutes_rate_stats

    def pending(self, now: datetime) -> list[StoryFacts]:
        """Histórias das lideranças por publicar de jogadores até max_age (uma por jogador e liga)."""
        grouped: dict[tuple[str, int], list[tuple[str, dict]]] = defaultdict(list)
        waiting: set[tuple[str, int]] = set()
        for key, lead in self._candidates():
            if not self._young(lead):
                continue
            group = (key.split("|", 1)[0], lead["player_id"])
            verdict = self._qualifies(group[0], lead)
            if verdict is None:
                waiting.add(group)  # o post sai junto, quando houver os minutos
            elif verdict:
                grouped[group].append((key, lead))
        return [self._story(league, entries, now) for (league, pid), entries in grouped.items()
                if (league, pid) not in waiting]

    @staticmethod
    def _fact(lead: dict, competition: str) -> str:
        """Facto de uma liderança, com as palavras que o post pode usar ("most"/"lowest", "best in the league")."""
        label = lead["label"]
        amount = f"Lowest {label}" if lead.get("low") else f"Most {label}"
        return (f"{amount} in the {competition} this season: {lead['value']}. {lead['name']} ranks 1st of all players "
                f"in {label} (best in the league), according to FotMob")

    def _story(self, league: str, entries: list[tuple[str, dict]], now: datetime) -> StoryFacts:
        """História de um jogador que lidera uma ou mais estatísticas de uma liga."""
        headline = set(self.settings.headline_stats)
        entries = sorted(entries, key=lambda e: (e[1]["stat"] not in headline, e[1]["label"]))
        lead = entries[0][1]
        info = self.ages[str(lead["player_id"])]
        competition = dict(self.settings.league_names).get(int(league)) or self.leagues.get(league) or league
        leads = [(e["label"], e["value"]) for _, e in entries]
        uid = f"statleaders-{league}-{lead['player_id']}-{now.date().isoformat()}"
        self._keys[uid] = [f"{key}|{e['player_id']}" for key, e in entries]
        bonus = 1 if any(e["stat"] in headline for _, e in entries) else 0
        facts = [self._fact(e, competition) for _, e in entries]
        item = NewsItem(uid=uid, title=f"{lead['name']} leads the {competition} in {len(leads)} stat(s)", link="",
                        summary="", source="FotMob", published=now)
        return StoryFacts(
            item=item, player_name=lead["name"], category="stats", facts=facts, stats=leads,
            score=min(10, 7 + len(leads) + bonus), club=lead.get("team"), nationality_code=iso_code(lead.get("cc")),
            position=info.get("pos"), competition=competition, credit="FotMob", event_date=now.date(),
            verified_age=info["age"], age_source="FotMob", age_limit=self.settings.max_age, leads=leads,
        )
