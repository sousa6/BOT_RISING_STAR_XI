"""Recolha de notícias a partir de feeds RSS e de pesquisas no Google News."""

from __future__ import annotations

import calendar
import hashlib
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, quote_plus, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from .http import DEFAULT_TIMEOUT, Throttle

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class NewsItem:
    """Uma notícia candidata.

    Attributes:
        uid: Identificador estável (hash do link) usado para não repetir notificações.
        title: Título da notícia.
        link: URL da notícia.
        summary: Resumo em texto simples (sem HTML).
        source: Nome da fonte.
        published: Data de publicação em UTC, se conhecida.
        body: Texto completo, quando a própria fonte o traz (publicações de redes sociais); vazio nos feeds.
        article_url: Página a ler para mais texto e imagem. Por omissão é o link; numa publicação de rede social
            é o link que ela partilha, ou None se não partilha nenhum (o texto já é a notícia).
        image_url: Imagem que veio com a publicação, se houver.
        credit: Crédito dos dados, quando a fonte é a própria empresa que os produz (ex.: "Gradient Sports").
    """

    uid: str
    title: str
    link: str
    summary: str
    source: str
    published: datetime | None
    body: str = ""
    article_url: str | None = ""
    image_url: str | None = None
    credit: str | None = None

    @property
    def page_to_read(self) -> str | None:
        """Página a abrir para ler o artigo (None = não há nenhuma a ler)."""
        return self.link if self.article_url == "" else self.article_url


def make_uid(link: str) -> str:
    """Gera um identificador curto e estável a partir do link."""
    return hashlib.sha1(link.strip().encode("utf-8")).hexdigest()[:16]


def normalize_title(title: str) -> str:
    """Normaliza um título para detetar a mesma notícia vinda de fontes diferentes.

    Remove o sufixo " - Fonte" que o Google News acrescenta, pontuação e maiúsculas.
    """
    title = re.sub(r"\s+-\s+[^-]+$", "", title)
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _strip_html(text: str) -> str:
    """Converte HTML em texto simples."""
    return BeautifulSoup(text or "", "html.parser").get_text(" ", strip=True)


