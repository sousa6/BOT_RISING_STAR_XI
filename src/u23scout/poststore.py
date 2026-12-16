"""Histórias enviadas há pouco tempo, guardadas para os botões das mensagens (state/posts.json).

Só as execuções automáticas (scout.yml) escrevem este ficheiro; o workflow dos botões (buttons.yml) lê-o. Cada
história ocupa uma linha, só com os campos preenchidos, para o ficheiro e as diferenças no git ficarem pequenos.
"""

from __future__ import annotations

import json
import re
import secrets
import types
from dataclasses import MISSING, Field, dataclass, fields, is_dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Union, get_args, get_origin, get_type_hints

from .analyst import StoryFacts

POSTS_FILE = "posts.json"
RETENTION = timedelta(days=3)
MAX_POSTS = 400  # saem cerca de 90 histórias por dia
_POST_ID = re.compile(r"^[0-9a-f]{12}$")
_STORY_SKIP = ("card_stats", "previous_copies")  # refeitos a cada copy
_ITEM_SKIP = ("summary", "body")                 # texto da notícia: não é preciso e o repositório é público


@dataclass(frozen=True)
class StoredPost:
    """Uma história já enviada.

    Attributes:
        story: Factos da história, tal como estavam antes de escrever o copy.
        copy: Copy enviado.
        topic: Assunto (tópico do chat) para onde seguiu.
    """

    story: StoryFacts
    copy: str
    topic: str | None = None


def new_post_id(now: datetime) -> str:
    """Id curto de uma história: 8 algarismos hexadecimais com a hora do envio e 4 ao acaso."""
    return f"{int(now.timestamp()):08x}{secrets.token_hex(2)}"


def sent_at(post_id: str) -> datetime | None:
    """Hora do envio que está no id, ou None se o id não tiver o formato certo."""
    return datetime.fromtimestamp(int(post_id[:8], 16), UTC) if _POST_ID.match(post_id) else None


class PostStore:
    """Registo das histórias enviadas nos últimos dias."""

    def __init__(self, path: Path, persist: bool = True) -> None:
        """Abre (ou cria) o registo.

        Args:
            path: Ficheiro JSON.
            persist: Se False, nunca grava (modo --dry-run).
        """
        self.path = path
        self.persist = persist
        self.posts: dict[str, dict] = {}
        self.reload()

    def reload(self) -> None:
        """Lê outra vez o ficheiro."""
        self.posts = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def add(self, story: StoryFacts, copy: str, topic: str | None, now: datetime | None = None) -> str:
        """Guarda uma história e grava logo o ficheiro (os botões já enviados têm de continuar a funcionar).

        Returns:
            O id da história.
        """
        now = now or datetime.now(UTC)
        post_id = new_post_id(now)
        data = encode(story)
        for key in _STORY_SKIP:
            data.pop(key, None)
        data["item"].update(dict.fromkeys(_ITEM_SKIP, ""))
        self.posts[post_id] = {"copy": copy, "topic": topic, "story": data}
        self._prune(now)
        if self.persist:
            self._save()
        return post_id

    def get(self, post_id: str) -> StoredPost | None:
        """A história com este id, ou None se não existir (ou já tiver saído do registo)."""
        data = self.posts.get(post_id)
        return StoredPost(decode(StoryFacts, data["story"]), data["copy"], data.get("topic")) if data else None

    def _prune(self, now: datetime) -> None:
        """Retira as histórias antigas e, acima do limite, as primeiras (o id começa pela hora do envio)."""
        recent = [key for key in sorted(self.posts) if (when := sent_at(key)) and when >= now - RETENTION]
        self.posts = {key: self.posts[key] for key in recent[-MAX_POSTS:]}

    def _save(self) -> None:
        """Grava o ficheiro, com uma história por linha."""
        rows = [f"{json.dumps(key)}: {json.dumps(data, ensure_ascii=False)}" for key, data in self.posts.items()]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{\n" + ",\n".join(rows) + "\n}\n", encoding="utf-8")


def encode(value: Any) -> Any:
    """Converte um valor para JSON; nas dataclasses, os campos com o valor por omissão ficam de fora."""
    if is_dataclass(value):
        pairs = ((f, getattr(value, f.name)) for f in fields(value))
        return {f.name: encode(v) for f, v in pairs if v != _default(f)}
    if isinstance(value, list | tuple):
        return [encode(v) for v in value]
    return value.isoformat() if isinstance(value, date) else value


def decode(kind: Any, data: Any) -> Any:
    """Refaz um valor do tipo indicado a partir do que encode() devolveu.

    Campos que a dataclass já não tem são ignorados e os que faltam ficam com o valor por omissão: um ficheiro
    gravado por outra versão do código continua a servir.
    """
    args = get_args(kind)
    if get_origin(kind) in (Union, types.UnionType):
        return None if data is None else decode(next(a for a in args if a is not types.NoneType), data)
    if get_origin(kind) is list:
        return [decode(args[0], v) for v in data]
    if get_origin(kind) is tuple:
        kinds = [args[0]] * len(data) if args[-1] is Ellipsis else args
        return tuple(decode(k, v) for k, v in zip(kinds, data, strict=True))
    if is_dataclass(kind):
        hints = get_type_hints(kind)
        return kind(**{name: decode(hints[name], v) for name, v in data.items() if name in hints})
    return kind.fromisoformat(data) if kind in (date, datetime) else data


def _default(field: Field) -> Any:
    """Valor por omissão de um campo (MISSING se for obrigatório)."""
    return field.default_factory() if field.default_factory is not MISSING else field.default
