"""Saúde do bot: o que cada execução enviou, gastou e falhou, somado por dia (UTC) em meta["health"].

As falhas são recolhidas do próprio log (HealthHandler conta os WARNING e ERROR de todos os módulos), por isso um
aviso novo aparece no resumo sem ser preciso registá-lo em lado nenhum. O texto do resumo está em health_report.py.

O estado fica num repositório público e os erros do requests trazem o endereço completo, com o token do Telegram:
tudo o que vem de uma mensagem de erro passa por sanitize() antes de ser guardado.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from urllib.parse import quote

LLM_CALLS = "llm"
SENT = "sent:"  # seguido do tópico: "sent:news"
COUNTERS: Counter[str] = Counter()  # contagens da execução em curso, partilhadas por todos os módulos

HISTORY_DAYS = 8  # a véspera e os 7 dias anteriores, para saber o que costuma sair
MAX_KINDS = 40  # tipos de falha guardados por dia
MAX_SUBJECTS = 40  # jogadores/fontes guardados por tipo de falha
OTHER_KINDS = "||Outros avisos"  # para onde vão os tipos de falha acima de MAX_KINDS

_HTTP_STATUS = re.compile(r"\b([45]\d\d) (?:Client|Server) Error|Error code: ([45]\d\d)")
_REDACTIONS = (
    (re.compile(r"https?://(?:[^\s/@]*@)?([\w.-]+)\S*", re.I), r"\1"),  # de um endereço fica só o site
    (re.compile(r"\burl: ?/\S*", re.I), "url: …"),  # caminho nos erros de ligação do requests
    (re.compile(r"/bot\d[^\s/]*"), "/bot***"),
    (re.compile(r"\d{6,}(?::|%3A)[\w-]{10,}", re.I), "***"),  # token do Telegram
    (re.compile(r"\bbearer\s+\S+", re.I), "***"),
    (re.compile(r"((?:token|key|secret|password)[\"']?\s*[=:]\s*[\"']?)[^\s\"',&]+", re.I), r"\1***"),
    (re.compile(r"\b(?:sk|org|proj)[-_][\w*-]{6,}"), "***"),  # chaves e contas da OpenAI
    (re.compile(r"-?\d{9,}"), "***"),  # números de chats
    (re.compile(r"(?=[\w-]*\d)[\w-]{32,}"), "***"),  # qualquer código comprido
)


def sanitize(text: str, secrets: Iterable[str] = ()) -> str:
    """Tira de um texto tudo o que possa ser segredo: valores conhecidos, endereços, tokens e chaves.

    Args:
        text: Mensagem de log ou de erro.
        secrets: Valores secretos desta execução, apagados onde quer que apareçam.
    """
    for secret in secrets:
        for form in (secret, quote(secret, safe="")):
            text = text.replace(form, "***")
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())


def shorten(text: str, limit: int) -> str:
    """Corta um texto comprido, com reticências."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class HealthHandler(logging.Handler):
    """Conta os avisos e erros de uma execução, agrupados por módulo, erro HTTP e modelo da mensagem.

    O modelo é a mensagem antes de preenchida ("Feed %s falhou: %s"): a mesma falha em jogadores ou fontes
    diferentes fica junta. O primeiro valor, se for um nome, diz quem foi afetado.
    """

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        """Cria o contador.

        Args:
            secrets: Valores que nunca podem ser guardados.
        """
        super().__init__(logging.WARNING)
        self.secrets = tuple(secrets)
        self.issues: dict[str, dict] = {}

    def emit(self, record: logging.LogRecord) -> None:
        """Conta um aviso."""
        try:
            first = record.args[0] if isinstance(record.args, tuple) and record.args else None
            named = isinstance(first, str) and not first.isdigit() and "://" not in first
            self._add(record.name.rpartition(".")[2], str(record.msg), record.getMessage(), first if named else "")
        except Exception:
            self.handleError(record)

    def add_crash(self, error: BaseException) -> None:
        """Conta o erro que interrompeu a execução."""
        name = type(error).__name__
        self._add("run", f"Execução interrompida ({name})", f"{name}: {error}", name)

    def _add(self, module: str, template: str, message: str, subject: str) -> None:
        """Soma uma ocorrência, já sem segredos."""
        status = _HTTP_STATUS.search(message)
        reason = (status[1] or status[2]) if status else ""
        issue = self.issues.setdefault(f"{module}|{reason}|{shorten(sanitize(template, self.secrets), 80)}",
                                       {"n": 0, "who": set(), "ex": shorten(sanitize(message, self.secrets), 160)})
        issue["n"] += 1
        if subject:
            issue["who"].add(shorten(sanitize(subject, self.secrets), 60))


