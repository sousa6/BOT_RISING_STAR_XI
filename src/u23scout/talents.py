"""Listas de talentos sub-23 de uma equipa ou de uma seleção (um post por dia).

Os dados vêm dos plantéis do FotMob das ligas configuradas: idade, posição, seleção e valor de mercado de cada
jogador. O índice é construído aos poucos (alguns plantéis por execução) e renovado semanalmente.

Cada dia, à hora configurada, escolhe-se o assunto (alternadamente um clube e uma seleção): o que tem o grupo de
sub-23 mais valioso entre os que não foram publicados nos últimos dias, ou o próximo da lista fixa, se houver uma.
Uma seleção junta jogadores de muitos clubes, por isso só há listas de seleções quando todos os plantéis do índice
já foram lidos; até lá, nos dias de seleção sai uma lista de clube (o plantel de um clube é sempre lido inteiro).
A lista leva os jogadores mais valiosos desse grupo (o valor de mercado é a medida de talento, igual para todos),
ordenados por idade, do mais novo para o mais velho, como nos posts da conta.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .analyst import StoryFacts, TalentEntry
from .countries import iso_code
from .fotmob import FotmobClient, FotmobError
from .players import PlayerLookup, age_on
from .sources import NewsItem

log = logging.getLogger(__name__)

CLUB, NATION = "club", "nation"


@dataclass(frozen=True)
class TalentSettings:
    """Configuração das listas de talentos (secção talents do config.yaml).

    Attributes:
        leagues: Ligas do FotMob cujos plantéis entram no índice.
        post_hour_utc: Hora (UTC) a partir da qual sai a lista do dia.
        max_age: Idade máxima (inclusive).
        min_players: Mínimo de jogadores para haver lista.
        max_players: Máximo de jogadores na lista.
        min_market_value: Valor de mercado mínimo (€) para entrar.
        repeat_after_days: Dias antes de repetir o mesmo assunto.
        squads_per_run: Plantéis lidos por execução (constrói e renova o índice aos poucos).
        refresh_days: Idade máxima de um plantel no índice.
        subjects: Lista fixa de assuntos, por ordem ("club:Liverpool", "nation:ARG"); vazia = escolha automática.
        max_attempts_per_day: Tentativas por dia (se o copy falhar), para não gastar o LLM sem fim.
    """

    leagues: tuple[int, ...] = ()
    post_hour_utc: int = 11
    max_age: int = 23
    min_players: int = 5
    max_players: int = 10
    min_market_value: int = 2_000_000
    repeat_after_days: int = 45
    squads_per_run: int = 3
    refresh_days: int = 7
    subjects: tuple[str, ...] = ()
    max_attempts_per_day: int = 3


@dataclass(frozen=True)
class Subject:
    """Assunto de uma lista: um clube (pelo id do FotMob) ou uma seleção (pelo trigrama)."""

    kind: str
    key: str
    name: str

    @property
    def ident(self) -> str:
        """Identificador estável ("club:8650", "nation:ARG")."""
        return f"{self.kind}:{self.key}"


class TalentIndex:
    """Índice de jogadores sub-23 dos plantéis das ligas configuradas, guardado no estado."""

    def __init__(self, client: FotmobClient, meta: dict, settings: TalentSettings) -> None:
        """Cria o índice.

        Args:
            client: Cliente do FotMob.
            meta: Secção "meta" do estado (o índice fica em meta["talents"]).
            settings: Configuração.
        """
        self.client = client
        self.settings = settings
        state = meta.setdefault("talents", {})
        self.leagues: dict[str, str] = state.setdefault("leagues", {})   # liga → dia em que leu as equipas
        self.teams: dict[str, dict] = state.setdefault("teams", {})      # equipa → {name, league, refreshed}
        self.players: dict[str, dict] = state.setdefault("players", {})  # jogador → dados (só sub-23)

    def refresh(self, today: date) -> None:
        """Atualiza as equipas das ligas (semanal) e alguns plantéis (os mais antigos primeiro). Nunca lança."""
        stale = (today - timedelta(days=self.settings.refresh_days)).isoformat()
        for league_id in self.settings.leagues:
            key = str(league_id)
            if self.leagues.get(key, "") > stale:
                continue
            try:
                teams = self.client.league_teams(league_id)
            except FotmobError as exc:
                log.warning("Equipas da liga %s indisponíveis: %s", league_id, exc)
                continue
            for team_id, name in teams:
                entry = self.teams.setdefault(str(team_id), {"refreshed": ""})
                entry.update({"name": name, "league": league_id})
            self.leagues[key] = today.isoformat()
        due = sorted((v.get("refreshed", ""), k) for k, v in self.teams.items() if v.get("refreshed", "") <= stale)
        for _, team_id in due[: self.settings.squads_per_run]:
            self._refresh_squad(team_id, today)

    def _refresh_squad(self, team_id: str, today: date) -> None:
        """Relê um plantel e substitui os seus jogadores sub-23 no índice."""
        try:
            squad = self.client.squad(int(team_id))
        except FotmobError as exc:
            log.warning("Plantel %s indisponível: %s", team_id, exc)
            self.teams[team_id]["refreshed"] = today.isoformat()  # tenta outra vez no próximo ciclo
            return
        for pid in [k for k, v in self.players.items() if v.get("team_id") == int(team_id)]:
            del self.players[pid]
        for player in squad:
            if player.age is not None and player.age <= self.settings.max_age:
                self.players[str(player.player_id)] = {
                    "name": player.name, "age": player.age, "pos": player.position, "cc": player.country_code,
                    "country": player.country, "team": player.team or self.teams[team_id].get("name"),
                    "team_id": int(team_id), "value": player.market_value or 0,
                }
        self.teams[team_id]["refreshed"] = today.isoformat()

    @property
    def complete(self) -> bool:
        """Se todas as equipas do índice já tiveram o plantel lido pelo menos uma vez.

        Só com o índice completo um grupo que junta jogadores de vários clubes (uma seleção) tem todos os seus
        jogadores; com um índice parcial ficariam de fora os dos clubes ainda por ler.
        """
        return bool(self.teams) and all(t.get("refreshed") for t in self.teams.values())

    def covers(self, subject: Subject) -> bool:
        """Se o índice tem todos os jogadores do assunto (o plantel do clube lido, ou o índice completo)."""
        if subject.kind == CLUB:
            return bool(self.teams.get(subject.key, {}).get("refreshed"))
        return self.complete

    def group(self, subject: Subject) -> list[dict]:
        """Jogadores sub-23 de um assunto, do mais valioso para o menos valioso."""
        if subject.kind == CLUB:
            members = [p for p in self.players.values() if str(p.get("team_id")) == subject.key]
        else:
            members = [p for p in self.players.values() if p.get("cc") == subject.key]
        eligible = [p for p in members if (p.get("value") or 0) >= self.settings.min_market_value]
        return sorted(eligible, key=lambda p: p.get("value") or 0, reverse=True)

    def subjects(self, kind: str) -> list[Subject]:
        """Todos os clubes ou todas as seleções presentes no índice."""
        if kind == CLUB:
            return [Subject(CLUB, team_id, t.get("name", "")) for team_id, t in self.teams.items() if t.get("name")]
        names = {p["cc"]: p.get("country") or p["cc"] for p in self.players.values() if p.get("cc")}
        return [Subject(NATION, cc, name) for cc, name in names.items()]

    def strength(self, subject: Subject) -> int:
        """Valor somado dos melhores sub-23 do assunto (para escolher o grupo mais forte)."""
        return sum(p.get("value") or 0 for p in self.group(subject)[: self.settings.max_players])


class TalentListSource:
    """Gera, uma vez por dia, a história da lista de talentos de um clube ou de uma seleção."""

    def __init__(self, index: TalentIndex, meta: dict, settings: TalentSettings,
                 lookup: PlayerLookup | None = None) -> None:
        """Cria a fonte.

        Args:
            index: Índice de jogadores sub-23.
            meta: Secção "meta" do estado (publicações anteriores).
            settings: Configuração.
            lookup: Pesquisa de fotos livres (Wikidata) para alguns jogadores da lista.
        """
        self.index = index
        self.settings = settings
        self.lookup = lookup
        state = meta.setdefault("talents", {})
        self.posted: dict[str, str] = state.setdefault("posted", {})     # assunto → dia da publicação
        self.attempts: dict[str, int] = state.setdefault("attempts", {})  # dia → tentativas
        self.state = state

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Atualiza o índice e devolve a lista do dia, se for altura e ainda não tiver saído. Nunca lança."""
        today = now.date()
        self.index.refresh(today)
        day = today.isoformat()
        if now.hour < self.settings.post_hour_utc or self.state.get("last_post") == day:
            return []
        if self.attempts.get(day, 0) >= self.settings.max_attempts_per_day:
            return []
        subject = self.choose(today)
        if subject is None:
            log.info("Listas de talentos: ainda não há nenhum grupo com %d+ jogadores", self.settings.min_players)
            return []
        count = self.attempts.get(day, 0) + 1
        self.attempts.clear()  # só interessa o contador de hoje
        self.attempts[day] = count
        return [self.build(subject, now)]

    def mark_posted(self, story: StoryFacts, now: datetime) -> None:
        """Regista a lista enviada (não se repete o assunto durante repeat_after_days)."""
        ident = story.item.uid.split("|", 1)[-1]
        self.posted[ident] = now.date().isoformat()
        self.state["last_post"] = now.date().isoformat()

    def choose(self, today: date) -> Subject | None:
        """Assunto do dia: o próximo da lista fixa, ou (alternando clube/seleção) o grupo mais forte por publicar."""
        recent = (today - timedelta(days=self.settings.repeat_after_days)).isoformat()
        fresh = [s for s in self._candidates(today)
                 if self.posted.get(s.ident, "") < recent and self.index.covers(s)]
        valid = [s for s in fresh if len(self.index.group(s)) >= self.settings.min_players]
        if not valid:
            return None
        if self.settings.subjects:
            return valid[0]
        return max(valid, key=self.index.strength)

    def _candidates(self, today: date) -> list[Subject]:
        """Assuntos possíveis hoje: os da lista fixa, por ordem, ou os do tipo do dia (clube ou seleção).

        Num dia de seleção com o índice ainda incompleto, os assuntos são os clubes (ver TalentIndex.complete).
        """
        if self.settings.subjects:
            found = []
            for entry in self.settings.subjects:
                kind, _, value = entry.partition(":")
                found += [s for s in self.index.subjects(kind.strip())
                          if value.strip().lower() in (s.key.lower(), s.name.lower())]
            return found
        kind = NATION if today.toordinal() % 2 and self.index.complete else CLUB
        return self.index.subjects(kind)

    def build(self, subject: Subject, now: datetime) -> StoryFacts:
        """História da lista: os mais valiosos do grupo, ordenados por idade (do mais novo ao mais velho)."""
        chosen = self.index.group(subject)[: self.settings.max_players]
        ordered = sorted(chosen, key=lambda p: (p["age"], -(p.get("value") or 0)))
        entries = [TalentEntry(name=p["name"], age=p["age"], position=p.get("pos"),
                               nationality_code=iso_code(p.get("cc")), club=p.get("team")) for p in ordered]
        entries = self._with_photos(entries, chosen, now.date())
        kind = "club" if subject.kind == CLUB else "national team"
        item = NewsItem(uid=f"talents-{now.date().isoformat()}|{subject.ident}",
                        title=f"U23 talents of {subject.name} ({kind})", link="", summary="", source="FotMob",
                        published=now)
        facts = [f"The best U{self.settings.max_age} players of {subject.name} ({kind}) by market value, "
                 "listed from the youngest to the oldest"]
        if subject.kind == NATION:
            facts.append(f"All of them represent {subject.name}; they play for different clubs")
        return StoryFacts(item=item, player_name=subject.name, category="talents", facts=facts, stats=[], score=10,
                          club=subject.name if subject.kind == CLUB else None,
                          nationality=subject.name if subject.kind == NATION else None,
                          nationality_code=iso_code(subject.key) if subject.kind == NATION else None,
                          event_date=now.date(), talents=entries)

    def _with_photos(self, entries: list[TalentEntry], by_value: list[dict], today: date) -> list[TalentEntry]:
        """Junta fotos livres (Wikidata) aos jogadores mais valiosos da lista; uma falha não impede a lista.

        A foto só é usada se a data de nascimento da Wikidata der a idade do FotMob (evita homónimos).
        """
        if not self.lookup:
            return entries
        wanted = {p["name"] for p in by_value[:4]}
        result = []
        for entry in entries:
            image = None
            if entry.name in wanted:
                info = self.lookup.lookup(entry.name, entry.club)
                if info and info.image_url and (info.birth_date is None
                                                or abs(age_on(info.birth_date, today) - entry.age) <= 1):
                    image = info.image_url
            result.append(TalentEntry(entry.name, entry.age, entry.position, entry.nationality_code, entry.club,
                                      image))
        return result
