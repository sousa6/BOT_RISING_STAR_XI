"""Histórias que o dono da conta marcou como «Não interessa»: leitura e exemplos para a triagem do LLM.

O ficheiro (state/feedback.json) é escrito pelo botão do Telegram; aqui só é lido. Formato, com a mais recente no fim:
``{"rejected": [{"title": str, "player": str, "category": str, "reason": str|null, "on": "YYYY-MM-DD"}]}``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MAX_EXAMPLES = 20
_MAX_FIELD_CHARS = 200

FEEDBACK_PROMPT = """

The owner of the account received the stories below and marked them as NOT INTERESTING. Learn what TYPE of story each
one is (kind of news, level of the club and competition, local angle, lack of substance) and give interest 1 or 2 to
items of the same type, about ANY player. Do not ban the player, club or country: a different and stronger type of
story about them keeps its normal score. Stories that merely share a name or a topic with these are not the same type.
Rejected by the owner, newest first (examples only, not items to triage):
"""


@dataclass(frozen=True)
class RejectedStory:
    """Uma história que não interessou ao dono da conta.

    Attributes:
        title: Título da notícia.
        player: Jogador.
        category: Tipo de história (ver analyst.CATEGORIES).
        reason: Motivo, se tiver sido indicado.
    """

    title: str
    player: str = ""
    category: str = ""
    reason: str = ""


def load_rejections(path: Path, limit: int = MAX_EXAMPLES) -> list[RejectedStory]:
    """Rejeições mais recentes, da mais nova para a mais antiga.

    Ficheiro em falta, vazio ou mal formado conta como não haver rejeições: nunca impede a execução. Entradas sem
    título ou que não sejam objetos são ignoradas.

    Args:
        path: Caminho do feedback.json.
        limit: Número máximo de rejeições devolvidas.
    """
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("Feedback ignorado (%s): %s", path.name, exc)
        return []
    entries = data.get("rejected") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    stories = [RejectedStory(**{name: _field(entry, name) for name in ("title", "player", "category", "reason")})
               for entry in entries if isinstance(entry, dict) and _field(entry, "title")]
    return stories[::-1][:limit]


def feedback_prompt(rejections: list[RejectedStory]) -> str:
    """Texto a juntar às instruções da triagem (vazio se não há rejeições)."""
    if not rejections:
        return ""
    lines = [f"- [{r.category or 'news'}] {r.title}" + (f" (player: {r.player})" if r.player else "")
             + (f" — owner's reason: {r.reason}" if r.reason else "") for r in rejections]
    return FEEDBACK_PROMPT + "\n".join(lines)


def _field(entry: dict, name: str) -> str:
    """Campo de texto numa só linha e com tamanho limitado (os títulos vêm de fora)."""
    value = entry.get(name)
    return " ".join(value.split())[:_MAX_FIELD_CHARS] if isinstance(value, str) else ""