class Source(ABC):
    """Uma origem de notícias ou publicações que se convertem em NewsItem."""

    name: str

    @abstractmethod
    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Vai buscar os itens recentes.

        Args:
            session: Sessão HTTP partilhada.

        Returns:
            Itens encontrados; vazio se a origem falhar (o erro fica no log, nunca lança exceção).
        """


class FeedSource(Source):
    """Um feed RSS/Atom que sabe ir buscar e converter as suas entradas em NewsItem."""

    def __init__(self, name: str, url: str) -> None:
        """Cria a fonte.

        Args:
            name: Nome legível da fonte.
            url: URL do feed.
        """
        self.name = name
        self.url = url

    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Descarrega e interpreta o feed.

        Args:
            session: Sessão HTTP a usar.

        Returns:
            Lista de notícias; vazia se o feed falhar (o erro fica no log).
        """
        try:
            response = session.get(self.url, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
        except requests.RequestException as exc:
            log.warning("Feed %s falhou: %s", self.name, exc)
            return []
        return self.parse(response.content)

    def parse(self, content: bytes | str) -> list[NewsItem]:
        """Converte o conteúdo bruto do feed em notícias.

        Args:
            content: XML do feed.

        Returns:
            Notícias com título e link válidos.
        """
        parsed = feedparser.parse(content)
        items: list[NewsItem] = []
        for entry in parsed.entries:
            link = entry.get("link")
            title = entry.get("title")
            if not link or not title:
                continue
            items.append(
                NewsItem(
                    uid=make_uid(link),
                    title=_strip_html(title),
                    link=link,
                    summary=_strip_html(entry.get("summary", ""))[:600],
                    source=self._entry_source(entry),
                    published=self._entry_date(entry),
                )
            )
        return items

    def _entry_source(self, entry: feedparser.FeedParserDict) -> str:
        """Nome da fonte da entrada (o Google News e o Bing News indicam o jornal original)."""
        source = entry.get("source")
        if isinstance(source, dict) and source.get("title"):
            return source["title"]
        if entry.get("news_source"):  # Bing News: <News:Source>
            return str(entry["news_source"])
        return self.name

    @staticmethod
    def _entry_date(entry: feedparser.FeedParserDict) -> datetime | None:
        """Data de publicação da entrada em UTC."""
        struct = entry.get("published_parsed") or entry.get("updated_parsed")
        if not struct:
            return None
        return datetime.fromtimestamp(calendar.timegm(struct), tz=UTC)


class GoogleNewsSource(FeedSource):
    """Fonte baseada numa pesquisa do Google News (RSS) numa edição (língua + país)."""

    def __init__(self, query: str, language: str, country: str, throttle: Throttle | None = None) -> None:
        """Cria a fonte para uma pesquisa.

        Args:
            query: Termos de pesquisa (sintaxe do Google News, aceita OR e aspas).
            language: Código de língua da edição, ex. "pt-PT".
            country: Código do país da edição, ex. "PT".
            throttle: Intervalo mínimo entre pesquisas, partilhado por todas (o Google recusa rajadas).
        """
        lang_short = language.split("-")[0]
        url = (
            f"https://news.google.com/rss/search?q={quote_plus(query + ' when:1d')}"
            f"&hl={language}&gl={country}&ceid={country}:{lang_short}"
        )
        super().__init__(name=f"Google News {language} ({query})", url=url)
        self.throttle = throttle

    def parse(self, content: bytes | str) -> list[NewsItem]:
        """Notícias da pesquisa, sem página a ler.

        Os links do Google News levam à página de consentimento da Google ou a uma página em JavaScript que esconde
        o endereço real: abri-los dava ao LLM o texto do aviso de cookies. Fica-se com o título e o resumo.
        """
        return [replace(item, article_url=None) for item in super().parse(content)]

    @classmethod
    def for_edition(cls, query: str, edition: str, throttle: Throttle | None = None) -> GoogleNewsSource:
        """Cria a pesquisa numa edição escrita como "língua-PAÍS" ("pt-PT", "es-ES", "en-US")."""
        language, _, country = edition.partition("-")
        return cls(query, edition, (country or language).upper(), throttle)

    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Respeita o intervalo entre pesquisas e lê o feed."""
        if self.throttle:
            self.throttle.wait()
        return super().fetch(session)


class BingNewsSource(FeedSource):
    """Pesquisa do Bing News (RSS) numa edição: dá o link direto do artigo, que pode ser lido."""

    def __init__(self, query: str, edition: str, throttle: Throttle | None = None) -> None:
        """Cria a fonte.

        Args:
            query: Termos de pesquisa (aceita OR e aspas).
            edition: Mercado "língua-PAÍS" ("es-ES", "pt-BR", "en-GB").
            throttle: Intervalo mínimo entre pesquisas, partilhado.
        """
        url = (f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&mkt={edition}"
               f"&setlang={edition.split('-')[0]}&qft=sortbydate%3d%221%22")
        super().__init__(name=f"Bing News {edition} ({query})", url=url)
        self.throttle = throttle

    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Respeita o intervalo entre pesquisas e lê o feed."""
        if self.throttle:
            self.throttle.wait()
        return super().fetch(session)

    def parse(self, content: bytes | str) -> list[NewsItem]:
        """Notícias com o link real do artigo (o Bing embrulha-o num redirecionamento com o parâmetro "url")."""
        items = []
        for item in super().parse(content):
            real = self.real_link(item.link)
            items.append(replace(item, uid=make_uid(real), link=real))
        return items

    @staticmethod
    def real_link(link: str) -> str:
        """Endereço do artigo a partir do link do Bing; o próprio link se não for um redirecionamento."""
        parsed = urlparse(link)
        if parsed.netloc.endswith("bing.com"):
            target = parse_qs(parsed.query).get("url", [""])[0]
            if target.startswith(("http://", "https://")):
                return target
        return link


SEARCH_ENGINES = {"bing": BingNewsSource, "google": GoogleNewsSource.for_edition}


class RotatingSources:
    """Escolhe, em cada execução, as próximas N fontes de uma lista, por turnos guardados no estado.

    Serve para fontes com limite de pedidos (Google News): todas acabam por correr, várias vezes por hora,
    sem rajadas numa só execução.
    """

    def __init__(self, sources: list[Source], per_run: int, state: dict, key: str) -> None:
        """Cria a rotação.

        Args:
            sources: Todas as fontes da rotação.
            per_run: Quantas correm em cada execução.
            state: Dicionário persistente (secção "meta" do estado).
            key: Chave onde fica a posição da rotação.
        """
        self.sources = sources
        self.per_run = per_run
        self.state = state
        self.key = key

    def pick(self) -> list[Source]:
        """Fontes desta execução; avança a posição para a próxima."""
        if not self.sources or self.per_run >= len(self.sources):
            return list(self.sources)
        start = int(self.state.get(self.key, 0)) % len(self.sources)
        chosen = [self.sources[(start + i) % len(self.sources)] for i in range(self.per_run)]
        self.state[self.key] = (start + self.per_run) % len(self.sources)
        return chosen


class NewsCollector:
    """Junta todas as fontes, filtra por data e remove duplicados."""

    def __init__(self, sources: list[Source], session: requests.Session) -> None:
        """Cria o coletor.

        Args:
            sources: Fontes a consultar.
            session: Sessão HTTP partilhada.
        """
        self.sources = sources
        self.session = session

    def collect(self, max_age_hours: int, now: datetime | None = None) -> list[NewsItem]:
        """Recolhe as notícias recentes de todas as fontes.

        Args:
            max_age_hours: Idade máxima das notícias, em horas. Notícias sem data são mantidas.
            now: Momento de referência (útil nos testes).

        Returns:
            Notícias únicas (por link e por título normalizado), das mais recentes para as mais antigas.
        """
        now = now or datetime.now(UTC)
        cutoff = now - timedelta(hours=max_age_hours)
        seen_uids: set[str] = set()
        seen_titles: set[str] = set()
        result: list[NewsItem] = []
        for source in self.sources:
            for item in source.fetch(self.session):
                if item.published and item.published < cutoff:
                    continue
                norm = normalize_title(item.title)
                if item.uid in seen_uids or norm in seen_titles:
                    continue
                seen_uids.add(item.uid)
                seen_titles.add(norm)
                result.append(item)
        epoch = datetime.min.replace(tzinfo=UTC)
        result.sort(key=lambda i: i.published or epoch, reverse=True)
        log.info("Recolhidas %d notícias únicas de %d fontes", len(result), len(self.sources))
        return result
