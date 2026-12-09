"""Memória entre execuções: notícias e histórias já tratadas (ficheiro JSON guardado no repositório)."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path


def story_key(player_name: str, when: datetime) -> str:
    """Chave de uma história: o mesmo jogador no mesmo dia conta como uma só.

    Usa só o apelido (última palavra do nome), porque o LLM varia o nome entre notícias
    ("Suleiman" / "Mubarak Suleiman") e também a categoria da mesma proeza (recorde / exibição).
    Evita receber várias notificações do mesmo feito vindas de jornais diferentes.
    """
    words = re.sub(r"[^a-z0-9 ]+", " ", unicodedata.normalize("NFKD", player_name.lower())
                   .encode("ascii", "ignore").decode()).split()
    surname = words[-1] if words else "unknown"
    return f"{surname}:{when.date().isoformat()}"


class SeenStore:
    """Registo persistente do que já foi visto/enviado."""

    def __init__(self, path: Path, retention_days: int = 7) -> None:
        """Abre (ou cria) o registo.

        Args:
            path: Ficheiro JSON.
            retention_days: Entradas mais antigas do que isto são apagadas ao guardar.
        """
        self.path = path
        self.retention = timedelta(days=retention_days)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.items: dict[str, str] = data.get("items", {})
        self.stories: dict[str, str] = data.get("stories", {})
        self.meta: dict = data.get("meta", {})  # estado de outros módulos (ex.: calendário de jogos)

    def has_item(self, uid: str) -> bool:
        """Indica se a notícia já foi analisada."""
        return uid in self.items

    def has_story(self, key: str) -> bool:
        """Indica se a história já foi notificada."""
        return key in self.stories

    def add_item(self, uid: str, now: datetime | None = None) -> None:
        """Marca a notícia como analisada."""
        self.items[uid] = (now or datetime.now(UTC)).isoformat()

    def add_story(self, key: str, now: datetime | None = None) -> None:
        """Marca a história como notificada."""
        self.stories[key] = (now or datetime.now(UTC)).isoformat()

    def save(self, now: datetime | None = None) -> None:
        """Remove entradas antigas e grava o ficheiro."""
        cutoff = (now or datetime.now(UTC)) - self.retention
        for table in (self.items, self.stories):
            for key in [k for k, v in table.items() if datetime.fromisoformat(v) < cutoff]:
                del table[key]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"items": self.items, "stories": self.stories, "meta": self.meta}
        self.path.write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
