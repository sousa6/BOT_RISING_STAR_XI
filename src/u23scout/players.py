"""Verificação da idade e foto dos jogadores através da Wikidata (dados abertos, imagens com licença livre)."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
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
        nationality_code: Código ISO do país (P297) ou da nação do Reino Unido (P300, ex.: "GB-ENG"), para a bandeira.
    """

    qid: str
    label: str
    birth_date: date | None
    image_url: str | None
    nationality_qid: str | None = None
    nationality: str | None = None
    nationality_code: str | None = None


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


def club_matches(label: str | None, club: str) -> bool:
    """Indica se o nome de um clube da Wikidata corresponde ao da notícia ("Real Madrid CF" ~ "Real Madrid",
    "Borussia Dortmund" ~ "Dortmund"), sem acentos nem maiúsculas e por inclusão em qualquer sentido."""
    if not label:
        return False
    a, b = _fold(label).strip(), _fold(club).strip()
    return len(min(a, b, key=len)) >= 3 and (a in b or b in a)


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


class PlayerCache:
    """Jogadores já confirmados, guardados no estado entre execuções (poupa pedidos à Wikidata).

    Só guarda resultados positivos: uma pesquisa falhada pode ter sido um problema passageiro do serviço.
    """

    def __init__(self, store: dict, ttl_days: int = 30) -> None:
        """Cria a cache.

        Args:
            store: Dicionário persistente (secção do estado; é alterado).
            ttl_days: Dias até uma entrada voltar a ser confirmada (fotos e clubes mudam).
        """
        self.store = store
        self.ttl = timedelta(days=ttl_days)

    def get(self, key: str, today: date) -> PlayerInfo | None:
        """Devolve o jogador guardado, se existir e não tiver expirado."""
        entry = self.store.get(key)
        if not entry or date.fromisoformat(entry["at"]) + self.ttl < today:
            return None
        data = dict(entry["info"])
        data["birth_date"] = date.fromisoformat(data["birth_date"]) if data.get("birth_date") else None
        return PlayerInfo(**data)

    def put(self, key: str, info: PlayerInfo, today: date) -> None:
        """Guarda um jogador confirmado."""
        data = asdict(info)
        data["birth_date"] = info.birth_date.isoformat() if info.birth_date else None
        self.store[key] = {"at": today.isoformat(), "info": data}

    def prune(self, today: date) -> None:
        """Apaga as entradas expiradas."""
        for key in [k for k, v in self.store.items() if date.fromisoformat(v["at"]) + self.ttl < today]:
            del self.store[key]


