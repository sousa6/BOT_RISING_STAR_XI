"""Modo Flex da OpenAI: o mesmo modelo a metade do preço, com respostas mais lentas e sem capacidade garantida.

Só serve às execuções automáticas, em que ninguém está à espera. Um pedido que o Flex recuse ou que demore demais é
repetido no modo normal, e cada execução tem um tempo máximo de Flex, para acabar antes do limite do GitHub Actions.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from openai import APIConnectionError, BadRequestError, InternalServerError, OpenAI, OpenAIError, RateLimitError

log = logging.getLogger(__name__)

FLEX = "flex"
MIN_TIMEOUT = 10.0  # com menos tempo do que isto por gastar, um pedido Flex quase nunca chegaria ao fim


@dataclass(frozen=True)
class FlexConfig:
    """Secção llm_flex do config.yaml.

    Attributes:
        enabled: Se as execuções automáticas usam o Flex.
        timeout_seconds: Espera máxima por um pedido Flex, antes de o repetir no modo normal.
        max_seconds_per_run: Tempo total em pedidos Flex numa execução; a partir daí segue tudo no modo normal.
    """

    enabled: bool = False
    timeout_seconds: float = 120
    max_seconds_per_run: float = 300

    @classmethod
    def from_dict(cls, raw: dict | None) -> FlexConfig:
        """Lê a secção do config.yaml (ausente = desligado)."""
        raw = raw or {}
        return cls(enabled=bool(raw.get("enabled", False)),
                   timeout_seconds=float(raw.get("timeout_seconds", cls.timeout_seconds)),
                   max_seconds_per_run=float(raw.get("max_seconds_per_run", cls.max_seconds_per_run)))


class FlexTier:
    """Tenta cada pedido no Flex, dentro do tempo que resta à execução."""

    def __init__(self, config: FlexConfig, clock: Callable[[], float] = time.monotonic) -> None:
        """Cria o modo Flex de uma execução.

        Args:
            config: Limites de tempo.
            clock: Relógio em segundos (substituível nos testes).
        """
        self.config = config
        self.clock = clock
        self.spent = 0.0

    def create(self, client: OpenAI, request: dict) -> object | None:
        """Faz o pedido no Flex.

        Args:
            client: Cliente da OpenAI.
            request: Parâmetros de chat.completions.create.

        Returns:
            A resposta, ou None se o pedido tem de seguir no modo normal.

        Raises:
            OpenAIError: um erro que o modo normal também daria (ex.: chave inválida).
        """
        timeout = min(self.config.timeout_seconds, self.config.max_seconds_per_run - self.spent)
        if timeout < MIN_TIMEOUT:
            return None
        start = self.clock()
        try:
            # Sem as repetições do SDK: cada uma podia esperar o tempo todo outra vez.
            limited = client.with_options(timeout=timeout, max_retries=0)
            return limited.chat.completions.create(**request, service_tier=FLEX)
        except OpenAIError as exc:
            if not self._worth_retrying(exc):
                raise
            log.info("Flex indisponível (%s): o pedido segue no modo normal", type(exc).__name__)
            return None
        finally:
            self.spent += self.clock() - start
            if self.config.max_seconds_per_run - self.spent < MIN_TIMEOUT:
                log.info("Tempo de Flex desta execução esgotado (%.0f s): o resto segue no modo normal", self.spent)

    @staticmethod
    def _worth_retrying(exc: OpenAIError) -> bool:
        """Se o modo normal pode resultar: falta de capacidade, demora, falha do servidor ou modelo sem Flex."""
        if isinstance(exc, BadRequestError):
            return "service_tier" in str(exc) or FLEX in str(exc).lower()
        return isinstance(exc, APIConnectionError | RateLimitError | InternalServerError)  # inclui APITimeoutError
