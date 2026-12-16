"""Espera crescente antes de voltar a tentar uma história cujo copy falhou.

Algumas fontes (líderes de estatísticas, números da época, listas de talentos) voltam a oferecer a mesma história em
cada execução até ela ser enviada. Se o LLM não conseguir escrever um copy válido, repetir o pedido de 10 em 10
minutos só gasta chamadas: cada falha seguida faz esperar mais (1 h, 6 h e depois 24 h) até à tentativa seguinte.

Só contam as falhas do copy. Uma história já escrita que o Telegram não recebeu volta a ser tentada na execução
seguinte.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

DELAYS = (timedelta(hours=1), timedelta(hours=6), timedelta(hours=24))  # a última repete-se
RETENTION = timedelta(days=7)
_UID_DATE = re.compile(r"-?(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


def stable_key(uid: str) -> str:
    """Identificador da história sem a data do dia ("season-87-12-2026-12-16" → "season-87-12")."""
    return _UID_DATE.sub("", uid)


class CopyBackoff:
    """Registo persistente das histórias cujo copy falhou e de quando podem ser tentadas outra vez."""

    def __init__(self, meta: dict) -> None:
        """Abre o registo.

        Args:
            meta: Secção "meta" do estado (tudo fica em meta["copy_backoff"]).
        """
        self.failures: dict[str, dict] = meta.setdefault("copy_backoff", {})  # história → {count, until}

    def waiting(self, uid: str, now: datetime) -> bool:
        """Indica se a história ainda está à espera depois de um copy falhado."""
        entry = self.failures.get(stable_key(uid))
        return entry is not None and now < datetime.fromisoformat(entry["until"])

    def record(self, uid: str, written: bool, now: datetime) -> None:
        """Regista uma tentativa: um copy escrito apaga as falhas anteriores; um copy falhado aumenta a espera.

        Args:
            uid: Identificador da história (a data do dia é ignorada).
            written: Se houve um copy válido, mesmo que o envio tenha falhado.
            now: Momento da tentativa.
        """
        self._prune(now)
        key = stable_key(uid)
        if written:
            self.failures.pop(key, None)
            return
        count = self.failures.get(key, {}).get("count", 0) + 1
        until = now + DELAYS[min(count, len(DELAYS)) - 1]
        self.failures[key] = {"count": count, "until": until.isoformat()}
        log.info("Copy falhado %d vez(es) para %s: só volta a ser tentado depois de %s", count, key,
                 until.strftime("%d/%m %H:%M UTC"))

    def _prune(self, now: datetime) -> None:
        """Esquece as histórias que nenhuma fonte voltou a oferecer (espera acabada há mais de RETENTION)."""
        cutoff = now - RETENTION
        for key in [k for k, v in self.failures.items() if datetime.fromisoformat(v["until"]) < cutoff]:
            del self.failures[key]
