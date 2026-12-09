"""Escolha e preparação das imagens de cada história, seguindo os formatos usados pela conta:

- exibição/estatística com números → cartão de estatísticas + foto do jogador
- transferência com clube comprador → foto do jogador + emblema do clube
- restantes → foto do jogador (e uma segunda foto alternativa, se houver)
"""

from __future__ import annotations

import logging

import requests

from .analyst import StoryFacts
from .graphics import StatCardRenderer, crest_tile, to_jpeg
from .http import DEFAULT_TIMEOUT, wikimedia_get
from .players import ClubLookup

log = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 12 * 1024 * 1024
CARD_CATEGORIES = {"performance", "stats", "record", "award"}


class MediaBuilder:
    """Descarrega as fotos e gera os gráficos de uma história."""

    def __init__(self, session: requests.Session, renderer: StatCardRenderer, clubs: ClubLookup,
                 photo_preference: list[str], stat_cards: bool = True) -> None:
        """Cria o construtor de imagens.

        Args:
            session: Sessão HTTP partilhada.
            renderer: Gerador do cartão de estatísticas.
            clubs: Pesquisa de emblemas.
            photo_preference: Ordem das fontes de foto ("article", "wikimedia").
            stat_cards: Se False, nunca gera cartões.
        """
        self.session = session
        self.renderer = renderer
        self.clubs = clubs
        self.photo_preference = photo_preference
        self.stat_cards = stat_cards

    def build(self, story: StoryFacts) -> list[bytes]:
        """Devolve as imagens da história, pela ordem de publicação (pode ser vazia).

        Args:
            story: História com URLs de fotos e números já preenchidos.
        """
        photos = self._player_photos(story)
        main = photos[0] if photos else None
        if story.category == "transfer" and story.related_club and main:
            crest = self._crest(story.related_club)
            if crest:
                return [main, crest]
        if self.stat_cards and main and story.category in CARD_CATEGORIES and len(story.card_stats) >= 2:
            try:
                return [self.renderer.render(main, story.card_stats), main]
            except ValueError as exc:
                log.info("Cartão não gerado para %s: %s", story.player_name, exc)
        return photos[:2]

    def _player_photos(self, story: StoryFacts) -> list[bytes]:
        """Fotos do jogador descarregadas, pela ordem de preferência e sem repetições."""
        sources = {"article": story.image_url, "wikimedia": story.wikimedia_image}
        urls = [sources[p] for p in self.photo_preference if sources.get(p)]
        photos = []
        for url in dict.fromkeys(urls):
            data = self.download(url)
            if not data:
                continue
            try:
                photos.append(to_jpeg(data))
            except ValueError as exc:
                log.info("Foto ilegível %s: %s", url, exc)
        return photos

    def _crest(self, club: str) -> bytes | None:
        """Quadrado branco com o emblema do clube, ou None."""
        url = self.clubs.crest_url(club)
        data = self.download(url) if url else None
        if not data:
            return None
        try:
            return crest_tile(data)
        except ValueError as exc:
            log.info("Emblema inválido para %s: %s", club, exc)
            return None

    def download(self, url: str) -> bytes | None:
        """Descarrega uma imagem; None se falhar, não for imagem ou for grande demais."""
        try:
            if "wikimedia.org" in url or "wikipedia.org" in url:
                response = wikimedia_get(self.session, url)
            else:
                response = self.session.get(url, timeout=DEFAULT_TIMEOUT)
                response.raise_for_status()
        except requests.RequestException as exc:
            log.info("Imagem indisponível %s: %s", url, exc)
            return None
        kind = response.headers.get("Content-Type", "")
        if not kind.startswith("image/") or len(response.content) > MAX_IMAGE_BYTES:
            log.info("Ignorada (tipo %s, %d bytes): %s", kind, len(response.content), url)
            return None
        return response.content
