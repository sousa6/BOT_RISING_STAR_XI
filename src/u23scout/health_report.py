"""Resumo diário da saúde do bot: uma mensagem por dia, no chat geral, para quem não lê os logs.

O primeiro sinal diz se há algo para ver: ⚠️ com uma falha persistente, poucas execuções ou um assunto que deixou de
sair; ✅ nos restantes casos (recusas de rotina e falhas passageiras incluídas).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from .config import HealthReportConfig
from .health import COUNTERS, HISTORY_DAYS, HealthHandler, HealthLog, shorten
from .notifier import Notifier
from .state import SeenStore
from .topics import TOPIC_NAMES

log = logging.getLogger(__name__)

WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")
MAX_LINES = 5  # falhas mostradas
MAX_NAMES = 3  # jogadores/fontes mostrados por falha
PERSISTENT_RUNS = 5  # execuções com a mesma falha a partir das quais deixa de ser passageira
FEW_RUNS = 0.75  # abaixo desta parte das execuções esperadas, o bot esteve parado


@dataclass(frozen=True)
class FailureKind:
    """Tradução de um tipo de falha para linguagem corrente.

    Attributes:
        pattern: Expressão que reconhece o modelo da mensagem de log.
        text: O que aparece no resumo; vazio para não mostrar.
        reason: Só com este erro HTTP (ex.: "429"); None para qualquer um.
        alert_runs: Execuções com a falha a partir das quais há algo para ver.
        per_source: Conta as execuções de cada fonte em separado: várias fontes a falhar uma vez é passageiro.
        rare: Só se tenta de longe a longe (um texto falhado espera até 24 h pela tentativa seguinte): falhar também na
            véspera, no mesmo jogador se houver nomes, já não é passageiro.
        routine: Acontece todos os dias e não pede atenção, a não ser que seja sempre a mesma fonte.
        show_names: Mostrar os jogadores ou as fontes afetadas.
    """

    pattern: str
    text: str
    reason: str | None = None
    alert_runs: int = PERSISTENT_RUNS
    per_source: bool = False
    rare: bool = False
    routine: bool = False
    show_names: bool = True


SOURCES_DOWN = "Fontes de notícias sem resposta"

# O que só se tenta algumas vezes por dia (textos, prints, envios) alerta mais cedo: em 15/12/2026 o print estava
# avariado e só falhou em 4 execuções; no mesmo dia, o feed do Record falhou em 4 de 143, de passagem.
FAILURE_KINDS = (
    FailureKind(r"^Copy vazio", ""),  # repete o aviso do redator (a linha seguinte)
    FailureKind(r"^Sem tweet válido", "A IA não conseguiu escrever o texto", alert_runs=3, rare=True),
    FailureKind(r"^Print FotMob", "O print da nota do FotMob falhou", alert_runs=3, rare=True, show_names=False),
    FailureKind(r"^Feed ", "pesquisas de notícias recusadas por excesso de pedidos", reason="429", routine=True),
    FailureKind(r"^(Feed )?%s falhou", SOURCES_DOWN, per_source=True),
    FailureKind(r"^Wikimedia pediu", "pedidos da Wikipédia para abrandar", routine=True),
    FailureKind(r"^Telegram ", "O Telegram não aceitou uma mensagem", alert_runs=3, show_names=False),
    FailureKind(r"^Tópico ", "Um tópico do chat não existe e as mensagens foram para o geral", alert_runs=3,
                show_names=False),
    FailureKind(r"^Resposta do LLM", "A IA respondeu num formato errado e teve de repetir"),
    FailureKind(r"Transfermarkt", "Os dados do Transfermarkt não chegaram", show_names=False),
    FailureKind(r"^(Página do jogador|Plantel|Estatísticas da liga|Equipas da liga|Ranking de golos|Calendário FotMob"
                r"|Jogo FotMob)", "Páginas do FotMob que não abriram", show_names=False),
    FailureKind(r"^Execução interrompida \(LLMError", "O bot parou a meio porque a IA falhou", alert_runs=3,
                show_names=False),
    FailureKind(r"^Execução interrompida \(KeyboardInterrupt", "O bot foi interrompido antes de acabar", alert_runs=3,
                show_names=False),
    FailureKind(r"^Execução interrompida", "O bot parou a meio por um erro inesperado", alert_runs=3),
)


@dataclass
class Failure:
    """Uma falha pronta a mostrar (junta os tipos com o mesmo texto)."""

    text: str
    count: int = 0
    names: Counter[str] = field(default_factory=Counter)
    persistent: bool = False
    routine: bool = False

    def line(self) -> str:
        """Linha do resumo: o quê, quantas vezes e quem."""
        mark = "⚠️" if self.persistent else "•"
        line = f"{mark} {self.text}, {plural(self.count, 'vez', 'vezes')}"
        if not self.names:
            return line
        shown = [f"{shorten(name, 40)} ×{count}" for name, count in self.names.most_common(MAX_NAMES)]
        hidden = len(self.names) - len(shown)
        return f"{line}: {', '.join(shown)}" + (f" e mais {hidden}" if hidden else "")


def plural(count: int, one: str, many: str) -> str:
    """Contagem com a palavra no singular ou no plural ("1 vez", "3 vezes")."""
    return f"{count} {one if count == 1 else many}"


def find_kind(template: str, reason: str, example: str) -> FailureKind:
    """Tradução de um tipo de falha; os que ninguém traduziu aparecem com a mensagem do log."""
    for kind in FAILURE_KINDS:
        if re.search(kind.pattern, template) and kind.reason in (None, reason):
            return kind
    return FailureKind("", f"Outro aviso («{shorten(example, 120)}»)", show_names=False)


def read_failures(issues: dict[str, dict], runs: int, before: dict[str, dict]) -> list[Failure]:
    """Agrupa as falhas de um dia: primeiro as persistentes, depois as mais repetidas.

    Args:
        issues: Falhas guardadas por HealthLog.
        runs: Execuções do dia.
        before: Falhas do dia anterior.
    """
    found: dict[str, Failure] = {}

    def add(text: str, count: int, names: dict[str, int], persistent: bool, routine: bool = False) -> None:
        failure = found.setdefault(text, Failure(text, routine=routine))
        failure.count += count
        failure.names.update(names)
        failure.persistent |= persistent

    for key, issue in issues.items():
        _, reason, template = key.split("|", 2)
        kind, names, count = find_kind(template, reason, issue["ex"]), issue["who"], issue["n"]
        if not kind.text:
            continue
        if kind.routine:  # a mesma fonte recusada em metade do dia já não é rotina: está parada
            stuck = {name: n for name, n in names.items() if n >= max(PERSISTENT_RUNS, runs / 2)}
            if stuck:
                add(SOURCES_DOWN, sum(stuck.values()), stuck, persistent=True)
            if count > sum(stuck.values()):
                add(kind.text, count - sum(stuck.values()), {}, persistent=False, routine=True)
            continue
        affected_runs = max(names.values(), default=issue["runs"]) if kind.per_source else issue["runs"]
        again = kind.rare and key in before and (not names or bool(names.keys() & before[key]["who"].keys()))
        add(kind.text, count, names if kind.show_names else {}, again or affected_runs >= kind.alert_runs)
    return sorted(found.values(), key=lambda f: (not f.persistent, -f.count))


def missing_topics(health: HealthLog, day: date) -> list[str]:
    """Assuntos sem nenhuma história no dia e com histórias em todos os 7 dias anteriores."""
    before = [health.day(day - timedelta(days=n)).get("sent", {}) for n in range(1, HISTORY_DAYS)]
    sent = health.day(day).get("sent", {})
    return [name for topic, name in TOPIC_NAMES.items() if not sent.get(topic) and all(d.get(topic) for d in before)]


def build_report(health: HealthLog, day: date, expected_runs: int) -> str:
    """Texto do resumo de um dia.

    Args:
        health: Totais guardados.
        day: Dia a resumir.
        expected_runs: Execuções esperadas num dia completo (0 para não verificar).
    """
    totals = health.day(day)
    runs, sent = totals.get("runs", 0), totals.get("sent", {})
    partial = health.started_on() == day  # o dia da instalação: menos execuções não querem dizer nada
    failures = read_failures(totals.get("issues", {}), runs, health.day(day - timedelta(days=1)).get("issues", {}))
    alerts = []
    if not partial and runs < expected_runs * FEW_RUNS:
        alerts.append(f"⚠️ O bot só correu {plural(runs, 'vez', 'vezes')} (o normal são cerca de {expected_runs})"
                      if runs else "⚠️ O bot não correu")
    elif not partial:
        alerts += [f"⚠️ Não saiu nada em {name}, que nos 7 dias anteriores teve sempre histórias"
                   for name in missing_topics(health, day)]
    shown = [f for f in failures if not f.routine]
    attention = bool(alerts) or any(f.persistent for f in shown)

    lines = [f"{'⚠️ Há algo para ver' if attention else '✅ Tudo normal'} · {WEEKDAYS[day.weekday()]}, {day:%d/%m}", ""]
    if alerts or shown:
        lines.append("O que falhou:" if attention else "Falhas passageiras, nada a fazer:")
        lines += alerts + [f.line() for f in shown[:MAX_LINES]]
        if len(shown) > MAX_LINES:
            lines.append(f"• e mais {plural(len(shown) - MAX_LINES, 'tipo', 'tipos')} de falha")
    else:
        lines.append("O que falhou: sem problemas")
    lines += ["", f"Histórias enviadas: {sum(sent.values())}"]
    lines += [f"{name}: {sent.get(topic, 0)}" for topic, name in TOPIC_NAMES.items()]
    calls = plural(totals.get("llm", 0), "pedido", "pedidos")
    lines += ["", f"O bot correu {plural(runs, 'vez', 'vezes')} e fez {calls} à IA."]
    routine = "; ".join(f"{f.text} ({f.count})" for f in failures if f.routine)
    if routine:
        lines.append(f"De rotina, sem importância: {routine}.")
    if partial:
        lines.append(f"Primeiro resumo: só conta a partir das {health.state['since'][11:16]} (UTC).")
    return "\n".join(lines)


class HealthMonitor:
    """Acompanha uma execução (`with HealthMonitor(...)`): conta o que falha e, no fim, soma-a ao dia.

    A contagem é feita mesmo que a execução rebente, e o erro segue o seu caminho. A primeira execução a partir da
    hora marcada envia também o resumo da véspera; se o Telegram não o aceitar, a seguinte volta a tentar.
    """

    def __init__(self, store: SeenStore, notifier: Notifier, config: HealthReportConfig,
                 secrets: Iterable[str] = (), now: datetime | None = None) -> None:
        """Cria o monitor.

        Args:
            store: Estado onde ficam os totais (gravado no fim).
            notifier: Canal do resumo.
            config: Secção health_report do config.yaml; desligado, continua a contar e só não envia.
            secrets: Valores que nunca podem ser guardados nem enviados.
            now: Início da execução (útil nos testes).
        """
        self.store = store
        self.notifier = notifier
        self.config = config
        self.handler = HealthHandler(secrets)
        self.now = now or datetime.now(UTC)
        self.health = HealthLog(store.meta.setdefault("health", {}))

    def __enter__(self) -> HealthMonitor:
        """Começa a contar."""
        COUNTERS.clear()
        logging.getLogger("u23scout").addHandler(self.handler)
        return self

    def __exit__(self, exc_type, exc: BaseException | None, traceback) -> None:
        """Soma a execução, envia o resumo se for a hora e grava o estado; nunca esconde o erro da execução."""
        logging.getLogger("u23scout").removeHandler(self.handler)
        try:
            if exc is not None:
                self.handler.add_crash(exc)
            self.health.add_run(self.now, COUNTERS, self.handler.issues)
            if exc is None or isinstance(exc, Exception):  # cancelada pelo GitHub: só há tempo para gravar
                self._send_report()
        except Exception:
            log.exception("O resumo diário falhou")  # nunca pode parar o bot
        self.store.save(self.now)

    def _send_report(self) -> None:
        """Envia o resumo da véspera, uma vez por dia."""
        yesterday = self.now.date() - timedelta(days=1)
        if not self.config.enabled or self.now.hour < self.config.hour or not self.health.is_pending(yesterday):
            return
        if self.notifier.send_text(build_report(self.health, yesterday, self.config.expected_runs_per_day)):
            self.health.mark_reported(yesterday)
