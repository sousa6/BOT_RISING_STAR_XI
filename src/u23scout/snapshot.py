"""Print da nota FotMob do jogador: recorte do seu cartão no onze da página do jogo (nota, minuto da substituição,
golos/assistências, número e nome), como a conta publica ao lado da foto.

Usa um browser sem janela (Playwright + Chromium). O cartão é a ligação ao jogador ("?player=<id>") que
tem a nota: existe tanto para os titulares (no campo) como para os suplentes utilizados (na lista).
Nada é clicado na página: se aparecer um aviso que tape o onze (ex.: consentimento de cookies, mostrado na UE), não
há print e a notificação segue sem ele, com a ligação do jogo nos detalhes.
O browser é o Chromium do Playwright, se estiver instalado, ou o Google Chrome do sistema (já existe nas máquinas do
GitHub Actions: não é preciso descarregar nada em cada execução). Sem o Playwright, o print fica desligado.
"""

from __future__ import annotations

import io
import logging
from collections import Counter

from PIL import Image

log = logging.getLogger(__name__)

PADDING_X, PADDING_Y = 6, 2  # margem à volta do cartão, em píxeis CSS (pouca: há nomes de outros jogadores perto)
VIEWPORT = {"width": 1280, "height": 1600}
SCALE = 4                    # densidade de píxeis: recorte nítido mesmo sendo pequeno na página
_BLOCKING = '[role="dialog"]:visible, .fc-consent-root:visible, #onetrust-banner-sdk:visible'


class RatingSnapshot:
    """Tira o print do cartão de um jogador no onze do FotMob."""

    def __init__(self, timeout_ms: int = 45000, dark: bool = True) -> None:
        """Cria o capturador.

        Args:
            timeout_ms: Tempo máximo para abrir a página e encontrar o cartão.
            dark: Pede o tema escuro à página (como nos prints da app).
        """
        self.timeout_ms = timeout_ms
        self.dark = dark
        self._available: bool | None = None

    def available(self) -> bool:
        """Indica se o Playwright está instalado (verificado uma vez)."""
        if self._available is None:
            try:
                import playwright.sync_api  # noqa: F401
                self._available = True
            except ImportError:
                log.info("Print FotMob desligado: o Playwright não está instalado")
                self._available = False
        return self._available

    def capture(self, match_url: str, player_id: int) -> bytes | None:
        """Print (PNG) do cartão do jogador, ou None se não for possível.

        Args:
            match_url: Página do jogo no FotMob, com ou sem "#<id do jogo>".
            player_id: Identificador do jogador no FotMob.
        """
        if not match_url or not self.available():
            return None
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as pw:
                browser = launch(pw, PlaywrightError)
                try:
                    return self._shoot(browser, lineup_url(match_url), player_id)
                finally:
                    browser.close()
        except PlaywrightError as exc:
            log.warning("Print FotMob falhou (%s, jogador %s): %s", match_url, player_id, str(exc).splitlines()[0])
            return None

    def _shoot(self, browser, url: str, player_id: int) -> bytes | None:
        """Abre o onze, encontra o cartão do jogador e recorta-o."""
        context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE, locale="en-GB",
                                      color_scheme="dark" if self.dark else "light")
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        card = page.locator(card_selector(player_id)).first
        card.wait_for(state="visible", timeout=self.timeout_ms)
        page.wait_for_timeout(1500)  # imagem do jogador e emblemas
        if page.locator(_BLOCKING).count():
            log.info("Print FotMob não tirado: há um aviso por cima da página (%s)", url)
            return None
        card.scroll_into_view_if_needed()
        box = card.bounding_box()
        if not box:
            return None
        clip = {"x": max(0, box["x"] - PADDING_X), "y": max(0, box["y"] - PADDING_Y),
                "width": box["width"] + 2 * PADDING_X, "height": box["height"] + 2 * PADDING_Y}
        return square(page.screenshot(clip=clip))


def launch(pw, error_type: type[Exception]):
    """Abre o Chromium do Playwright ou, se não estiver descarregado, o Google Chrome do sistema."""
    try:
        return pw.chromium.launch()
    except error_type as exc:
        if "Executable doesn't exist" not in str(exc):
            raise
        return pw.chromium.launch(channel="chrome")


def card_selector(player_id: int) -> str:
    """Ligação do jogador que tem a nota (cartão no campo ou linha dos suplentes); os golos no topo da página também
    ligam ao jogador, mas sem nota."""
    links = (f'a[href*="/players/{player_id}/"]',  # formato atual (visto em 16/12/2026); os outros são os anteriores
             f'a[href*="player={player_id}#"]', f'a[href*="player={player_id}&"]')
    return ", ".join(f'{link}:has([class*="PlayerRatingCSS"]):visible' for link in links)


def lineup_url(match_url: str) -> str:
    """Endereço do separador do onze ("…/2e2ylz#5868168" → "…/2e2ylz#5868168:tab=lineup")."""
    base, _, fragment = match_url.partition("#")
    match_id = fragment.split(":", 1)[0]
    return f"{base}#{match_id}:tab=lineup" if match_id else f"{base}#tab=lineup"


def border_color(image: Image.Image) -> tuple[int, int, int]:
    """Cor mais frequente na orla da imagem (o fundo da página, mesmo que a orla corte um pedaço de texto)."""
    width, height = image.size
    pixels = [image.getpixel((x, y)) for x in range(width) for y in (0, height - 1)]
    pixels += [image.getpixel((x, y)) for y in range(height) for x in (0, width - 1)]
    return Counter(pixels).most_common(1)[0][0]


def square(png: bytes) -> bytes:
    """Centra o recorte num quadrado da cor do fundo (fica bem ao lado da foto no X)."""
    image = Image.open(io.BytesIO(png)).convert("RGB")
    side = max(image.size)
    background = border_color(image)
    canvas = Image.new("RGB", (side, side), background)
    canvas.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    out = io.BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()
