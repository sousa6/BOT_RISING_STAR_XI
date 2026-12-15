"""Fontes dos dados das listas de talentos: o Transfermarkt (por omissão) e o índice de plantéis do FotMob.

- ``TransfermarktTalents``: escolhe o assunto pelo ranking mundial dos sub-23 mais valiosos (algumas páginas,
  renovadas semanalmente) e, para o assunto escolhido, lê o plantel do clube ou o ranking dessa nacionalidade.
  Com estes dados não há grupos incompletos: cada lista vem de uma página que tem todos os jogadores do assunto.
- ``FotmobTalentIndex``: índice dos sub-23 dos plantéis das ligas configuradas, construído aos poucos; uma
  seleção só é possível com o índice completo (senão faltariam os jogadores dos clubes por ler).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from .countries import iso_code, iso_from_name
from .fotmob import FotmobClient, FotmobError
from .talents import CLUB, NATION, Subject, Talent, TalentProvider, TalentSettings
from .transfermarkt import TM_U23_MAX_AGE, TmPlayer, TransfermarktClient, TransfermarktError

log = logging.getLogger(__name__)


class TransfermarktTalents(TalentProvider):
    """Dados das listas a partir do Transfermarkt (ranking de valor de mercado e plantéis detalhados)."""

    source_name = "Transfermarkt"
    shares_with_llm = False  # licença do Transfermarkt: o seu conteúdo não pode ser usado com IA

    def __init__(self, client: TransfermarktClient, meta: dict, settings: TalentSettings) -> None:
        """Cria a fonte.

        Args:
            client: Cliente do Transfermarkt.
            meta: Secção "meta" do estado (o ranking fica em meta["talents_tm"]).
            settings: Configuração.
        """
        super().__init__(settings)
        self.client = client
        self.state = meta.setdefault("talents_tm", {})
        for stale_key in ("leagues", "teams", "players"):  # índice do FotMob, se a fonte era essa: não serve aqui
            meta.get("talents", {}).pop(stale_key, None)
        self._members: dict[str, list[Talent]] = {}  # assunto → jogadores (só nesta execução)
        self._today = date.today()

    @property
    def ranking(self) -> list[dict]:
        """Ranking mundial dos sub-23 mais valiosos guardado no estado (um dicionário por jogador)."""
        return self.state.get("ranking") or []

    def refresh(self, today: date) -> None:
        """Renova o ranking mundial de sub-23 a cada refresh_days. Nunca lança; numa falha fica o anterior."""
        self._today = today
        stale = (today - timedelta(days=self.settings.refresh_days)).isoformat()
        if self.ranking and self.state.get("refreshed", "") > stale:
            return
        players: list[TmPlayer] = []
        try:
            for page in range(1, self.settings.ranking_pages + 1):
                players += self.client.most_valuable(age_group="u23", page=page)
        except TransfermarktError as exc:
            log.warning("Ranking de sub-23 do Transfermarkt indisponível: %s", exc)
            return
        self.state["ranking"] = [
            {"name": p.name, "nat": p.nationality, "nat_id": p.nationality_id, "club": p.club,
             "club_id": p.club_id, "club_path": p.club_path, "value": p.value} for p in players]
        self.state["refreshed"] = today.isoformat()

    def subjects(self, kind: str) -> list[Subject]:
        """Clubes ou seleções que aparecem no ranking mundial de sub-23."""
        if kind == CLUB:
            found = {str(p["club_id"]): p["club"] for p in self.ranking if p.get("club_id") and p.get("club_path")}
        else:
            found = {str(p["nat_id"]): p["nat"] for p in self.ranking if p.get("nat_id") and p.get("nat")}
        return [Subject(kind, key, name) for key, name in found.items() if name]

    def covers(self, subject: Subject) -> bool:
        """Cada lista vem de uma página com todos os jogadores do assunto: basta conhecê-lo."""
        return bool(self.ranking)

    def strength(self, subject: Subject) -> int:
        """Valor somado dos melhores sub-23 do assunto no ranking mundial."""
        field = "club_id" if subject.kind == CLUB else "nat_id"
        values = sorted((p.get("value") or 0 for p in self.ranking if str(p.get(field)) == subject.key),
                        reverse=True)
        return sum(values[: self.settings.max_players])

    def flag(self, subject: Subject) -> str | None:
        """Bandeira da seleção, a partir do nome do país no Transfermarkt."""
        return iso_from_name(subject.name)

    def members(self, subject: Subject) -> list[Talent]:
        """Sub-23 do assunto: o plantel do clube, ou o ranking da nacionalidade (com os de 23 anos à parte)."""
        if subject.ident not in self._members:
            try:
                players = self._club(subject) if subject.kind == CLUB else self._nation(subject)
            except TransfermarktError as exc:
                log.warning("Transfermarkt: jogadores de %s indisponíveis: %s", subject.name, exc)
                players = []
            self._members[subject.ident] = [self._talent(p) for p in players]
        return self._members[subject.ident]

    def _club(self, subject: Subject) -> list[TmPlayer]:
        """Plantel detalhado do clube (todas as idades: o filtro da idade é feito em group)."""
        path = next((p["club_path"] for p in self.ranking if str(p.get("club_id")) == subject.key), None)
        if not path:
            return []
        return self.client.squad(path, subject.name)

    def _nation(self, subject: Subject) -> list[TmPlayer]:
        """Sub-23 mais valiosos de uma nacionalidade, só os que a têm como nacionalidade desportiva.

        O escalão «Under 23» do site vai só até aos 22 anos; as idades acima disso, até max_age, vêm do filtro por
        ano de nascimento (cada idade cabe em dois anos civis).
        """
        nat_id = int(subject.key)
        players = self.client.most_valuable(age_group="u23", nationality_id=nat_id)
        year = self._today.year
        for birth_year in range(year - self.settings.max_age - 1, year - TM_U23_MAX_AGE):
            players += [p for p in self.client.most_valuable(birth_year=birth_year, nationality_id=nat_id)
                        if p.age > TM_U23_MAX_AGE]
        unique = {p.player_id: p for p in players if p.nationality_id == nat_id}
        return list(unique.values())

    @staticmethod
    def _talent(player: TmPlayer) -> Talent:
        """Jogador do Transfermarkt no formato das listas."""
        return Talent(player.name, player.age, player.position, iso_from_name(player.nationality), player.club,
                      player.value)


class FotmobTalentIndex(TalentProvider):
    """Índice de jogadores sub-23 dos plantéis das ligas configuradas no FotMob, guardado no estado."""

    source_name = "FotMob"

    def __init__(self, client: FotmobClient, meta: dict, settings: TalentSettings) -> None:
        """Cria o índice.

        Args:
            client: Cliente do FotMob.
            meta: Secção "meta" do estado (o índice fica em meta["talents"]).
            settings: Configuração.
        """
        super().__init__(settings)
        self.client = client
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

    def members(self, subject: Subject) -> list[Talent]:
        """Jogadores sub-23 do assunto que estão no índice."""
        if subject.kind == CLUB:
            found = [p for p in self.players.values() if str(p.get("team_id")) == subject.key]
        else:
            found = [p for p in self.players.values() if p.get("cc") == subject.key]
        return [Talent(p["name"], p["age"], p.get("pos"), iso_code(p.get("cc")), p.get("team"), p.get("value") or 0)
                for p in found]

    def subjects(self, kind: str) -> list[Subject]:
        """Todos os clubes ou todas as seleções presentes no índice."""
        if kind == CLUB:
            return [Subject(CLUB, team_id, t.get("name", "")) for team_id, t in self.teams.items() if t.get("name")]
        names = {p["cc"]: p.get("country") or p["cc"] for p in self.players.values() if p.get("cc")}
        return [Subject(NATION, cc, name) for cc, name in names.items()]

    def strength(self, subject: Subject) -> int:
        """Valor somado dos melhores sub-23 do assunto (para escolher o grupo mais forte)."""
        return sum(t.value for t in self.group(subject)[: self.settings.max_players])

    def flag(self, subject: Subject) -> str | None:
        """Bandeira da seleção, a partir do trigrama do FotMob."""
        return iso_code(subject.key)
