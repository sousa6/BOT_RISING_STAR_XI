"""Gravação de um ficheiro de estado no GitHub enquanto outros workflows gravam no mesmo ramo.

Só para o GitHub Actions: cada tentativa deita fora o que houver na pasta (git reset --hard) e parte da última
versão do ramo. A alteração é aplicada de novo a essa versão, em vez de se juntarem duas versões do mesmo JSON;
assim duas gravações ao mesmo tempo não dão conflito nem perdem dados.
"""

from __future__ import annotations

import logging
import random
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

ATTEMPTS = 8
AUTHOR = ("-c", "user.name=github-actions[bot]",
          "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com")


class StateBranch:
    """Ramo do repositório onde vive o estado."""

    def __init__(self, folder: Path, name: str, sleep: Callable[[float], None] = time.sleep) -> None:
        """Cria o acesso ao ramo.

        Args:
            folder: Pasta dentro da cópia do repositório.
            name: Nome do ramo.
            sleep: Função de espera (substituível nos testes).
        """
        self.folder = folder
        self.name = name
        self.sleep = sleep

    def refresh(self) -> bool:
        """Passa para a última versão do ramo; False se o GitHub não responder."""
        return self._git("fetch", "--quiet", "--depth=1", "origin", self.name) and self._git(
            "reset", "--quiet", "--hard", "FETCH_HEAD")

    def save(self, path: Path, change: Callable[[], bool], message: str) -> bool:
        """Aplica uma alteração a um ficheiro e envia-a para o GitHub.

        Args:
            path: Ficheiro que a alteração escreve.
            change: Lê o ficheiro, altera-o e devolve False se não houver nada a mudar. Corre uma vez por tentativa.
            message: Mensagem do commit.

        Returns:
            False se não havia nada a mudar.

        Raises:
            RuntimeError: se o GitHub recusar todas as tentativas.
        """
        for attempt in range(ATTEMPTS):
            if attempt:
                self.sleep(attempt + random.random() * 3)  # ao acaso: duas gravações não voltam a coincidir
            if not self.refresh():
                continue
            if not change():
                return False
            if (self._git("add", str(path)) and self._git(*AUTHOR, "commit", "--quiet", "-m", message)
                    and self._git("push", "--quiet", "origin", f"HEAD:refs/heads/{self.name}")):
                return True
        raise RuntimeError(f"O GitHub não aceitou {path.name} em {ATTEMPTS} tentativas")

    def _git(self, *args: str) -> bool:
        """Corre um comando do git; False (e o erro no log) se falhar."""
        result = subprocess.run(["git", *args], cwd=self.folder, capture_output=True, text=True, check=False)
        if result.returncode:
            log.warning("git %s: %s", " ".join(a for a in args if a not in AUTHOR), result.stderr.strip()[:300])
        return result.returncode == 0
