"""Histórias que não interessam ao dono do bot (state/feedback.json), para o filtro das notícias aprender.

Só o workflow dos botões (buttons.yml) escreve este ficheiro.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .analyst import StoryFacts

FEEDBACK_FILE = "feedback.json"
MAX_REJECTED = 100
_IDENTITY = ("title", "player", "category")


class FeedbackStore:
    """Lista das histórias rejeitadas, da mais antiga para a mais recente."""

    def __init__(self, path: Path, persist: bool = True) -> None:
        """Cria o registo.

        Args:
            path: Ficheiro JSON (pode ainda não existir).
            persist: Se False, nunca grava (modo --dry-run).
        """
        self.path = path
        self.persist = persist

    def reject(self, story: StoryFacts, today: date) -> bool:
        """Junta uma história ao fim da lista. Lê sempre o ficheiro outra vez: pode ter mudado entretanto.

        Returns:
            False se a história já lá estava (o ficheiro não muda).
        """
        data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        rejected = data.get("rejected") or []
        entry = {"title": story.item.title, "player": story.player_name, "category": story.category,
                 "reason": None, "on": today.isoformat()}
        if any(all(known.get(key) == entry[key] for key in _IDENTITY) for known in rejected):
            return False
        data["rejected"] = [*rejected, entry][-MAX_REJECTED:]
        if self.persist:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return True
