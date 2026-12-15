"""Leitura do Transfermarkt para as listas de talentos: rankings de valor de mercado e plantéis detalhados.

Duas páginas chegam para as listas:

- «Most valuable players» (``/spieler-statistik/wertvollstespieler/marktwertetop``), com filtros de idade
  (``altersklasse=u23`` = até 22 anos), ano de nascimento (``jahrgang``) e nacionalidade (``land_id``);
- o plantel detalhado de um clube (``/<slug>/kader/verein/<id>/plus/1``), com a data de nascimento (e a idade),
  a nacionalidade, a posição e o valor de cada jogador.

As duas usam a mesma tabela ``table.items``, por isso há um único leitor de linhas (``parse_rows``). O site pede
3 segundos entre pedidos (``Crawl-delay`` do robots.txt), que é o intervalo mínimo por omissão do cliente.

Licença: o Transfermarkt proíbe o uso do seu conteúdo com IA (``transfermarkt.de/license.xml``). Os dados lidos
aqui servem só para o código montar as listas; não são enviados ao LLM (ver ``StoryFacts.talents_for_llm``).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup, Tag

from .http import DEFAULT_TIMEOUT, Throttle

BASE_URL = "https://www.transfermarkt.com"
RANKING_PATH = "/spieler-statistik/wertvollstespieler/marktwertetop"
TM_U23_MAX_AGE = 22          # «Under 23» no Transfermarkt = até aos 22 anos
CRAWL_DELAY_SECONDS = 3.0    # Crawl-delay do robots.txt

POSITIONS: dict[str, str] = {
    "goalkeeper": "GK", "sweeper": "CB", "centre-back": "CB", "left-back": "LB", "right-back": "RB",
    "defensive midfield": "DM", "central midfield": "CM", "right midfield": "RM", "left midfield": "LM",
    "attacking midfield": "AM", "left winger": "LW", "right winger": "RW", "second striker": "SS",
    "centre-forward": "ST",
}

_VALUE = re.compile(r"€\s*([\d.,]+)\s*(bn|m|k|th\.?)?", re.IGNORECASE)
_MULTIPLIER = {"bn": 1_000_000_000, "m": 1_000_000, "k": 1_000, "th": 1_000, "th.": 1_000}
_AGE_ONLY = re.compile(r"^\d{1,2}$")
_AGE_IN_PARENS = re.compile(r"\((\d{1,2})\)")
_PLAYER_ID = re.compile(r"/profil/spieler/(\d+)")
_CLUB_ID = re.compile(r"/verein/(\d+)")
_FLAG_ID = re.compile(r"/flagge/[^/]+/(\d+)\.png")


class TransfermarktError(RuntimeError):
    """Falha ao ler uma página do Transfermarkt."""


@dataclass(frozen=True)
class TmPlayer:
    """Um jogador de uma tabela do Transfermarkt.

    Attributes:
        player_id: Id do jogador no Transfermarkt.
        name: Nome.
        age: Idade.
        position: Posição curta (GK, CB, AM, RW…), se conhecida.
        nationality: Primeira nacionalidade (a desportiva), como o site a escreve ("Argentina").
        nationality_id: Id do país no Transfermarkt (o land_id dos filtros).
        club: Clube atual.
        club_id: Id do clube no Transfermarkt.
        club_path: Caminho da página do clube ("/como-1907/startseite/verein/1047").
        value: Valor de mercado em euros (0 se não houver).
    """

    player_id: int
    name: str
    age: int
    position: str | None
    nationality: str | None
    nationality_id: int | None
    club: str | None
    club_id: int | None
    club_path: str | None
    value: int


def parse_value(text: str | None) -> int:
    """Valor de mercado em euros a partir do texto do site ("€80.00M", "€500k", "€1.20bn"); 0 se não houver."""
    match = _VALUE.search(text or "")
    if not match:
        return 0
    number = float(match.group(1).replace(",", ""))
    return int(round(number * _MULTIPLIER.get((match.group(2) or "").lower(), 1)))


def position_code(text: str | None) -> str | None:
    """Posição curta a partir do nome da posição no Transfermarkt ("Attacking Midfield" → "AM")."""
    return POSITIONS.get((text or "").strip().lower())


def _age(cells: list[Tag]) -> int | None:
    """Idade da linha: uma célula só com a idade (rankings) ou "dd/mm/aaaa (idade)" (plantéis)."""
    for cell in cells:
        text = cell.get_text(" ", strip=True)
        if _AGE_ONLY.match(text):
            return int(text)
        found = _AGE_IN_PARENS.search(text)
        if found:
            return int(found.group(1))
    return None


def _nationality(row: Tag) -> tuple[str | None, int | None]:
    """Primeira nacionalidade da linha (nome e id do país), a partir da primeira bandeira."""
    flag = row.select_one("img.flaggenrahmen")
    if flag is None:
        return None, None
    found = _FLAG_ID.search(flag.get("src") or flag.get("data-src") or "")
    return (flag.get("title") or flag.get("alt") or None), (int(found.group(1)) if found else None)


def _club(cells: list[Tag]) -> tuple[str | None, int | None, str | None]:
    """Clube atual numa linha de ranking: o emblema com ligação para a página do clube."""
    for cell in cells:
        link = cell.find("a", href=_CLUB_ID)
        if link is not None:
            href = str(link["href"])
            return link.get("title") or None, int(_CLUB_ID.search(href).group(1)), href
    return None, None, None


def _row(row: Tag, club: tuple[str | None, int | None, str | None] | None) -> TmPlayer | None:
    """Um jogador a partir de uma linha da tabela; None se a linha não tiver nome, id ou idade."""
    link = row.select_one('td.hauptlink a[href*="/profil/spieler/"]')
    # A primeira célula é a posição no ranking ou o número da camisola: nunca a idade.
    cells = [c for c in row.find_all("td", recursive=False)[1:] if "zentriert" in (c.get("class") or [])]
    age = _age(cells)
    if link is None or age is None:
        return None
    position_cell = row.select("table.inline-table tr")
    position = position_cell[1].get_text(" ", strip=True) if len(position_cell) > 1 else None
    nationality, nationality_id = _nationality(row)
    club_name, club_id, club_path = club or _club(cells)
    value_cell = row.select_one("td.rechts.hauptlink")
    return TmPlayer(int(_PLAYER_ID.search(link["href"]).group(1)), link.get_text(" ", strip=True), age,
                    position_code(position), nationality, nationality_id, club_name, club_id, club_path,
                    parse_value(value_cell.get_text(" ", strip=True) if value_cell else None))


def parse_rows(html: str, club: tuple[str | None, int | None, str | None] | None = None) -> list[TmPlayer]:
    """Jogadores da tabela principal (``table.items``) de uma página.

    Args:
        html: HTML da página.
        club: Clube de todos os jogadores (nome, id, caminho), numa página de plantel; num ranking, o clube vem
            de cada linha.
    """
    table = BeautifulSoup(html, "html.parser").select_one("table.items")
    if table is None:
        raise TransfermarktError("a página não tem a tabela de jogadores")
    rows = table.select(":scope > tbody > tr.odd, :scope > tbody > tr.even")
    return [p for p in (_row(r, club) for r in rows) if p is not None]


def squad_path(club_path: str) -> str:
    """Caminho do plantel detalhado a partir do caminho da página do clube."""
    slug = club_path.strip("/").split("/", 1)[0] or "club"
    club_id = _CLUB_ID.search(club_path)
    if club_id is None:
        raise TransfermarktError(f"caminho de clube sem id: {club_path}")
    return f"/{slug}/kader/verein/{club_id.group(1)}/plus/1"


class TransfermarktClient:
    """Lê páginas do Transfermarkt com intervalo mínimo entre pedidos."""

    def __init__(self, session: requests.Session, min_interval: float = CRAWL_DELAY_SECONDS,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o cliente.

        Args:
            session: Sessão HTTP partilhada.
            min_interval: Segundos mínimos entre pedidos (o robots.txt pede 3).
            clock: Relógio monotónico (substituível nos testes).
            sleep: Função de espera (substituível nos testes).
        """
        self.session = session
        self.throttle = Throttle(max(min_interval, CRAWL_DELAY_SECONDS), clock, sleep)

    def page(self, path: str, params: dict | None = None) -> str:
        """HTML de uma página.

        Raises:
            TransfermarktError: se a página falhar.
        """
        self.throttle.wait()
        try:
            response = self.session.get(BASE_URL + path, params=params, timeout=DEFAULT_TIMEOUT * 2)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise TransfermarktError(f"{path}: {exc}") from exc
        return response.text

    def most_valuable(self, *, age_group: str | None = None, birth_year: int | None = None,
                      nationality_id: int | None = None, page: int = 1) -> list[TmPlayer]:
        """Uma página (25 jogadores) do ranking de valor de mercado, com os filtros dados.

        Args:
            age_group: Escalão do site ("u23" = até 22 anos), ou None para todas as idades.
            birth_year: Ano de nascimento, ou None para todos.
            nationality_id: Id do país (nacionalidade), ou None para todos.
            page: Página do ranking (1 = os 25 mais valiosos).
        """
        params = {"altersklasse": age_group or "alle", "jahrgang": birth_year or 0,
                  "land_id": nationality_id or 0, "page": page}
        return parse_rows(self.page(RANKING_PATH, params))

    def squad(self, club_path: str, club_name: str | None = None) -> list[TmPlayer]:
        """Plantel detalhado de um clube (todos os jogadores, com idade, nacionalidade, posição e valor)."""
        club_id = _CLUB_ID.search(club_path)
        club = (club_name, int(club_id.group(1)) if club_id else None, club_path)
        return parse_rows(self.page(squad_path(club_path)), club)
