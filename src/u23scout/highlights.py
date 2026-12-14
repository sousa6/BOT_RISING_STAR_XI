"""Escolha das estatísticas que entram num post de exibição.

Um jogo tem 40+ indicadores por jogador; a conta publica 6-9 linhas: as conquistas do jogo em maiúsculas (MOTM,
golos, assistências, baliza a zero, "MOST CHANCES CREATED (6)") e os números que mais impressionam para a posição
do jogador ("17 Clearances" num central, "7 Touches In Opposition Box" num avançado).

Cada indicador é comparado com o valor de uma boa exibição de um jogador do mesmo grupo de posição (GK, DEF, MID,
FWD), à escala dos minutos jogados: 1.0 = ao nível de um bom jogo; acima disso, a linha entra. As frações pesam
também a taxa de sucesso ("7/9 Aerial Duels Won" vale mais do que "7/15"). Não há regras por jogador, clube ou
jogo: só referências por posição.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .fotmob import DEFENDER, FORWARD, GOALKEEPER, MIDFIELDER, Lead, MatchData, PlayerPerformance

COUNT, FRACTION, ACCURACY, DECIMAL, SPEED = "count", "fraction", "accuracy", "decimal", "speed"
ATTACK, POSSESSION, DUELS, DEFENCE, KEEPING = "attack", "possession", "duels", "defence", "keeping"

#: Ordem das categorias no post, por grupo de posição (o que define a função do jogador vem primeiro).
CATEGORY_ORDER = {
    GOALKEEPER: (KEEPING, POSSESSION, DEFENCE, DUELS, ATTACK),
    DEFENDER: (DEFENCE, DUELS, POSSESSION, ATTACK, KEEPING),
    MIDFIELDER: (ATTACK, POSSESSION, DUELS, DEFENCE, KEEPING),
    FORWARD: (ATTACK, POSSESSION, DUELS, DEFENCE, KEEPING),
}
#: Categorias que não são o forte da posição pesam menos (um avançado com 5 alívios impressiona, mas os seus
#: números ofensivos contam mais).
SECONDARY_WEIGHT = 0.7
SECONDARY = {GOALKEEPER: {ATTACK, DUELS}, DEFENDER: {ATTACK}, MIDFIELDER: set(), FORWARD: {DEFENCE}}


@dataclass(frozen=True)
class Metric:
    """Um indicador do FotMob e como o mostrar.

    Attributes:
        key: Chave do FotMob.
        label: Rótulo no post (Title Case, como a conta escreve).
        kind: count (número), fraction (feitos/tentados), accuracy (percentagem de passes), decimal, speed.
        category: Categoria (ataque, posse, duelos, defesa, baliza).
        norms: Valor de uma boa exibição em 90 minutos, por grupo de posição (sem entrada = não se mostra).
        typical_rate: Taxa de sucesso habitual (frações e passes).
        min_rate: Taxa mínima para a fração entrar no post.
        lead: Rótulo em maiúsculas quando é o melhor do jogo ("CHANCES CREATED" → "MOST CHANCES CREATED (6)").
        lead_min: Valor mínimo para contar como "o melhor do jogo".
        exclusive: Indicadores que dizem o mesmo; só entra um deles.
        min_value: Valor mínimo para a linha entrar (1 só nos acontecimentos raros, como um corte em cima da
            linha; "1 Tackle" não impressiona).
        one: Rótulo no singular, para o valor 1.
    """

    key: str
    label: str
    kind: str
    category: str
    norms: dict[str, float]
    typical_rate: float = 0.5
    min_rate: float = 0.0
    lead: str | None = None
    lead_min: float = 0
    exclusive: tuple[str, ...] = ()
    min_value: float = 2
    one: str = ""

    @property
    def ident(self) -> str:
        """Identificador único (a mesma chave do FotMob pode dar duas linhas: "93% Pass Accuracy" e
        "65 Passes Completed")."""
        return f"{self.key}:{self.kind}"


def _norms(gk: float | None, df: float | None, mf: float | None, fw: float | None) -> dict[str, float]:
    """Referências por grupo de posição (None = não se mostra para esse grupo)."""
    values = {GOALKEEPER: gk, DEFENDER: df, MIDFIELDER: mf, FORWARD: fw}
    return {group: value for group, value in values.items() if value}


METRICS: tuple[Metric, ...] = (
    # Ataque
    Metric("chances_created", "Chances Created", COUNT, ATTACK, _norms(None, 1.5, 2.5, 2.5),
           lead="CHANCES CREATED", lead_min=3),
    Metric("big_chance_created_team_title", "Big Chances Created", COUNT, ATTACK, _norms(None, 0.5, 0.8, 0.8),
           min_value=1, one="Big Chance Created"),
    Metric("touches_opp_box", "Touches In Opposition Box", COUNT, ATTACK, _norms(None, 1.5, 3, 6),
           lead="TOUCHES OPP. BOX", lead_min=5),
    Metric("total_shots", "Shots", COUNT, ATTACK, _norms(None, 1.5, 2.5, 4), lead="SHOTS", lead_min=4,
           exclusive=("shot_accuracy",)),
    Metric("shot_accuracy", "Shots On Target", FRACTION, ATTACK, _norms(None, 1, 1.5, 2), typical_rate=0.4,
           min_rate=0.6, exclusive=("total_shots",)),
    Metric("dribbles_succeeded", "Successful Dribbles", FRACTION, ATTACK, _norms(None, 1, 2, 3), min_rate=0.5,
           lead="DRIBBLES", lead_min=3),
    Metric("accurate_crosses", "Successful Crosses", FRACTION, ATTACK, _norms(None, 1.5, 1.5, 1.5),
           typical_rate=0.3, min_rate=0.4),
    # Posse e passe
    Metric("touches", "Touches", COUNT, POSSESSION, _norms(45, 75, 75, 50)),
    Metric("accurate_passes", "Pass Accuracy", ACCURACY, POSSESSION, _norms(25, 55, 55, 25), typical_rate=0.85),
    Metric("accurate_passes", "Passes Completed", COUNT, POSSESSION, _norms(30, 65, 65, 30)),
    Metric("passes_into_final_third", "Passes Into Final Third", COUNT, POSSESSION, _norms(3, 6, 7, 4),
           lead="PASSES INTO FINAL THIRD", lead_min=8),
    Metric("line_breaking_passes", "Line-Breaking Passes", COUNT, POSSESSION, _norms(2, 8, 8, 4),
           lead="LINE-BREAKING PASSES", lead_min=8),
    Metric("long_balls_accurate", "Successful Long Balls", FRACTION, POSSESSION, _norms(6, 5, 4, 2),
           min_rate=0.6),
    # Duelos
    Metric("ground_duels_won", "Ground Duels Won", FRACTION, DUELS, _norms(None, 4, 5, 5), min_rate=0.55,
           exclusive=("duel_won",)),
    Metric("aerials_won", "Aerial Duels Won", FRACTION, DUELS, _norms(1, 4, 2.5, 3), min_rate=0.55,
           lead="AERIAL DUELS WON", lead_min=5, exclusive=("duel_won",)),
    Metric("duel_won", "Duels Won", COUNT, DUELS, _norms(None, 7, 8, 8), lead="DUELS WON", lead_min=9,
           exclusive=("ground_duels_won", "aerials_won")),
    Metric("was_fouled", "Fouls Won", COUNT, DUELS, _norms(None, 1.5, 2, 2.5)),
    # Defesa
    Metric("defensive_actions", "Defensive Contributions", COUNT, DEFENCE, _norms(None, 10, 7, 4),
           lead="DEF. CONTRIBUTIONS", lead_min=8),
    Metric("recoveries", "Ball Recoveries", COUNT, DEFENCE, _norms(6, 7, 7, 4), lead="BALL RECOVERIES", lead_min=9),
    Metric("matchstats.headers.tackles", "Tackles", COUNT, DEFENCE, _norms(None, 2.5, 2.5, 1.5), lead="TACKLES",
           lead_min=4),
    Metric("interceptions", "Interceptions", COUNT, DEFENCE, _norms(None, 2, 1.5, 0.8), lead="INTERCEPTIONS",
           lead_min=3),
    Metric("clearances", "Clearances", COUNT, DEFENCE, _norms(1.5, 6, 2, 1), lead="CLEARANCES", lead_min=7),
    Metric("shot_blocks", "Blocks", COUNT, DEFENCE, _norms(None, 1, 0.8, 0.5)),
    Metric("clearance_off_the_line", "Clearances Off The Line", COUNT, DEFENCE, _norms(0.2, 0.2, 0.2, 0.2),
           min_value=1, one="Clearance Off The Line"),
    Metric("last_man_tackle", "Last-Man Tackles", COUNT, DEFENCE, _norms(None, 0.3, 0.3, 0.3), min_value=1,
           one="Last-Man Tackle"),
    # Baliza
    Metric("saves", "Saves", COUNT, KEEPING, _norms(3.5, None, None, None), lead="SAVES", lead_min=4),
    Metric("saves_inside_box", "Saves Inside The Box", COUNT, KEEPING, _norms(2.5, None, None, None)),
    Metric("keeper_diving_save", "Diving Saves", COUNT, KEEPING, _norms(1.5, None, None, None)),
    Metric("goals_prevented", "Goals Prevented", DECIMAL, KEEPING, _norms(0.5, None, None, None)),
    Metric("keeper_high_claim", "High Claims", COUNT, KEEPING, _norms(1.5, None, None, None)),
    Metric("punches", "Punches", COUNT, KEEPING, _norms(1.5, None, None, None)),
    Metric("keeper_sweeper", "Sweeper Actions", COUNT, KEEPING, _norms(1.5, None, None, None)),
    # Físico
    Metric("physical_metrics_topspeed", "KM/H Top Speed", SPEED, ATTACK, _norms(None, 33, 33, 33)),
)
METRIC_BY_ID = {m.ident: m for m in METRICS}
LEAD_METRIC = {m.key: m for m in METRICS if m.lead}  # cada chave com liderança tem uma só métrica

MIN_SCORE = 1.0          # ao nível de um bom jogo da posição
RELAXED_SCORE = 0.75     # usado só para chegar ao mínimo de linhas
MAX_LEADS = 2
MAX_PER_CATEGORY = 3


@dataclass(frozen=True)
class Bullet:
    """Uma linha do post.

    Attributes:
        text: Texto da linha ("MOTM", "2 ASSISTS", "7/9 Aerial Duels Won").
        achievement: Conquista do jogo (em maiúsculas, vai primeiro).
        key: Indicador do FotMob de onde vem (vazio nas conquistas sem indicador).
        score: Quanto impressiona (para ordenar).
    """

    text: str
    achievement: bool = False
    key: str = ""
    score: float = 0.0


def mark_leads(match: MatchData) -> None:
    """Marca, em cada jogador, os indicadores em que foi o melhor do jogo (sozinho, ou empatado com um só)."""
    played = [p for p in match.players if p.minutes > 0]
    for metric in METRICS:
        if not metric.lead:
            continue
        values = [(p.value(metric.key), p) for p in played]
        best = max((v for v, _ in values), default=0)
        if best < metric.lead_min:
            continue
        leaders = [p for v, p in values if v == best]
        if len(leaders) <= 2:
            for player in leaders:
                player.leads.append(Lead(metric.key, best, joint=len(leaders) == 2))


class StatSelector:
    """Escolhe e ordena as linhas de um post de exibição."""

    def __init__(self, max_bullets: int = 9, min_bullets: int = 6) -> None:
        """Cria o seletor.

        Args:
            max_bullets: Máximo de linhas (conquistas + estatísticas).
            min_bullets: Linhas desejadas; abaixo disto aceita números um pouco menos fortes.
        """
        self.max_bullets = max_bullets
        self.min_bullets = min_bullets

    def select(self, player: PlayerPerformance, conceded: int | None = None) -> list[Bullet]:
        """Linhas do post: conquistas primeiro, depois as estatísticas mais fortes, pela ordem da posição.

        Args:
            player: Exibição do jogador (com as lideranças já marcadas, ver mark_leads).
            conceded: Golos sofridos pela equipa do jogador (para a baliza a zero).
        """
        achievements = self.achievements(player, conceded)
        used = {b.key for b in achievements if b.key}
        room = self.max_bullets - len(achievements)
        stats = self._stats(player, used, room)
        return achievements + stats

    def achievements(self, player: PlayerPerformance, conceded: int | None) -> list[Bullet]:
        """Conquistas do jogo em maiúsculas: MOTM, golos, assistências, baliza a zero e até 2 lideranças."""
        lines = []
        if player.potm:
            lines.append(Bullet("MOTM", True, score=99))
        if player.goals:
            lines.append(Bullet(f"{player.goals} GOAL{'S' if player.goals > 1 else ''}", True, "goals", 98))
        if player.assists:
            lines.append(Bullet(f"{player.assists} ASSIST{'S' if player.assists > 1 else ''}", True, "assists", 97))
        if (conceded == 0 and player.group in (GOALKEEPER, DEFENDER) and player.minutes >= 60):
            lines.append(Bullet("CLEAN SHEET", True, score=96))
        leads = sorted(player.leads, key=lambda lead: lead.value / LEAD_METRIC[lead.key].lead_min, reverse=True)
        taken: set[str] = set()
        for lead in leads:
            metric = LEAD_METRIC[lead.key]
            if len(taken) >= MAX_LEADS or taken & set(metric.exclusive):
                continue
            prefix = "JOINT-MOST" if lead.joint else "MOST"
            lines.append(Bullet(f"{prefix} {metric.lead} ({_fmt(lead.value)})", True, metric.key, 90))
            taken.add(metric.key)
        return lines

    def candidates(self, player: PlayerPerformance) -> list[Bullet]:
        """Todas as estatísticas mostráveis do jogador, com a pontuação de cada uma (da mais forte à mais fraca)."""
        found = []
        for metric in METRICS:
            stat = player.stat(metric.key)
            norm = metric.norms.get(player.group)
            if stat is None or not norm or stat.value <= 0:
                continue
            scored = self._score(metric, stat.value, stat.total, norm, player.minutes)
            if scored is None:
                continue
            weight = SECONDARY_WEIGHT if metric.category in SECONDARY[player.group] else 1.0
            found.append(Bullet(scored[1], key=metric.ident, score=round(scored[0] * weight, 3)))
        return sorted(found, key=lambda b: b.score, reverse=True)

    def _stats(self, player: PlayerPerformance, used: set[str], room: int) -> list[Bullet]:
        """As estatísticas mais fortes que cabem, sem repetir o que as conquistas já dizem."""
        if room <= 0:
            return []
        blocked = set(used)  # chaves do FotMob já ditas (golos, lideranças) ou que dizem o mesmo
        for key in used:
            if key in LEAD_METRIC:
                blocked.update(LEAD_METRIC[key].exclusive)
        chosen: list[Bullet] = []
        per_category: dict[str, int] = {}
        wanted = max(0, self.min_bullets - (self.max_bullets - room))  # estatísticas para chegar ao mínimo de linhas
        for bullet in self.candidates(player):  # da mais forte para a mais fraca
            threshold = MIN_SCORE if len(chosen) >= wanted else RELAXED_SCORE
            if len(chosen) >= room or bullet.score < threshold:
                break
            metric = METRIC_BY_ID[bullet.key]
            full = per_category.get(metric.category, 0) >= MAX_PER_CATEGORY
            if metric.key in blocked or bullet.key in blocked or full:
                continue
            chosen.append(bullet)
            blocked.add(bullet.key)
            blocked.update(metric.exclusive)
            per_category[metric.category] = per_category.get(metric.category, 0) + 1
        order = CATEGORY_ORDER[player.group]
        return sorted(chosen, key=lambda b: (order.index(METRIC_BY_ID[b.key].category), -b.score))

    @staticmethod
    def _score(metric: Metric, value: float, total: float | None, norm: float,
               minutes: int) -> tuple[float, str] | None:
        """Pontuação (1.0 = bom jogo da posição) e texto da linha; None se o número não deve entrar."""
        scale = max(minutes, 45) / 90
        if metric.kind == COUNT:
            if value < metric.min_value:
                return None
            label = metric.one if value == 1 and metric.one else metric.label
            return value / (norm * scale), f"{_fmt(value)} {label}"
        if metric.kind == DECIMAL:
            return value / norm, f"{value:.1f} {metric.label}"
        if metric.kind == SPEED:
            return ((value - norm + 2) / 2, f"{value:.1f} {metric.label}") if value >= norm else None
        rate = value / total if total else None
        if rate is None:
            return None
        if metric.kind == ACCURACY:
            pct = round(100 * rate)
            if total < 15 or rate < metric.typical_rate - 0.05:
                return None
            return (value / (norm * scale)) * (rate / metric.typical_rate) ** 4, f"{pct}% {metric.label}"
        if value < 2 or rate < metric.min_rate:
            return None
        score = (value / (norm * scale)) * (rate / metric.typical_rate)
        if value == total:
            return score, f"100% {metric.label}, {_fmt(value)}/{_fmt(total)}"
        if rate >= 2 / 3:
            return score, f"{_fmt(value)}/{_fmt(total)} {metric.label}"
        return score, f"{_fmt(value)} {metric.label}"


def _fmt(value: float) -> str:
    """Número sem casas decimais inúteis (5.0 → "5", 1.25 → "1.25")."""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def stat_summary(player: PlayerPerformance, keys: Iterable[str] | None = None) -> list[tuple[str, str]]:
    """Todas as estatísticas mostráveis do jogador em pares (rótulo, valor), para os detalhes da notificação."""
    pairs = []
    for metric in METRICS:
        if (keys is not None and metric.key not in keys) or metric.label == "Passes Completed":
            continue
        stat = player.stat(metric.key)
        if stat is None or stat.value <= 0:
            continue
        if stat.total:
            pairs.append((metric.label, f"{_fmt(stat.value)}/{_fmt(stat.total)}"))
        elif metric.kind in (DECIMAL, SPEED):
            pairs.append((metric.label, f"{stat.value:.1f}"))
        else:
            pairs.append((metric.label, _fmt(stat.value)))
    return pairs
