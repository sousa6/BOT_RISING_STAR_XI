"""Tópicos do chat do Telegram: em que assunto cai cada história.

Os tópicos são criados uma vez (`python -m u23scout.main --setup-topics`) e os seus números ficam em
state/topics.json. Sem esse ficheiro, tudo segue para o chat geral.
"""

from __future__ import annotations

import json
from pathlib import Path

from .analyst import StoryFacts

PERFORMANCES, TALENTS, SEASON, STATISTICAL, NEWS = "performances", "talents", "season", "statistical", "news"

TOPIC_NAMES = {
    PERFORMANCES: "⚽ Performances",
    TALENTS: "📋 Listas Sub-23",
    SEASON: "📊 Season Stats",
    STATISTICAL: "🏅 Statistical Stats",
    NEWS: "📰 News",
}


def topic_of(story: StoryFacts, post_format: str = "") -> str:
    """Tópico de uma história.

    Args:
        story: História a publicar.
        post_format: Tipo de tweet escolhido; "season" são totais de uma época, também quando vêm de uma notícia.
    """
    if story.talents:
        return TALENTS
    if story.season_totals or post_format == "season":
        return SEASON
    if story.leads or story.ranking or story.category == "stats" or post_format == "comparison":
        return STATISTICAL
    return PERFORMANCES if story.category in ("performance", "record") else NEWS


def load_topics(path: Path) -> dict[str, int]:
    """Números dos tópicos já criados (vazio se ainda não há nenhum)."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {key: int(value) for key, value in data.items() if key in TOPIC_NAMES}


def save_topics(path: Path, topics: dict[str, int]) -> None:
    """Grava os números dos tópicos."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(topics, indent=1) + "\n", encoding="utf-8")
