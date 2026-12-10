"""Bandeiras emoji a partir de códigos ISO 3166 (sem tabelas de países: o código vem da Wikidata ou do LLM)."""

from __future__ import annotations

import re

_ALPHA2 = re.compile(r"^[A-Z]{2}$")
_SUBDIVISION = re.compile(r"^GB-(ENG|SCT|WLS)$")  # as únicas subdivisões com bandeira emoji
_REGIONAL_A = 0x1F1E6
_BLACK_FLAG = "\U0001F3F4"
_TAG_CANCEL = "\U000E007F"


def flag_emoji(code: str | None) -> str:
    """Bandeira de um país ("ES" → 🇪🇸) ou de uma nação do Reino Unido ("GB-ENG" → 🏴󠁧󠁢󠁥󠁮󠁧󠁿).

    Args:
        code: Código ISO 3166-1 alpha-2, ou ISO 3166-2 de Inglaterra, Escócia ou País de Gales.

    Returns:
        A bandeira, ou "" se o código faltar ou não for válido (nunca se inventa uma bandeira).
    """
    code = (code or "").strip().upper()
    if _ALPHA2.match(code):
        return "".join(chr(_REGIONAL_A + ord(ch) - ord("A")) for ch in code)
    if _SUBDIVISION.match(code):
        tags = "".join(chr(0xE0000 + ord(ch)) for ch in code.replace("-", "").lower())
        return _BLACK_FLAG + tags + _TAG_CANCEL
    return ""
