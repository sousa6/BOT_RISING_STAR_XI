"""Listas de talentos sub-23 de uma equipa ou de uma seleção (um post por dia).

Os dados vêm de uma fonte (``TalentProvider``): o Transfermarkt, por omissão, ou o índice de plantéis do FotMob
(ver ``talent_providers``). A fonte diz que clubes e seleções há, quão forte é o grupo de sub-23 de cada um e quais
são os seus jogadores (idade, posição, nacionalidade, clube e valor de mercado).

Cada dia, à hora configurada, escolhe-se o assunto (alternadamente um clube e uma seleção): o que tem o grupo de
sub-23 mais valioso entre os que não foram publicados nos últimos dias, ou o próximo da lista fixa, se houver uma.
Um assunto só é escolhido se a fonte tiver todos os seus jogadores (``TalentProvider.covers``); se não houver
nenhuma seleção nessas condições, sai uma lista de clube.
A lista leva os jogadores mais valiosos desse grupo (o valor de mercado é a medida de talento, igual para todos),
ordenados por idade, do mais novo para o mais velho, como nos posts da conta.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .analyst import StoryFacts, TalentEntry
from .backoff import CopyBackoff
from .players import PlayerLookup, age_on
from .sources import NewsItem

log = logging.getLogger(__name__)

CLUB, NATION = "club", "nation"


@dataclass(frozen=True)
class TalentSettings:
    """Configuração das listas de talentos (secção talents do config.yaml).

    Attributes:
        source: Fonte dos dados: "transfermarkt" (por omissão) ou "fotmob".
        leagues: Ligas do FotMob cujos plantéis entram no índice (só fotmob).
        post_hour_utc: Hora (UTC) a partir da qual sai a lista do dia.
        max_age: Idade máxima (inclusive).
        min_players: Mínimo de jogadores para haver lista.
        max_players: Máximo de jogadores na lista.
        min_market_value: Valor de mercado mínimo (€) para entrar.
        repeat_after_days: Dias antes de repetir o mesmo assunto.
        squads_per_run: Plantéis lidos por execução (só fotmob: constrói e renova o índice aos poucos).
        refresh_days: Dias até renovar os dados que servem para escolher o assunto (índice ou ranking).
        ranking_pages: Páginas (25 jogadores cada) do ranking de sub-23 do Transfermarkt (só transfermarkt).
        max_subject_checks: Assuntos verificados por dia, dos mais fortes para os mais fracos, até um ter
            jogadores suficientes (cada verificação pode ler páginas da fonte).
        subjects: Lista fixa de assuntos, por ordem ("club:Liverpool", "nation:Argentina"); vazia = escolha
            automática.
        max_attempts_per_day: Tentativas por dia (se o copy falhar), para não gastar o LLM sem fim.
    """

    source: str = "transfermarkt"
    leagues: tuple[int, ...] = ()
    post_hour_utc: int = 11
    max_age: int = 23
    min_players: int = 5
    max_players: int = 10
    min_market_value: int = 2_000_000
    repeat_after_days: int = 45
    squads_per_run: int = 3
    refresh_days: int = 7
    ranking_pages: int = 8
    max_subject_checks: int = 3
    subjects: tuple[str, ...] = ()
    max_attempts_per_day: int = 3


@dataclass(frozen=True)
class Subject:
    """Assunto de uma lista: um clube ou uma seleção, pelo identificador da fonte."""

    kind: str
    key: str
    name: str

    @property
    def ident(self) -> str:
        """Identificador estável ("club:8650", "nation:9")."""
        return f"{self.kind}:{self.key}"


@dataclass(frozen=True)
class Talent:
    """Um jogador sub-23 de um grupo, já com os códigos prontos para o post.

    Attributes:
        name: Nome.
        age: Idade.
        position: Posição curta (CB, RW…).
        flag_code: Código ISO da bandeira da nacionalidade desportiva ("AR", "GB-ENG").
        club: Clube atual.
        value: Valor de mercado em euros.
    """

    name: str
    age: int
    position: str | None
    flag_code: str | None
    club: str | None
    value: int


class TalentProvider(ABC):
    """Fonte dos dados das listas: assuntos possíveis, força de cada grupo e os seus jogadores."""

    #: Nome da fonte (aparece como fonte da história).
    source_name: str = ""
    #: Se os dados podem seguir para o LLM (o Transfermarkt proíbe o uso do seu conteúdo com IA).
    shares_with_llm: bool = True

    def __init__(self, settings: TalentSettings) -> None:
        """Guarda a configuração."""
        self.settings = settings

    @abstractmethod
    def refresh(self, today: date) -> None:
        """Atualiza os dados que servem para escolher o assunto. Nunca lança."""

    @abstractmethod
    def subjects(self, kind: str) -> list[Subject]:
        """Todos os clubes (CLUB) ou todas as seleções (NATION) conhecidos."""

    @abstractmethod
    def covers(self, subject: Subject) -> bool:
        """Se a fonte consegue dar todos os jogadores sub-23 do assunto (sem deixar ninguém de fora)."""

    @abstractmethod
    def strength(self, subject: Subject) -> int:
        """Estimativa barata da força do grupo de sub-23 (para ordenar os assuntos, sem pedidos à fonte)."""

    @abstractmethod
    def members(self, subject: Subject) -> list[Talent]:
        """Jogadores do assunto até à idade máxima (pode ler páginas da fonte). Nunca lança."""

    @abstractmethod
    def flag(self, subject: Subject) -> str | None:
        """Código ISO da bandeira de uma seleção."""

    def group(self, subject: Subject) -> list[Talent]:
        """Jogadores elegíveis do assunto (idade e valor mínimo), do mais valioso para o menos valioso."""
        eligible = [t for t in self.members(subject)
                    if t.age <= self.settings.max_age and t.value >= self.settings.min_market_value]
        return sorted(eligible, key=lambda t: t.value, reverse=True)


class TalentListSource:
    """Gera, uma vez por dia, a história da lista de talentos de um clube ou de uma seleção."""

    def __init__(self, provider: TalentProvider, meta: dict, settings: TalentSettings,
                 lookup: PlayerLookup | None = None) -> None:
        """Cria a fonte.

        Args:
            provider: Fonte dos dados (Transfermarkt ou FotMob).
            meta: Secção "meta" do estado (publicações anteriores).
            settings: Configuração.
            lookup: Pesquisa de fotos livres (Wikidata) para alguns jogadores da lista.
        """
        self.provider = provider
        self.settings = settings
        self.lookup = lookup
        self.backoff = CopyBackoff(meta)
        state = meta.setdefault("talents", {})
        self.posted: dict[str, str] = state.setdefault("posted", {})     # assunto → dia da publicação
        self.attempts: dict[str, int] = state.setdefault("attempts", {})  # dia → tentativas
        self.state = state

    def collect(self, now: datetime) -> list[StoryFacts]:
        """Atualiza os dados e devolve a lista do dia, se for altura e ainda não tiver saído. Nunca lança."""
        today = now.date()
        self.provider.refresh(today)
        day = today.isoformat()
        if now.hour < self.settings.post_hour_utc or self.state.get("last_post") == day:
            return []
        if self.attempts.get(day, 0) >= self.settings.max_attempts_per_day:
            return []
        count = self.attempts.get(day, 0) + 1
        self.attempts.clear()  # só interessa o contador de hoje
        self.attempts[day] = count
        subject = self.choose(today, now)
        if subject is None:
            log.info("Listas de talentos: nenhum grupo com %d+ jogadores", self.settings.min_players)
            return []
        return [self.build(subject, now)]

    def mark_posted(self, story: StoryFacts, now: datetime) -> None:
        """Regista a lista enviada (não se repete o assunto durante repeat_after_days)."""
        ident = story.item.uid.split("|", 1)[-1]
        self.posted[ident] = now.date().isoformat()
        self.state["last_post"] = now.date().isoformat()

    def choose(self, today: date, now: datetime | None = None) -> Subject | None:
        """Assunto do dia: o primeiro, por ordem, com jogadores suficientes.

        A ordem é a da lista fixa ou, sem ela, do grupo mais forte para o mais fraco (do tipo do dia). Só se
        verificam os max_subject_checks primeiros, porque cada verificação pode ler páginas da fonte. Num dia de
        seleção sem nenhuma seleção possível, tenta-se um clube. Com ``now``, ficam de fora os assuntos à espera
        depois de um copy falhado: as tentativas seguintes do dia vão para outro assunto.
        """
        kinds = [NATION, CLUB] if today.toordinal() % 2 else [CLUB]
        for kind in ([None] if self.settings.subjects else kinds):
            subject = self._first_valid(self._ordered(today, kind, now))
            if subject is not None:
                return subject
        return None

    def _ordered(self, today: date, kind: str | None, now: datetime | None = None) -> list[Subject]:
        """Assuntos possíveis, pela ordem em que são tentados (sem os publicados há pouco nem os que esperam)."""
        recent = (today - timedelta(days=self.settings.repeat_after_days)).isoformat()
        if kind is None:
            found = []
            for entry in self.settings.subjects:
                entry_kind, _, value = entry.partition(":")
                found += [s for s in self.provider.subjects(entry_kind.strip())
                          if value.strip().lower() in (s.key.lower(), s.name.lower())]
        else:
            found = sorted(self.provider.subjects(kind), key=self.provider.strength, reverse=True)
        return [s for s in found if self.posted.get(s.ident, "") < recent and self.provider.covers(s)
                and not (now and self.backoff.waiting(self._uid(s, today), now))]

    @staticmethod
    def _uid(subject: Subject, today: date) -> str:
        """Identificador da lista de um assunto num dia (mark_posted lê o assunto a seguir a "|")."""
        return f"talents-{today.isoformat()}|{subject.ident}"

    def _first_valid(self, ordered: list[Subject]) -> Subject | None:
        """Primeiro assunto com min_players jogadores elegíveis, entre os max_subject_checks primeiros."""
        for subject in ordered[: self.settings.max_subject_checks]:
            if len(self.provider.group(subject)) >= self.settings.min_players:
                return subject
        return None

    def build(self, subject: Subject, now: datetime) -> StoryFacts:
        """História da lista: os mais valiosos do grupo, ordenados por idade (do mais novo ao mais velho)."""
        chosen = self.provider.group(subject)[: self.settings.max_players]
        ordered = sorted(chosen, key=lambda t: (t.age, -t.value))
        entries = [TalentEntry(name=t.name, age=t.age, position=t.position, nationality_code=t.flag_code,
                               club=t.club) for t in ordered]
        entries = self._with_photos(entries, chosen, now.date())
        kind = "club" if subject.kind == CLUB else "national team"
        item = NewsItem(uid=self._uid(subject, now.date()),
                        title=f"U23 talents of {subject.name} ({kind})", link="",
                        summary="", source=self.provider.source_name, published=now)
        facts = [f"The best U{self.settings.max_age} players of {subject.name} ({kind}) by market value, "
                 "listed from the youngest to the oldest"]
        if subject.kind == NATION:
            facts.append(f"All of them represent {subject.name}; they play for different clubs")
        return StoryFacts(item=item, player_name=subject.name, category="talents", facts=facts, stats=[], score=10,
                          club=subject.name if subject.kind == CLUB else None,
                          nationality=subject.name if subject.kind == NATION else None,
                          nationality_code=self.provider.flag(subject) if subject.kind == NATION else None,
                          event_date=now.date(), talents=entries, talents_for_llm=self.provider.shares_with_llm)

    def _with_photos(self, entries: list[TalentEntry], by_value: list[Talent], today: date) -> list[TalentEntry]:
        """Junta fotos livres (Wikidata) aos jogadores mais valiosos da lista; uma falha não impede a lista.

        A foto só é usada se a data de nascimento da Wikidata der a idade da fonte (evita homónimos).
        """
        if not self.lookup:
            return entries
        wanted = {t.name for t in by_value[:4]}
        result = []
        for entry in entries:
            image = None
            if entry.name in wanted:
                info = self.lookup.lookup(entry.name, entry.club)
                if info and info.image_url and (info.birth_date is None
                                                or abs(age_on(info.birth_date, today) - entry.age) <= 1):
                    image = info.image_url
            result.append(replace(entry, image_url=image))
        return result
