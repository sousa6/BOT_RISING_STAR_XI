"""Geração de gráficos para o X: cartão de estatísticas com números grandes sobre a foto do jogador."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

DEFAULT_FONT = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Anton-Regular.ttf"


@dataclass(frozen=True)
class CardStat:
    """Um número do cartão.

    Attributes:
        value: O número tal como aparece (ex.: "18", "83", "35.8").
        label: A legenda (ex.: "GOALS", "MINUTES PER GOAL").
    """

    value: str
    label: str


class StatCardRenderer:
    """Desenha um cartão 4:5 (1080×1350): foto a ocupar tudo, gradiente escuro à esquerda e uma coluna
    de números grandes com legendas, separados por traços dourados; o último número (o destaque) vai a dourado."""

    WIDTH, HEIGHT = 1080, 1350
    MARGIN_Y = 70
    COLUMN_X, COLUMN_W = 50, 360
    MAX_STATS = 4

    def __init__(self, font_path: Path = DEFAULT_FONT, accent: str = "#F2C14E", text: str = "#FFFFFF") -> None:
        """Cria o renderizador.

        Args:
            font_path: Fonte condensada (por omissão Anton, licença OFL).
            accent: Cor de destaque (traços e último número).
            text: Cor do texto normal.
        """
        self.font_path = str(font_path)
        self.accent = accent
        self.text = text

    def render(self, photo: bytes, stats: list[CardStat]) -> bytes:
        """Gera o cartão.

        Args:
            photo: Imagem do jogador (JPEG/PNG/WebP).
            stats: 2 a 4 números; usa-se no máximo MAX_STATS.

        Returns:
            JPEG do cartão.

        Raises:
            ValueError: se houver menos de 2 números ou a foto não puder ser lida.
        """
        stats = stats[: self.MAX_STATS]
        if len(stats) < 2:
            raise ValueError("São precisos pelo menos 2 números para o cartão")
        canvas = self._background(photo)
        draw = ImageDraw.Draw(canvas)
        block_h = (self.HEIGHT - 2 * self.MARGIN_Y) / len(stats)
        for index, stat in enumerate(stats):
            top = self.MARGIN_Y + index * block_h
            highlight = index == len(stats) - 1
            self._draw_block(draw, stat, top, block_h, highlight)
            if index < len(stats) - 1:
                y = int(top + block_h) - 2
                cx = self.COLUMN_X + self.COLUMN_W // 2
                draw.rectangle((cx - 85, y, cx + 85, y + 3), fill=self.accent)
        out = io.BytesIO()
        canvas.convert("RGB").save(out, format="JPEG", quality=92)
        return out.getvalue()

    def _background(self, photo: bytes) -> Image.Image:
        """Foto recortada para 4:5 com gradiente escuro à esquerda (onde ficam os números)."""
        try:
            image = ImageOps.exif_transpose(Image.open(io.BytesIO(photo))).convert("RGB")
        except Exception as exc:  # Pillow lança vários tipos de erro para imagens inválidas
            raise ValueError(f"Foto inválida: {exc}") from exc
        # Recorte "cover", ligeiramente puxado para a esquerda da foto para o jogador ficar à direita da coluna.
        image = ImageOps.fit(image, (self.WIDTH, self.HEIGHT), method=Image.Resampling.LANCZOS, centering=(0.35, 0.3))
        fade_end = int(self.WIDTH * 0.62)
        row = Image.new("L", (self.WIDTH, 1))
        row.putdata([int(235 * max(0.0, 1 - x / fade_end) ** 0.8) for x in range(self.WIDTH)])
        shade = row.resize((self.WIDTH, self.HEIGHT))
        dark = Image.new("RGB", (self.WIDTH, self.HEIGHT), (10, 12, 22))
        image = Image.composite(dark, image, shade)
        return Image.blend(image, Image.new("RGB", image.size, (0, 0, 0)), 0.12)

    def _draw_block(self, draw: ImageDraw.ImageDraw, stat: CardStat, top: float, height: float,
                    highlight: bool) -> None:
        """Desenha um número e a sua legenda, centrados na coluna."""
        label_lines = self._wrap(stat.label.upper(), 10)
        value_size = self._fit(stat.value, min(int(height * 0.58), 220), self.COLUMN_W)
        label_size = self._fit(max(label_lines, key=len), min(int(value_size * 0.3), 66), self.COLUMN_W)
        value_font = ImageFont.truetype(self.font_path, value_size)
        label_font = ImageFont.truetype(self.font_path, label_size)
        line_gap = int(label_size * 1.05)
        total = value_size * 1.05 + line_gap * len(label_lines)
        y = top + (height - total) / 2
        cx = self.COLUMN_X + self.COLUMN_W / 2
        colour = self.accent if highlight else self.text
        self._text(draw, (cx, y), stat.value, value_font, colour)
        y += value_size * 1.05
        for line in label_lines:
            self._text(draw, (cx, y), line, label_font, self.text)
            y += line_gap

    def _text(self, draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str,
              font: ImageFont.FreeTypeFont, colour: str) -> None:
        """Texto centrado horizontalmente, com sombra suave."""
        draw.text((xy[0] + 3, xy[1] + 3), text, font=font, fill=(0, 0, 0), anchor="mt")
        draw.text(xy, text, font=font, fill=colour, anchor="mt")

    def _fit(self, text: str, size: int, max_width: int) -> int:
        """Maior tamanho de letra (até `size`) em que o texto cabe na largura."""
        while size > 16:
            if ImageFont.truetype(self.font_path, size).getlength(text) <= max_width:
                return size
            size -= 4
        return size

    @staticmethod
    def _wrap(text: str, max_chars: int) -> list[str]:
        """Parte a legenda em linhas curtas (ex.: "MINUTES PER GOAL" → "MINUTES", "PER GOAL")."""
        lines: list[str] = []
        for word in text.split():
            if lines and len(lines[-1]) + 1 + len(word) <= max_chars:
                lines[-1] += " " + word
            else:
                lines.append(word)
        return lines or [""]



def crest_tile(crest: bytes, size: int = 1080, padding: float = 0.14) -> bytes:
    """Coloca um emblema centrado num quadrado branco (o formato usado nas notícias de transferência).

    Args:
        crest: Imagem do emblema (PNG com transparência ou JPEG).
        size: Lado do quadrado, em píxeis.
        padding: Margem à volta do emblema, em fração do lado.

    Returns:
        JPEG do quadrado.

    Raises:
        ValueError: se a imagem não puder ser lida.
    """
    try:
        image = Image.open(io.BytesIO(crest)).convert("RGBA")
    except Exception as exc:  # Pillow lança vários tipos de erro para imagens inválidas
        raise ValueError(f"Emblema inválido: {exc}") from exc
    inner = int(size * (1 - 2 * padding))
    image.thumbnail((inner, inner), Image.Resampling.LANCZOS)
    tile = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    tile.alpha_composite(image, ((size - image.width) // 2, (size - image.height) // 2))
    out = io.BytesIO()
    tile.convert("RGB").save(out, format="JPEG", quality=92)
    return out.getvalue()


def to_jpeg(data: bytes, max_side: int = 2048) -> bytes:
    """Converte qualquer imagem suportada pelo Pillow em JPEG, reduzindo-a se for muito grande.

    Raises:
        ValueError: se não for uma imagem legível.
    """
    try:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception as exc:  # Pillow lança vários tipos de erro para imagens inválidas
        raise ValueError(f"Imagem inválida: {exc}") from exc
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()