class HealthLog:
    """Totais por dia, guardados no estado.

    Formato: {"since": início da contagem, "reported": último dia com resumo enviado, "days": {dia: {"runs", "llm",
    "sent": {tópico: n}, "issues": {tipo: {"n", "runs", "who": {nome: execuções}, "ex": exemplo}}}}}.
    """

    def __init__(self, state: dict) -> None:
        """Abre o registo.

        Args:
            state: Secção do estado (alterada no próprio dicionário).
        """
        self.state = state
        self.days: dict[str, dict] = state.setdefault("days", {})

    def day(self, day: date) -> dict:
        """Totais de um dia (vazio se o bot não correu)."""
        return self.days.get(day.isoformat(), {})

    def add_run(self, started: datetime, counters: Counter[str], issues: dict[str, dict]) -> None:
        """Soma uma execução ao dia em que começou e apaga o que já não faz falta."""
        self.state.setdefault("since", started.isoformat(timespec="minutes"))
        day = self.days.setdefault(started.date().isoformat(), {"runs": 0, "llm": 0, "sent": {}, "issues": {}})
        day["runs"] += 1
        day["llm"] += counters[LLM_CALLS]
        for name, count in counters.items():
            if name.startswith(SENT):
                topic = name.removeprefix(SENT)
                day["sent"][topic] = day["sent"].get(topic, 0) + count
        for key, issue in issues.items():
            self._add_issue(day["issues"], key, issue)
        self._prune(started.date())

    @staticmethod
    def _add_issue(issues: dict[str, dict], key: str, issue: dict) -> None:
        """Junta uma falha desta execução às do dia."""
        if key not in issues and len(issues) >= MAX_KINDS:
            key = OTHER_KINDS
        total = issues.setdefault(key, {"n": 0, "runs": 0, "who": {}, "ex": issue["ex"]})
        total["n"] += issue["n"]
        total["runs"] += 1
        for name in sorted(issue["who"]):
            if name in total["who"] or len(total["who"]) < MAX_SUBJECTS:
                total["who"][name] = total["who"].get(name, 0) + 1

    def _prune(self, today: date) -> None:
        """Apaga os dias antigos; o detalhe das falhas só faz falta na véspera e no dia antes, com que se compara."""
        oldest, detailed = ((today - timedelta(days=n)).isoformat() for n in (HISTORY_DAYS, 2))
        for day in [d for d in self.days if d < oldest]:
            del self.days[day]
        for day, totals in self.days.items():
            if day < detailed:
                totals.pop("issues", None)

    def started_on(self) -> date | None:
        """Dia em que a contagem começou (esse dia está incompleto)."""
        return datetime.fromisoformat(self.state["since"]).date() if "since" in self.state else None

    def is_pending(self, day: date) -> bool:
        """Indica se falta enviar o resumo de um dia (só há dados a partir do início da contagem)."""
        started = self.started_on()
        return started is not None and started <= day and self.state.get("reported") != day.isoformat()

    def mark_reported(self, day: date) -> None:
        """Regista que o resumo do dia foi entregue."""
        self.state["reported"] = day.isoformat()