class PlayerLookup:
    """Procura um futebolista na Wikidata e devolve data de nascimento e foto. Tem cache por execução."""

    def __init__(self, session: requests.Session, max_candidates: int = 5, cache: PlayerCache | None = None,
                 today: date | None = None) -> None:
        """Cria o serviço de pesquisa.

        Args:
            session: Sessão HTTP partilhada.
            max_candidates: Número de resultados da pesquisa a examinar.
            cache: Cache persistente entre execuções (opcional).
            today: Data de referência da cache (por omissão, hoje).
        """
        self.session = session
        self.max_candidates = max_candidates
        self.persistent = cache
        self.today = today or date.today()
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
        if key not in self._cache and self.persistent:
            cached = self.persistent.get(key, self.today)
            if cached:
                self._cache[key] = cached
        if key not in self._cache:
            try:
                info = None
                for ids in self._candidate_searches(name, club):
                    info = self._by_ids(ids(), name, club)
                    if info:
                        break
                if info and info.nationality_qid:
                    label, code = self._country(info.nationality_qid)
                    info = replace(info, nationality=label, nationality_code=code)
                self._cache[key] = info
                if info and self.persistent:
                    self.persistent.put(key, info, self.today)
            except (requests.RequestException, ValueError, KeyError) as exc:
                log.info("Wikidata falhou para %s: %s", name, exc)
                self._cache[key] = None
        return self._cache[key]

    def _country(self, qid: str) -> tuple[str | None, str | None]:
        """Nome em inglês e código ISO de um país: alpha-2 (P297) ou, nas nações do Reino Unido, ISO 3166-2 (P300)."""
        data = self._get({"action": "wbgetentities", "ids": qid, "props": "labels|claims", "languages": "en"})
        entity = data.get("entities", {}).get(qid, {})
        label = entity.get("labels", {}).get("en", {}).get("value")
        self._labels[qid] = label
        code = None
        for prop in ("P297", "P300"):
            for claim in entity.get("claims", {}).get(prop, []):
                value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
                if isinstance(value, str) and value:
                    code = value
                    break
            if code:
                break
        return label, code

    def _candidate_searches(self, name: str, club: str | None) -> list[Callable[[], list[str]]]:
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

    def _by_ids(self, ids: list[str], name: str, club: str | None = None) -> PlayerInfo | None:
        """Futebolista entre os candidatos cujo nome tenha o apelido procurado, sem confundir homónimos.

        O apelido protege contra a pesquisa por clube devolver um colega de equipa. Quando vários futebolistas
        têm o nome procurado e datas de nascimento diferentes (pai e filhos, irmãos, homónimos de outras épocas),
        a ordem da pesquisa não chega: desempata-se primeiro pelo nome completo, se a notícia o der, e depois pelo
        clube da notícia (o clube atual conta mais do que os anteriores). Se mesmo assim não houver um só
        candidato, devolve None e a idade fica por confirmar, em vez de ser atribuída à pessoa errada.

        Args:
            ids: Candidatos Wikidata, por ordem de relevância.
            name: Nome tal como foi procurado.
            club: Clube referido na notícia, se conhecido.
        """
        if not ids:
            return None
        entities = self._get({"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels",
                              "languages": "en"})["entities"]
        surname = _fold(name.split()[-1]) if name.split() else ""
        matches = [info for qid in ids  # mantém a ordem de relevância da pesquisa
                   if (info := self.parse_entity(qid, entities.get(qid, {}))) and surname in _fold(info.label)]
        if len({m.birth_date for m in matches}) > 1 and len(name.split()) > 1:  # o nome completo desempata
            words = _fold(name).split()
            matches = [m for m in matches if all(w in _fold(m.label).split() for w in words)] or matches
        if len({m.birth_date for m in matches}) <= 1:
            return matches[0] if matches else None
        if club:
            scores = {m.qid: self._club_score(entities[m.qid], club) for m in matches}
            best = max(scores.values())
            winners = [m for m in matches if scores[m.qid] == best]
            if best > 0 and len({m.birth_date for m in winners}) == 1:
                return winners[0]
        log.info("Nome ambíguo %s (%s): %s", name, club or "sem clube", ", ".join(m.label for m in matches))
        return None

    def _club_score(self, entity: dict, club: str) -> int:
        """Grau de ligação de um jogador ao clube: 2 = clube atual, 1 = clube anterior, 0 = nenhuma.

        Usa os clubes da Wikidata (P54); um clube sem data de fim (P582) é o atual.
        """
        teams = [(c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id"),
                  "P582" not in c.get("qualifiers", {}))
                 for c in entity.get("claims", {}).get("P54", [])]
        teams = [(qid, current) for qid, current in teams if qid]
        self._prefetch_labels([qid for qid, _ in teams])
        score = 0
        for qid, current in teams:
            if club_matches(self._labels.get(qid), club):
                score = max(score, 2 if current else 1)
        return score

    def _prefetch_labels(self, qids: list[str]) -> None:
        """Vai buscar de uma vez (blocos de 50) os nomes que ainda não estão em cache."""
        missing = list(dict.fromkeys(q for q in qids if q not in self._labels))
        for i in range(0, len(missing), 50):
            chunk = missing[i:i + 50]
            data = self._get({"action": "wbgetentities", "ids": "|".join(chunk), "props": "labels",
                              "languages": "en"})
            for qid in chunk:
                self._labels[qid] = (data.get("entities", {}).get(qid, {}).get("labels", {})
                                     .get("en", {}).get("value"))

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
