"""Formatação de texto para o X: converte **negrito** em letras Unicode a negrito (o X não tem negrito nativo)."""

from __future__ import annotations

import re

# Primeiro carácter de cada bloco nos "Mathematical Alphanumeric Symbols" do Unicode.
_BOLD_BASES = {
    "sans": (0x1D5D4, 0x1D5EE, 0x1D7EC),   # 𝗔, 𝗮, 𝟬
    "serif": (0x1D400, 0x1D41A, 0x1D7CE),  # 𝐀, 𝐚, 𝟎
}
_BOLD_MARK = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)


def to_unicode_bold(text: str, style: str = "sans") -> str:
    """Converte letras A-Z, a-z e dígitos para negrito Unicode.

    Letras acentuadas (Ò, É, Ñ) e outros símbolos ficam como estão: não existem em negrito no Unicode.

    Args:
        text: Texto a converter.
        style: "sans" (𝗚𝗥𝗨𝗗𝗔) ou "serif" (𝐆𝐑𝐔𝐃𝐀).
    """
    upper, lower, digit = _BOLD_BASES[style]
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(upper + ord(ch) - ord("A")))
        elif "a" <= ch <= "z":
            out.append(chr(lower + ord(ch) - ord("a")))
        elif "0" <= ch <= "9":
            out.append(chr(digit + ord(ch) - ord("0")))
        else:
            out.append(ch)
    return "".join(out)


def render_bold_markers(text: str, style: str = "sans") -> str:
    """Substitui os trechos **assim** por negrito Unicode; com style "none" apenas remove os asteriscos.

    Args:
        text: Texto com marcadores **.
        style: "sans", "serif" ou "none".
    """
    if style == "none":
        return _BOLD_MARK.sub(r"\1", text)
    return _BOLD_MARK.sub(lambda m: to_unicode_bold(m.group(1), style), text)


def bold_age_bracket(text: str, age: int | None) -> str:
    """Põe dentro do negrito o parêntese da idade que vem logo a seguir a um nome a negrito.

    "**NAME** (19)" → "**NAME (19)**" e "**NAME** (19, CB)" → "**NAME (19, CB)**", como na conta.
    Só mexe no parêntese que começa pela idade do jogador, para não apanhar contagens de estatísticas
    ("**MOST CHANCES CREATED** (6)"). Texto já certo ou sem idade fica igual.

    Args:
        text: Rascunho com marcadores **.
        age: Idade do jogador enviada ao LLM, ou None.
    """
    if age is None:
        return text
    pattern = re.compile(r"\*\*([^*\n]+?)\*\*([ \t]*)\((" + re.escape(str(age)) + r"(?:\s*,\s*[^()*\n]{1,20})?)\)")
    return pattern.sub(lambda m: f"**{m.group(1)}{m.group(2)}({m.group(3)})**", text)


def x_length(text: str) -> int:
    """Comprimento aproximado como o X o conta: latim e pontuação valem 1; emoji e negrito Unicode valem 2."""
    total = 0
    for ch in text:
        cp = ord(ch)
        light = cp <= 4351 or 8192 <= cp <= 8205 or 8208 <= cp <= 8223 or 8242 <= cp <= 8247
        if 0xFE00 <= cp <= 0xFE0F or cp == 0x200D or 0xE0020 <= cp <= 0xE007F:
            continue  # seletores de variação, ZWJ e tags de bandeira não contam à parte
        total += 1 if light else 2
    return total
