"""Leitura do artigo original: texto principal e imagem de destaque (og:image)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .http import DEFAULT_TIMEOUT

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 5000
# Páginas que não são o artigo: avisos de consentimento e o próprio agregador (texto e imagem seriam lixo).
NOT_ARTICLE_HOSTS = ("consent.google.com", "news.google.com", "consent.yahoo.com", "www.bing.com")


@dataclass(frozen=True)
class Article:
    """Conteúdo extraído de uma página de notícia.

    Attributes:
        text: Texto dos parágrafos (truncado); vazio se não foi possível ler.
        image_url: URL da imagem de destaque, se existir.
    """

    text: str
    image_url: str | None


class ArticleFetcher:
    """Descarrega uma página e extrai o texto e a imagem de destaque."""

    IMAGE_META = (("property", "og:image"), ("name", "twitter:image"), ("property", "og:image:url"))

    def __init__(self, session: requests.Session) -> None:
        """Cria o leitor.

        Args:
            session: Sessão HTTP partilhada.
        """
        self.session = session

    def fetch(self, url: str) -> Article:
        """Lê o artigo. Nunca lança exceção: em caso de falha devolve um Article vazio.

        Args:
            url: Endereço do artigo.
        """
        try:
            response = self.session.get(url, timeout=DEFAULT_TIMEOUT, allow_redirects=True)
            response.raise_for_status()
        except requests.RequestException as exc:
            log.info("Não foi possível ler o artigo %s: %s", url, exc)
            return Article(text="", image_url=None)
        if urlparse(response.url).netloc.lower() in NOT_ARTICLE_HOSTS:
            log.info("Sem acesso ao artigo (foi parar a %s): %s", urlparse(response.url).netloc, url)
            return Article(text="", image_url=None)
        return self.parse(response.text, response.url)

    def parse(self, html: str, base_url: str) -> Article:
        """Extrai texto e imagem de um HTML.

        Args:
            html: Conteúdo da página.
            base_url: URL final da página (para resolver imagens com caminho relativo).
        """
        soup = BeautifulSoup(html, "html.parser")
        image = None
        for attr, value in self.IMAGE_META:
            tag = soup.find("meta", attrs={attr: value})
            if tag and tag.get("content"):
                image = urljoin(base_url, tag["content"].strip())
                break
        paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        text = "\n".join(p for p in paragraphs if len(p) > 40)[:MAX_TEXT_CHARS]
        return Article(text=text, image_url=image)
