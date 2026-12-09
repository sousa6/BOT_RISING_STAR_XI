"""Verificação da idade e foto dos jogadores através da Wikidata (dados abertos, imagens com licença livre)."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import quote

import requests

from .http import wikimedia_get

log = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
FOOTBALLER_QID = "Q937857"  # "association football player"
COMMONS_FILE_URL = "https://commons.wikimedia.org/wiki/Special:FilePath/{name}?width=1080"


@dataclass(frozen=True)
class PlayerInfo:
    """Dados verificados de um jogador.

    Attributes:
        qid: Identificador Wikidata.
        label: Nome do jogador na Wikidata.
        birth_date: Data de nascimento, se conhecida.
        image_url: Foto da Wikimedia Commons, se existir.
        nationality_qid: País que representa no desporto (P1532) ou, na falta, a cidadania (P27).
        nationality: Nome do país em inglês (preenchido pela pesquisa).
    """

    qid: str
    label: str
    birth_date: date | None
    image_url: str | None
    nationality_qid: str | None = None
    nationality: str | None = None


def age_on(birth: date, today: date) -> int:
    """Calcula a idade completa numa data.

    Args:
        birth: Data de nascimento.
        today: Data de referência.
    """
    return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))


def _fold(text: str) -> str:
    """Minúsculas sem acentos (para comparar nomes: "Pérez" == "perez")."""
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def strip_initials(name: str) -> str:
    """Remove iniciais abreviadas do início do nome ("B. Gruda" → "Gruda", "J. P. Silva" → "Silva")."""
    return re.sub(r"^(?:\w{1,2}\.\s*)+", "", name.strip()) or name.strip()


def parse_wikidata_time(value: str) -> date | None:
    """Converte um tempo Wikidata ("+2007-07-13T00:00:00Z") numa data; None se a precisão for insuficiente."""
    try:
        y, m, d = value.lstrip("+").split("T")[0].split("-")
        if m == "00" or d == "00":
            return None
        return date(int(y), int(m), int(d))
    except (ValueError, AttributeError):
        return None


class PlayerLookup:
    """Procura um futebolista na Wikidata e devolve data de nascimento e foto. Tem cache por execução."""

    def __init__(self, session: requests.Session, max_candidates: int = 5) -> None:
        """Cria o serviço de pesquisa.

        Args:
            session: Sessão HTTP partilhada.
            max_candidates: Número de resultados da pesquisa a examinar.
        """
        self.session = session
        self.max_candidates = max_candidates
        self._cache: dict[str, PlayerInfo | None] = {}
        self._labels: dict[str, str | None] = {}

    def lookup(self, name: str, club: str | None = None) -> PlayerInfo | None:
        """Procura o jogador pelo nome e, se não encontrar, pelo nome + clube na Wikipedia.

        A segunda tentativa resolve notícias que só dão o apelido ("Schjelderup").

        Args:
            name: Nome do jogador tal como aparece na notícia.
            club: Clube atual, se conhecido.

        Returns:
            O primeiro resultado que seja futebolista, ou None se não houver ou os serviços falharem.
        """
        name = strip_initials(name)
        key = f"{name.strip().lower()}|{(club or '').strip().lower()}"
        if key not in self._cache:
            try:
                info = None
                for ids in self._candidate_searches(name, club):
                    info = self._by_ids(ids(), name)
                    if info:
                        break
                if info and info.nationality_qid:
                    info = replace(info, nationality=self._label(info.nationality_qid))
                self._cache[key] = info
            except (requests.RequestException, ValueError, KeyError) as exc:
                log.info("Wikidata falhou para %s: %s", name, exc)
                self._cache[key] = None
        return self._cache[key]

    def _label(self, qid: str) -> str | None:
        """Nome em inglês de uma entidade (ex.: país), com cache."""
        if qid not in self._labels:
            data = self._get({"action": "wbgetentities", "ids": qid, "props": "labels", "languages": "en"})
            self._labels[qid] = data.get("entities", {}).get(qid, {}).get("labels", {}).get("en", {}).get("value")
        return self._labels[qid]

    def _candidate_searches(self, name: str, club: str | None) -> list:
        """Ordem das pesquisas: com clube conhecido, nome + clube primeiro (evita homónimos de outras épocas)."""
        by_name = lambda: self._wikidata_ids(name)  # noqa: E731
        by_club = lambda: self._wikipedia_ids(f"{name} {club} footballer")  # noqa: E731
        return [by_club, by_name] if club else [by_name]

    def _wikidata_ids(self, name: str) -> list[str]:
        """Candidatos da pesquisa por nome na Wikidata."""
        search = self._get(
            {"action": "wbsearchentities", "search": name, "language": "en", "type": "item",
             "limit": self.max_candidates}
        )
        return [hit["id"] for hit in search.get("search", [])]

    def _wikipedia_ids(self, query: str) -> list[str]:
        """Candidatos Wikidata a partir de uma pesquisa de texto na Wikipedia inglesa."""
        response = wikimedia_get(self.session, WIKIPEDIA_API, {
            "action": "query", "generator": "search", "gsrsearch": query, "gsrlimit": 6,
            "prop": "pageprops", "ppprop": "wikibase_item", "format": "json"})
        pages = sorted(response.json().get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
        return [p["pageprops"]["wikibase_item"] for p in pages if p.get("pageprops", {}).get("wikibase_item")]

    def _by_ids(self, ids: list[str], name: str) -> PlayerInfo | None:
        """Primeiro futebolista entre os candidatos, pela ordem de relevância, cujo nome tenha o apelido procurado.

        O apelido protege contra a pesquisa por clube devolver um colega de equipa.
        """
        if not ids:
            return None
        entities = self._get({"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels",
                              "languages": "en"})["entities"]
        surname = _fold(name.split()[-1]) if name.split() else ""
        for qid in ids:  # mantém a ordem de relevância da pesquisa
            info = self.parse_entity(qid, entities.get(qid, {}))
            if info and surname in _fold(info.label):
                return info
        return None

    def _get(self, params: dict) -> dict:
        """Faz um pedido à API da Wikidata."""
        return wikimedia_get(self.session, WIKIDATA_API, {**params, "format": "json"}).json()

    @staticmethod
    def parse_entity(qid: str, entity: dict) -> PlayerInfo | None:
        """Converte uma entidade Wikidata em PlayerInfo, se for um futebolista.

        Args:
            qid: Identificador da entidade.
            entity: JSON da entidade devolvido por wbgetentities.
        """
        claims = entity.get("claims", {})
        occupations = {
            c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id") for c in claims.get("P106", [])
        }
        if FOOTBALLER_QID not in occupations:
            return None
        birth = None
        for claim in claims.get("P569", []):
            birth = parse_wikidata_time(claim.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("time"))
            if birth:
                break
        image = None
        images = claims.get("P18", [])
        if images:
            filename = images[0].get("mainsnak", {}).get("datavalue", {}).get("value")
            if filename:
                image = COMMONS_FILE_URL.format(name=quote(filename.replace(" ", "_")))
        nationality = None
        for prop in ("P1532", "P27"):  # país no desporto; senão, cidadania
            claims_for = claims.get(prop, [])
            if claims_for:
                nationality = claims_for[0].get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
                break
        label = entity.get("labels", {}).get("en", {}).get("value", qid)
        return PlayerInfo(qid=qid, label=label, birth_date=birth, image_url=image, nationality_qid=nationality)


class ClubLookup:
    """Encontra o emblema de um clube através da imagem principal do artigo na Wikipedia inglesa. Tem cache."""

    def __init__(self, session: requests.Session, size: int = 800) -> None:
        """Cria o serviço.

        Args:
            session: Sessão HTTP partilhada.
            size: Largura pedida para a imagem, em píxeis.
        """
        self.session = session
        self.size = size
        self._cache: dict[str, str | None] = {}

    def crest_url(self, club: str) -> str | None:
        """Devolve o URL do emblema, ou None se não for encontrado.

        Tenta primeiro o título exato e depois uma pesquisa "<clube> football club".

        Args:
            club: Nome do clube (ex.: "Inter Milan").
        """
        key = club.strip().lower()
        if key not in self._cache:
            try:
                self._cache[key] = self._page_image({"titles": club}) or self._page_image(
                    {"generator": "search", "gsrsearch": f"{club} football club", "gsrlimit": 1})
            except (requests.RequestException, ValueError) as exc:
                log.info("Wikipedia falhou para %s: %s", club, exc)
                self._cache[key] = None
        return self._cache[key]

    def _page_image(self, params: dict) -> str | None:
        """Imagem principal da primeira página devolvida."""
        response = wikimedia_get(self.session, WIKIPEDIA_API, {
            "action": "query", "prop": "pageimages", "redirects": 1, "pithumbsize": self.size, "pilicense": "any",
            "format": "json", **params})
        pages = response.json().get("query", {}).get("pages", {})
        for page in pages.values():
            thumb = page.get("thumbnail", {}).get("source")
            if thumb:
                return thumb
        return None
