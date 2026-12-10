"""Sessão HTTP partilhada, com User-Agent genérico e timeouts."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import requests

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; u23-scout/0.1; personal news monitor)"
DEFAULT_TIMEOUT = 15


def build_session() -> requests.Session:
    """Cria uma sessão requests com cabeçalhos por omissão.

    Returns:
        Sessão configurada para reutilizar ligações entre pedidos.
    """
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en,pt;q=0.8"})
    return session


class Throttle:
    """Garante um intervalo mínimo entre pedidos ao mesmo serviço (evita recusas por excesso de pedidos)."""

    def __init__(self, min_interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o regulador.

        Args:
            min_interval: Segundos mínimos entre dois pedidos.
            clock: Relógio monotónico (substituível nos testes).
            sleep: Função de espera (substituível nos testes).
        """
        self.min_interval = min_interval
        self.clock = clock
        self.sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        """Espera o necessário antes do próximo pedido e regista-o."""
        if self._last is not None:
            remaining = self.min_interval - (self.clock() - self._last)
            if remaining > 0:
                self.sleep(remaining)
        self._last = self.clock()


WIKIMEDIA_USER_AGENT = "u23-scout/0.1 (personal football news monitor; python-requests)"


class WaitBudget:
    """Total de segundos que uma execução aceita esperar quando um serviço pede para abrandar.

    Os IPs partilhados do GitHub Actions são travados com frequência pela Wikimedia (429 com Retry-After).
    Sem um teto, uma execução pode passar vários minutos parada; com ele, depois de gasto o orçamento,
    os pedidos travados falham logo e a execução termina a tempo da seguinte.
    """

    def __init__(self, seconds: float) -> None:
        """Cria o orçamento.

        Args:
            seconds: Segundos de espera permitidos em toda a execução.
        """
        self.remaining = seconds

    def take(self, wanted: float) -> float:
        """Reserva tempo de espera.

        Args:
            wanted: Segundos que o serviço pediu.

        Returns:
            Segundos concedidos (0 se o orçamento acabou).
        """
        granted = max(0.0, min(wanted, self.remaining))
        self.remaining -= granted
        return granted


WIKIMEDIA_WAITS = WaitBudget(60.0)  # partilhado por todos os pedidos à Wikimedia de uma execução


def wikimedia_get(session: requests.Session, url: str, params: dict | None = None,
                  retries: int = 3, max_wait: float = 10.0, budget: WaitBudget | None = None,
                  sleep=time.sleep) -> requests.Response:
    """GET às APIs da Wikimedia com User-Agent próprio (exigido pela política deles) e nova tentativa em 429/503.

    Args:
        session: Sessão HTTP partilhada.
        url: Endereço da API ou do ficheiro.
        params: Parâmetros da query string.
        retries: Tentativas extra quando o serviço pede para abrandar.
        max_wait: Espera máxima por tentativa, em segundos.
        budget: Orçamento de espera da execução (por omissão, o partilhado WIKIMEDIA_WAITS).
        sleep: Função de espera (substituível nos testes).

    Returns:
        A resposta (já validada com raise_for_status).

    Raises:
        requests.HTTPError: se o serviço continuar a recusar ou o orçamento de espera tiver acabado.
    """
    budget = budget or WIKIMEDIA_WAITS
    for attempt in range(retries + 1):
        response = session.get(url, params=params, timeout=DEFAULT_TIMEOUT,
                               headers={"User-Agent": WIKIMEDIA_USER_AGENT})
        if response.status_code not in (429, 503) or attempt == retries:
            break
        retry_after = response.headers.get("Retry-After", "")
        wanted = min(float(retry_after) if retry_after.isdigit() else 3.0 * (attempt + 1), max_wait)
        granted = budget.take(wanted)
        if granted <= 0:
            log.warning("Wikimedia pediu para abrandar (%d) e o tempo de espera da execução acabou",
                        response.status_code)
            break
        log.info("Wikimedia pediu para abrandar (%d): espera de %.0f s", response.status_code, granted)
        sleep(granted)
    response.raise_for_status()
    return response
