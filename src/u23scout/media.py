"""Escolha e preparação das imagens de cada história, seguindo os formatos usados pela conta:

- exibição do FotMob → foto do jogador + print da nota FotMob (e o cartão de números no fim, como alternativa)
- tweet com 2+ números (exibição, época, recorde) → cartão com esses números + foto do jogador
- transferência com clube comprador → foto do jogador + emblema do clube
- lista de talentos → fotos de alguns dos jogadores da lista
- restantes → foto do jogador (e uma segunda foto alternativa, se houver)
"""

from __future__ import annotations

import logging

import requests

from .analyst import StoryFacts
from .graphics import StatCardRenderer, crest_tile, to_jpeg
from .http import DEFAULT_TIMEOUT, wikimedia_get
from .performances import parse_uid
from .players import ClubLookup
from .snapshot import RatingSnapshot

log = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 12 * 1024 * 1024


class MediaBuilder:
    """Descarrega as fotos e gera os gráficos de uma história."""

    MAX_TALENT_PHOTOS = 4

    def __init__(self, session: requests.Session, renderer: StatCardRenderer, clubs: ClubLookup,
                 photo_preference: list[str], stat_cards: bool = True,
                 snapshot: RatingSnapshot | None = None) -> None:
        """Cria o construtor de imagens.

        Args:
            session: Sessão HTTP partilhada.
            renderer: Gerador do cartão de estatísticas.
            clubs: Pesquisa de emblemas.
            photo_preference: Ordem das fontes de foto ("article", "wikimedia").
            stat_cards: Se False, nunca gera cartões.
            snapshot: Print da nota FotMob (None = desligado).
        """
        self.session = session
        self.renderer = renderer
        self.clubs = clubs
        self.photo_preference = photo_preference
        self.stat_cards = stat_cards
        self.snapshot = snapshot

    def build(self, story: StoryFacts) -> list[bytes]:
        """Devolve as imagens da história, pela ordem de publicação (pode ser vazia).

        Args:
            story: História com URLs de fotos e números já preenchidos.
        """
        if story.talents:
            return self._talent_photos(story)
        photos = self._player_photos(story)
        main = photos[0] if photos else None
        rating = self._rating_snapshot(story)
        if rating:
            card = self._card(story, main) if main else None
            return [p for p in (main, rating, card) if p]
        if story.category == "transfer" and story.related_club and main:
            crest = self._crest(story.related_club)
            if crest:
                return [main, crest]
        card = self._card(story, main) if main else None
        if card:
            return [card, main]
        return photos[:2]

    def _card(self, story: StoryFacts, main: bytes) -> bytes | None:
        """Cartão de números sobre a foto (2+ números do tweet), ou None."""
        if not self.stat_cards or len(story.card_stats) < 2:
            return None
        try:
            return self.renderer.render(main, story.card_stats)
        except ValueError as exc:
            log.info("Cartão não gerado para %s: %s", story.player_name, exc)
            return None

    def _rating_snapshot(self, story: StoryFacts) -> bytes | None:
        """Print da nota FotMob de uma exibição do FotMob, ou None."""
        ids = parse_uid(story.item.uid)
        if not self.snapshot or not story.match_url or not ids:
            return None
        shot = self.snapshot.capture(story.match_url, ids[1])
        if not shot:
            story.notes.append("📷 Print da nota FotMob indisponível: tira-o na página do jogo (ligação abaixo)")
            return None
        try:
            return to_jpeg(shot)
        except ValueError:
            return None

    def _talent_photos(self, story: StoryFacts) -> list[bytes]:
        """Fotos livres de alguns jogadores de uma lista de talentos, pela ordem da lista."""
        photos = []
        for entry in story.talents:
            if len(photos) >= self.MAX_TALENT_PHOTOS:
                break
            data = self.download(entry.image_url) if entry.image_url else None
            if data:
                try:
                    photos.append(to_jpeg(data))
                except ValueError:
                    continue
        return photos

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
