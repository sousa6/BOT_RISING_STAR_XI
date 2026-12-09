"""Sessão HTTP partilhada, com User-Agent genérico e timeouts."""

from __future__ import annotations

import time

import requests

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


WIKIMEDIA_USER_AGENT = "u23-scout/0.1 (personal football news monitor; python-requests)"


def wikimedia_get(session: requests.Session, url: str, params: dict | None = None,
                  retries: int = 3, max_wait: float = 20.0) -> requests.Response:
    """GET às APIs da Wikimedia com User-Agent próprio (exigido pela política deles) e nova tentativa em 429/503.

    Args:
        session: Sessão HTTP partilhada.
        url: Endereço da API ou do ficheiro.
        params: Parâmetros da query string.
        retries: Tentativas extra quando o serviço pede para abrandar.
        max_wait: Espera máxima por tentativa, em segundos.

    Returns:
        A resposta (já validada com raise_for_status).
    """
    for attempt in range(retries + 1):
        response = session.get(url, params=params, timeout=DEFAULT_TIMEOUT,
                               headers={"User-Agent": WIKIMEDIA_USER_AGENT})
        if response.status_code not in (429, 503) or attempt == retries:
            break
        retry_after = response.headers.get("Retry-After", "")
        time.sleep(min(float(retry_after) if retry_after.isdigit() else 3.0 * (attempt + 1), max_wait))
    response.raise_for_status()
    return response
