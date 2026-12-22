"""Regras dos workflows do GitHub Actions que já falharam em produção."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_scout_starts_from_the_latest_state_of_the_branch():
    """Sem `ref`, uma execução em fila usa o commit de quando foi criada e entra em conflito ao gravar o estado."""
    steps = yaml.safe_load((WORKFLOWS / "scout.yml").read_text(encoding="utf-8"))["jobs"]["scout"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ github.ref_name }}"
