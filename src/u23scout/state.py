"""Memória entre execuções: notícias e histórias já tratadas (ficheiro JSON guardado no repositório)."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SUFFIXES = {"jr", "junior", "sr", "ii", "iii"}


def story_key(player_name: str, when: datetime, kind: str = "") -> str:
    """Chave de uma história: o mesmo jogador, no mesmo dia e com o mesmo tipo de história, conta como uma só.

    O tipo (``kind``: "performance", "stats", "news"…) separa histórias diferentes do mesmo jogador no mesmo dia:
    uma notícia de transferência não impede a exibição desse dia. Fica à frente do apelido ("performance/silva"),
    por isso entra na comparação do apelido em same_story.

    Formato "apelido:dia" ou "apelido:dia:nome-próprio". O apelido e o dia decidem; o nome próprio, quando se
    sabe, só serve para separar jogadores diferentes com o mesmo apelido (Diego Gómez / Eloi Gómez). Assim
    "Suleiman" e "Mubarak Suleiman" continuam a ser a mesma história (o LLM varia o nome entre notícias), mas dois
    Gómez no mesmo dia já não se bloqueiam (ver same_story).
    """
    words = re.sub(r"[^a-z0-9 ]+", " ", unicodedata.normalize("NFKD", player_name.lower())
                   .encode("ascii", "ignore").decode()).split()
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    surname = words[-1] if words else "unknown"
    key = f"{kind}/{surname}:{when.date().isoformat()}" if kind else f"{surname}:{when.date().isoformat()}"
    return f"{key}:{words[0]}" if len(words) > 1 else key


def same_story(a: str, b: str) -> bool:
    """Indica se duas chaves são do mesmo jogador no mesmo dia.

    Mesmo apelido e dia, e nomes próprios compatíveis: iguais, um deles desconhecido, ou um é a inicial do outro
    ("j" e "jude").
    """
    surname_a, day_a, first_a = (a.split(":") + [""])[:3]
    surname_b, day_b, first_b = (b.split(":") + [""])[:3]
    if (surname_a, day_a) != (surname_b, day_b):
        return False
    if not first_a or not first_b or first_a == first_b:
        return True
    shorter, longer = sorted((first_a, first_b), key=len)
    return len(shorter) == 1 and longer.startswith(shorter)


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
        """Indica se a história (o mesmo jogador no mesmo dia) já foi notificada."""
        return key in self.stories or any(same_story(key, known) for known in self.stories)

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
