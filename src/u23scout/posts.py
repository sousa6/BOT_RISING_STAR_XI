"""Tipos de tweet da conta e a sua montagem.

O LLM escolhe o tipo e preenche só os campos de texto desse tipo (estatísticas, citações, frase, remate);
este módulo valida os campos e monta o tweet no formato exato da conta. A bandeira, o nome, a idade, a posição,
o adversário e a numeração dos rankings são sempre postos pelo código, nunca escritos pelo LLM.

Padrão Strategy: cada tipo (PostFormat) sabe quando se aplica, que campos pede, como os valida e como monta o texto.
"""

from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from itertools import pairwise

from .graphics import CardStat

PLAYER = "{player}"
KEYCAPS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
_FLAG_CHARS = re.compile("[\U0001F1E6-\U0001F1FF\U000E0020-\U000E007F\U0001F3F4]")
_HAS_DIGIT = re.compile(r"\d")
_LEADING_NUMBER = re.compile(r"^\**\s*([€£$]?\d[\d.,/%]*\s*(?:[%KkMm]|KM/H|MPH)?)\**\s+(.+?)\.?$")
_TRAILING_COUNT = re.compile(r"^(.+?)\s*\((\d[\d.,/%]*)\)$")
_TOP_RANK = re.compile(r"^(?:1st|top\s+1%)$", re.I)  # 1.º lugar → ◉ (o resto → ◎)
_RANK = re.compile(r"^(?:top\s+)?\d+(?:st|nd|rd|th|%)(?:\s+percentile)?$", re.I)


class FormatError(ValueError):
    """Os campos devolvidos pelo LLM não servem para montar este tipo de tweet."""


@dataclass(frozen=True)
class RankEntry:
    """Uma linha de um ranking: nome do jogador, bandeira e o valor medido pela fonte (se houver)."""

    name: str
    flag: str = ""
    value: str | None = None


@dataclass(frozen=True)
class TalentRow:
    """Uma linha de uma lista de talentos: nome, idade, posição e bandeira."""

    name: str
    age: int
    position: str | None = None
    flag: str = ""

    def render(self) -> str:
        """Linha no formato da conta: "★ Rio Ngumoha (18, LW) 🏴"."""
        extra = f"{self.age}, {self.position}" if self.position else str(self.age)
        return f"★ {self.name} ({extra}) {self.flag}".rstrip()


@dataclass(frozen=True)
class PostContext:
    """Dados que o código põe no tweet (o LLM não os escreve).

    Attributes:
        name: Nome do jogador como aparece no tweet (fica em maiúsculas); numa lista de talentos, a equipa.
        age: Idade confirmada ou indicada no texto (None = sem parêntese).
        position: Posição curta (CB, ST…), usada nas comparações.
        flag: Bandeira da nacionalidade ("" se desconhecida).
        opponent: Adversário (exibições).
        quotes: Citações extraídas da notícia (as do tweet têm de ser estas).
        ranking: Linhas do ranking, pela ordem da fonte.
        bullets: Linhas de uma exibição já escolhidas pelo código (ver highlights.StatSelector).
        exceptional: Exibição excecional: aceita a frase de abertura e o verbo no lugar de "vs".
        talents: Linhas de uma lista de talentos, pela ordem do post.
        leads: Estatísticas que o jogador lidera (rótulo, valor), pela ordem do post.
        competition: Competição em que lidera essas estatísticas ou a que dizem respeito os totais da época.
        season_totals: Totais da época (rótulo, valor), pela ordem do post.
        past_season: Época dos totais quando já não é a atual ("2025/2026"); None = «this season».
        last_games: Últimos jogos na liga (símbolos, adversário), pela ordem do post.
        pronoun: Determinante da frase desses jogos ("his", "her" ou "the").
        club: Clube por que os jogou.
    """

    name: str
    age: int | None = None
    position: str | None = None
    flag: str = ""
    opponent: str | None = None
    quotes: tuple[str, ...] = ()
    ranking: tuple[RankEntry, ...] = ()
    bullets: tuple[str, ...] = ()
    exceptional: bool = False
    talents: tuple[TalentRow, ...] = ()
    leads: tuple[tuple[str, str], ...] = ()
    competition: str | None = None
    season_totals: tuple[tuple[str, str], ...] = ()
    past_season: str | None = None
    last_games: tuple[tuple[str, str], ...] = ()
    pronoun: str = "the"
    club: str | None = None

    def player(self, with_position: bool = False) -> str:
        """Nome a negrito com a idade (e a posição) dentro do negrito: **NAME (21, CB)**."""
        extra = [str(self.age)] if self.age is not None else []
        if with_position and extra and self.position:
            extra.append(self.position.upper())
        return f"**{self.name.upper()}" + (f" ({', '.join(extra)})" if extra else "") + "**"


@dataclass
class Post:
    """Tweet montado.

    Attributes:
        format: Tipo de tweet.
        text: Texto com marcadores ** (o negrito Unicode é aplicado depois).
        written: Só o texto escrito pelo LLM (é este que se confronta com os factos).
        card: Números para o cartão gráfico, tirados do próprio tweet (o último fica a dourado).
    """

    format: str
    text: str
    written: str
    card: list[CardStat] = field(default_factory=list)


# ---------------------------------------------------------------- validação dos campos

def clean(value: object, *, max_len: int = 280) -> str:
    """Texto de um campo: sem bandeiras (são do código), espaços normalizados e tamanho limitado."""
    text = _FLAG_CHARS.sub("", str(value or ""))
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) > max_len:
        raise FormatError(f"Field too long ({len(text)} > {max_len} chars): {text[:40]}…")
    return text


def text_list(data: dict, key: str, low: int, high: int, *, max_len: int = 120) -> list[str]:
    """Lista de textos com tamanho entre low e high."""
    raw = data.get(key) or []
    items = [clean(v, max_len=max_len) for v in raw if clean(v, max_len=max_len)] if isinstance(raw, list) else []
    if not low <= len(items) <= high:
        raise FormatError(f'"{key}" needs {low}-{high} items, got {len(items)}.')
    return items


def stat_list(data: dict, key: str, low: int, high: int) -> list[CardStat]:
    """Lista de {"value", "label"}: o valor tem de ter um número; o rótulo, no máximo 5 palavras."""
    raw = data.get(key) or []
    stats = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            raise FormatError(f'Each item of "{key}" must be {{"value", "label"}}.')
        value, label = clean(entry.get("value"), max_len=12), clean(entry.get("label"), max_len=40)
        if not _HAS_DIGIT.search(value):
            raise FormatError(f'"{key}" value "{value}" has no number: only numeric stats go here.')
        if not label or len(label.split()) > 5:
            raise FormatError(f'"{key}" label "{label}" must be a short stat name (1-5 words), not a sentence.')
        stats.append(CardStat(value=value, label=label))
    if not low <= len(stats) <= high:
        raise FormatError(f'"{key}" needs {low}-{high} items, got {len(stats)}.')
    return stats


def emoji(data: dict, key: str = "emoji", default: str = "") -> str:
    """Emoji de tema: sem letras nem números (bandeiras são retiradas)."""
    value = clean(data.get(key), max_len=12) or default
    if any(ch.isalnum() for ch in value):
        raise FormatError(f'"{key}" must contain only emoji, got "{value}".')
    return value


def closer(data: dict, required: bool = False, max_words: int = 6) -> str:
    """Remate final: 1-6 palavras em maiúsculas + emoji ("WHAT A PLAYER ⭐️", "THIS GUY IS NOT NORMAL 😱")."""
    words = clean(data.get("closer"), max_len=80)
    if not words:
        if required:
            raise FormatError('"closer" is required for this format.')
        return ""
    if len(words.replace("*", "").split()) > max_words:
        raise FormatError(f'"closer" must be 1-{max_words} words, got "{words}".')
    return f"{words.upper()} {emoji(data, 'closer_emoji')}".strip()


def with_player(sentence: str, ctx: PostContext, with_position: bool = False) -> str:
    """Põe o nome do jogador no lugar de {player} (tem de aparecer exatamente uma vez)."""
    if sentence.count(PLAYER) != 1:
        raise FormatError(f'"headline" must contain {PLAYER} exactly once (the code writes the name there).')
    return sentence.replace(PLAYER, ctx.player(with_position))


def card_from_lines(lines: list[str]) -> list[CardStat]:
    """Números de linhas como "238 MINUTES PLAYED." ou "MOST DEF. CONTRIBUTIONS (9)" para o cartão."""
    card = []
    for line in lines:
        plain = line.replace("**", "").strip()
        if lead := _LEADING_NUMBER.match(plain):
            card.append(CardStat(lead.group(1).strip(), lead.group(2).upper()))
        elif trail := _TRAILING_COUNT.match(plain):
            card.append(CardStat(trail.group(2), trail.group(1).upper()))
    return card


def _fold(text: str) -> str:
    """Minúsculas sem acentos, pontuação nem negrito Unicode (para comparar citações, nomes e copies)."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def stray_numbers(text: str, name: str, label: str) -> list[str]:
    """Palavras com algarismos que não pertencem a um nome próprio nem ao rótulo de uma estatística.

    O nome conta por inteiro ("Ligue 1", "2. Bundesliga"). O rótulo pode ser reescrito pelo LLM ("Successful dribbles
    per 90" → "MOST DRIBBLES per 90"), por isso cada número dele vale junto de uma das palavras que lá tem ao lado
    ("per 90", "final 3rd").

    Args:
        text: Texto escrito pelo LLM.
        name: Nome que o texto pode conter (ex.: a liga).
        label: Rótulo da estatística.
    """
    whole_name = rf"(?<![a-z0-9]){re.escape(_fold(name))}(?![a-z0-9])"
    words = re.sub(whole_name, " | ", _fold(text)).split()
    allowed = set(pairwise(_fold(label).split()))
    return [word for before, word, after in zip(["", *words], words, [*words[1:], ""], strict=False)
            if _HAS_DIGIT.search(word) and not {(before, word), (word, after)} & allowed]


# ---------------------------------------------------------------- tipos de tweet

class PostFormat(ABC):
    """Um tipo de tweet da conta."""

    key: str
    use_when: str
    fields: str
    example: str
    #: Se True, o tweet tem de usar todas as estatísticas dos factos (o código confirma e pede as que faltam).
    lists_all_stats = False
    #: Explicação dada ao LLM quando faltam estatísticas.
    completeness_hint = ""
    #: Se True, o texto do LLM não pode repetir o nome (é o código que o põe); False nas listas de uma equipa.
    names_player = True

    def fits(self, facts: dict) -> bool:
        """Indica se os factos têm o necessário para este tipo (por omissão, sempre)."""
        return True

    @abstractmethod
    def render(self, data: dict, ctx: PostContext) -> Post:
        """Valida os campos e monta o tweet.

        Raises:
            FormatError: se os campos não servirem (a mensagem é devolvida ao LLM para corrigir).
        """

    def describe(self) -> str:
        """Bloco de instruções deste tipo para o prompt."""
        return f'FORMAT "{self.key}" — use when: {self.use_when}\nfields: {self.fields}\nexample post:\n{self.example}'


def _numeric_stats(facts: dict) -> int:
    """Quantas estatísticas com números existem nos factos."""
    return sum(1 for _, value in facts.get("stats") or [] if _HAS_DIGIT.search(str(value)))


class MatchFormat(PostFormat):
    """Exibição num jogo concreto: cabeçalho "vs Adversário:", marcadores com números do jogo e remate."""

    key = "match"
    use_when = ("the story is ONE specific recent match and the facts have at least 3 numbers FROM THAT MATCH. "
                "List EVERY stat of that match from the facts (the account's match posts have 6-10 bullets). "
                "Never put season/career totals in this format.")
    fields = ('{"emoji": "💥", "achievements": [0-5 CAPS lines from this match, e.g. "MOTM", "CLEAN SHEET", '
              '"2 GOALS", "MOST DEF. CONTRIBUTIONS (9)"], "stats": [2-12 {"value": "93%", "label": "Pass Accuracy"}: '
              'every other stat of this match in the facts, label in Title Case], "closer": "WHAT A PLAYER", '
              '"closer_emoji": "⭐️"}')
    lists_all_stats = True
    completeness_hint = ("Put every stat of this match from the facts in the post, as an achievement or a stat "
                         "bullet; leave out only season/career totals.")
    example = ("🇪🇸💥 **JACOBO RAMÓN (21)** vs Real Betis:\n\n• CLEAN SHEET\n• MOST DEF. CONTRIBUTIONS (9)\n"
               "• 93% Pass Accuracy\n• 65 Passes Completed\n• 17 Line-Breaking Passes\n• 5 Clearances\n• 4 Tackles\n"
               "• 100% Aerial Duels Won, 3/3\n• 5/7 Ground Duels Won\n\nWHAT A PLAYER ⭐️")

    def fits(self, facts: dict) -> bool:
        """Precisa do adversário e de pelo menos 3 estatísticas com números."""
        return bool(facts.get("opponent")) and _numeric_stats(facts) >= 3

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de exibição."""
        if not ctx.opponent:
            raise FormatError("This format needs the opponent.")
        achievements = [a.upper() for a in text_list(data, "achievements", 0, 5, max_len=40)]
        if any(len(a.split()) > 6 for a in achievements):
            raise FormatError("Each achievement must be a short CAPS line (max 6 words), not a sentence.")
        stats = stat_list(data, "stats", 2, 12)
        if len(achievements) + len(stats) < 3:
            raise FormatError("A match post needs at least 3 bullets.")
        bullets = [f"• {a}" for a in achievements] + [f"• {s.value} {s.label}" for s in stats]
        end = closer(data)
        head = f"{ctx.flag}{emoji(data, default='💥')} {ctx.player()} vs {ctx.opponent}:"
        text = "\n\n".join(b for b in (head, "\n".join(bullets), end) if b)
        card = card_from_lines(achievements) + stats
        return Post(self.key, text, "\n".join(achievements + [f"{s.value} {s.label}" for s in stats] + [end]),
                    card=list(reversed(card[:4])))


class SeasonFormat(PostFormat):
    """Números de um período (época, últimos jogos, carreira) em linhas curtas, com o nome no fim."""

    key = "season"
    use_when = ("impressive totals over ONE period (season, last N games, career) with 2-6 numbers. Every line is a "
                "total for that same period: never mix in numbers from a single match.")
    fields = '{"lines": [2-6 {"value": "4", "label": "GOALS"}: every total of that period in the facts], "emoji": "🔥"}'
    lists_all_stats = True
    completeness_hint = ("Put every total of this period from the facts in the post; leave out only numbers from a "
                         "single match or another period.")
    example = "2 STARTS.\n4 GOALS.\n1 ASSIST.\n\n**RAYANE BOUNIDA (20)** 🇲🇦🔥"

    def fits(self, facts: dict) -> bool:
        """Precisa de pelo menos 2 estatísticas com números."""
        return _numeric_stats(facts) >= 2

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de números da época."""
        lines = stat_list(data, "lines", 2, 6)
        body = "\n".join(f"{s.value} {s.label.upper()}." for s in lines)
        text = f"{body}\n\n{ctx.player()} {ctx.flag}{emoji(data, default='🔥')}".rstrip()
        return Post(self.key, text, body, card=[CardStat(s.value, s.label.upper()) for s in lines])


class QuoteFormat(PostFormat):
    """Declarações do jogador: as citações, cada uma no seu parágrafo, e o nome no fim."""

    key = "quote"
    use_when = "the player's own words are the story. Quotes must be copied from the facts (CAPS on 1-3 key words)."
    fields = '{"quotes": [1-3 quotes copied from facts.quotes, without the quote marks]}'
    example = ('"You know which team I SUPPORT. Serie A has ALWAYS been a dream of mine."\n\n'
               '"We\'ll see what happens in JANUARY. I\'m happy here, though."\n\n🇩🇪🗣️ **NICOLÒ TRESOLDI (22)**')

    def fits(self, facts: dict) -> bool:
        """Precisa de citações."""
        return bool(facts.get("quotes"))

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de declarações, só com citações que estão na notícia."""
        quotes = [q.strip('"“”') for q in text_list(data, "quotes", 1, 3, max_len=280)]
        known = [_fold(q) for q in ctx.quotes]
        for quote in quotes:
            if not any(_fold(quote) and _fold(quote) in k for k in known):
                raise FormatError(f'Quote not found in facts.quotes: "{quote[:60]}". Copy the words exactly.')
        text = "\n\n".join(f'"{q}"' for q in quotes) + f"\n\n{ctx.flag}🗣️ {ctx.player()}"
        return Post(self.key, text, "\n".join(quotes))


class SentenceFormat(PostFormat):
    """Uma frase principal com o nome no lugar de {player}, linhas opcionais e remate opcional."""

    closer_required = False
    numeric_lines = False
    max_lines = 4

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de frase."""
        headline = clean(data.get("headline"), max_len=220)
        lines = text_list(data, "lines", 0, self.max_lines, max_len=100)
        if self.numeric_lines:
            for line in lines:
                if not _LEADING_NUMBER.match(line.replace("**", "").strip()):
                    raise FormatError(f'Each line must START with a number, like "238 MINUTES PLAYED." or '
                                      f'"**35.8 KM/H** of Maximum Speed Reach.": got "{line}".')
        end = closer(data, self.closer_required)
        head = f"{ctx.flag}{emoji(data, default=self.default_emoji)} {with_player(headline, ctx)}"
        text = "\n\n".join(b for b in (head, "\n".join(lines), end) if b)
        card = card_from_lines(lines)
        return Post(self.key, text, "\n".join([headline.replace(PLAYER, ""), *lines, end]),
                    card=card if len(card) >= 2 else [])

    default_emoji = "📊"


class HighlightFormat(SentenceFormat):
    """Um número ou um recorde que impressiona (dados da CIES, rácios, recordes)."""

    key = "highlight"
    numeric_lines = True
    max_lines = 6
    use_when = ("one impressive stat, ratio or record (e.g. CIES data, 'a goal every 60 minutes', fastest, "
                "youngest). Headline with the key figure in **bold**, then one line for EACH other figure of the "
                "same data set in the facts (the peer group and period go in the headline).")
    fields = ('{"emoji": "😳", "headline": "{player} scores a Premier League Goal **EVERY 60 MINUTES** on the pitch.", '
              '"lines": [0-6 lines that START with a number, e.g. "238 MINUTES PLAYED.", "4 GOALS."], '
              '"closer": "**PHENOMENAL**" or null, "closer_emoji": "👏"}')
    example = ("🇳🇱😳 **EMANUEL EMEGHA (23)** scores a Premier League Goal **EVERY 60 MINUTES** on the pitch.\n\n"
               "238 MINUTES PLAYED.\n4 GOALS.\n\n**PHENOMENAL** 👏\n\n—— another one ——\n\n"
               "🇫🇷🏎️ **JOANE GADOU (19)** is the **FASTEST U22 CENTER-BACK** in the WORLD.\n\n"
               "**35.8 KM/H** of Maximum Speed Reach.\n\n[CIES]")
    lists_all_stats = True
    completeness_hint = ("Give every figure of this data set from the facts, in the headline or as a line; leave "
                         "out only numbers from another period or competition.")

    def fits(self, facts: dict) -> bool:
        """Precisa de pelo menos um número nos factos."""
        return _numeric_stats(facts) >= 1 or any(_HAS_DIGIT.search(f) for f in facts.get("facts") or [])


class TransferFormat(SentenceFormat):
    """Interesse, transferência ou contrato: uma frase factual; sem remate na maioria dos casos."""

    key = "transfer"
    use_when = "transfer interest, a bid, a signing or a contract. State who, what and the fee if known."
    fields = ('{"emoji": "🚨", "headline": "Inter Milan are prepared to offer **€25M** to AC Monza for {player}.", '
              '"lines": [0-2 short extra facts], "closer": null}')
    example = "🇵🇹🚨 Inter Milan are prepared to offer **€25M** to AC Monza for **GUSTAVO VARELA (21)**."
    default_emoji = "🚨"

    def fits(self, facts: dict) -> bool:
        """Só para histórias de transferência."""
        return facts.get("category") == "transfer"


class NewsFormat(SentenceFormat):
    """Outras notícias (estreia, convocatória, prémio, lesão, minutos): uma frase curta."""

    key = "news"
    use_when = "any other news (debut, call-up, award, injury, minutes played). One punchy factual sentence."
    fields = ('{"emoji": "📸", "headline": "{player} got another 60 minutes under his belt ...", "lines": [], '
              '"closer": null}')
    example = ("🇮🇹📸 **GIOVANNI LEONI (19)** got another 60 minutes under his belt in a Liverpool U21s friendly "
               "against Cardiff City on Tuesday.")
    default_emoji = "📸"


def _rank_stats(facts: dict) -> int:
    """Quantas estatísticas dos factos são uma posição entre pares ("1st", "top 5%", "95th percentile")."""
    return sum(1 for _, value in facts.get("stats") or [] if _RANK.match(str(value).strip()))


class ComparisonFormat(PostFormat):
    """Posição do jogador entre os seus pares em vários indicadores (dados da CIES, Opta…), uma linha por indicador.

    O 1.º lugar leva ◉ e os restantes ◎, como nos posts da conta.
    """

    key = "comparison"
    use_when = ("the player's RANK among a peer group in several metrics (e.g. 1st among Premier League midfielders "
                "in forward passes per 90). One line for EVERY ranked metric in the facts, best first.")
    fields = ('{"emoji": "📊", "group": "Premier League Midfielders, per 90", "lines": [3-12 {"label": "Forward '
              'passes", "rank": "1st"}], "closer": "STARBOY", "closer_emoji": "⭐"}')
    example = ("🏴󠁧󠁢󠁥󠁮󠁧󠁿📊 **TREY NYONI (19, CM)** vs Premier League Midfielders, per 90\n\n◉ Forward passes – 1st\n"
               "◉ Short pass completion % – 1st\n◎ Passes to final third – 2nd\n◎ Progressive passes completed – 3rd"
               "\n\n**STARBOY** ⭐")
    lists_all_stats = True
    completeness_hint = "Give a line for every ranked metric in the facts."

    def fits(self, facts: dict) -> bool:
        """Precisa de pelo menos 3 posições entre pares nos factos."""
        return _rank_stats(facts) >= 3

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de comparação com os pares."""
        group = clean(data.get("group"), max_len=60)
        if not group:
            raise FormatError('"group" is required: the peer group the player is compared with.')
        raw = data.get("lines") or []
        lines = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                raise FormatError('Each item of "lines" must be {"label", "rank"}.')
            label, rank = clean(entry.get("label"), max_len=50), clean(entry.get("rank"), max_len=20)
            if not label or not _RANK.match(rank):
                raise FormatError(f'Line "{label}" needs a rank like "1st", "top 5%" or "95th percentile", '
                                  f'got "{rank}".')
            lines.append((label, rank))
        if not 3 <= len(lines) <= 12:
            raise FormatError(f'"lines" needs 3-12 items, got {len(lines)}.')
        rows = [f"{'◉' if _TOP_RANK.match(r) else '◎'} {label} – {r}" for label, r in lines]
        end = closer(data)
        head = f"{ctx.flag}{emoji(data, default='📊')} {ctx.player(with_position=True)} vs {group}"
        text = "\n\n".join(b for b in (head, "\n".join(rows), end) if b)
        return Post(self.key, text, "\n".join([group, *(f"{lb} {r}" for lb, r in lines), end]))


class RankingFormat(PostFormat):
    """Ranking de jogadores jovens de uma fonte de dados: frase de abertura e a lista numerada (montada pelo código)."""

    key = "ranking"
    use_when = ("the story is a ranked list of young players from a data source (CIES, Opta, Transfermarkt…). The "
                "headline says what is ranked, the peer group and the period, as the source does.")
    fields = ('{"emoji": "🌍🔝", "headline": "The **10 U23s** most likely to join one of the **10 richest clubs in the '
              'world** in the near future according to CIES:"}  (the numbered list, with each player\'s value when '
              'the source gives one, is added by the code)')
    example = ("🌍🔝 The **10 U23s** most likely to join one of the **10 richest clubs in the world** in the near "
               "future according to CIES:\n\n1️⃣ Luka Vuskovic 🇭🇷\n2️⃣ Lewis Hall 🏴󠁧󠁢󠁥󠁮󠁧󠁿\n3️⃣ Antonio Nusa 🇳🇴")

    def fits(self, facts: dict) -> bool:
        """Só quando a notícia traz um ranking."""
        return len(facts.get("ranking") or []) >= 3

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o ranking: as linhas vêm da notícia, pela ordem da fonte, até 10."""
        if len(ctx.ranking) < 3:
            raise FormatError("A ranking needs at least 3 players.")
        headline = clean(data.get("headline"), max_len=220)
        if not headline:
            raise FormatError('"headline" is required.')
        rows = [f"{KEYCAPS[i]} {entry.name} {entry.flag}".rstrip() + (f" – {entry.value}" if entry.value else "")
                for i, entry in enumerate(ctx.ranking[:10])]
        text = f"{emoji(data, default='📊')} {headline}\n\n" + "\n".join(rows)
        return Post(self.key, text, headline)


_WORD_CAP_INTRO, _WORD_CAP_VERB = 12, 4


class PresetMatchFormat(PostFormat):
    """Exibição com as linhas já escolhidas pelo código (dados do FotMob): o LLM escreve só o tom.

    O código põe a bandeira, o nome com a idade, o adversário e as linhas (conquistas em maiúsculas e as
    estatísticas mais fortes para a posição). O LLM escolhe o emoji e o remate e, só nas exibições excecionais,
    uma frase de abertura e um verbo no lugar de "vs" ("completely DESTROYED AS Monaco...").
    """

    key = "match"
    use_when = "a match performance whose stat lines were already chosen by the code (facts.bullets)."
    fields = ('{"emoji": "💥", "intro": null, "verb": null, "closer": "STARBOY", "closer_emoji": "⭐"}  '
              '(the code adds the name, the opponent and the facts.bullets lines. "intro" (max 12 words, e.g. '
              '"Probably the MASTERCLASS of the week...") and "verb" (1-4 words replacing "vs", e.g. "completely '
              'DESTROYED") ONLY when facts.exceptional is true, otherwise null. The closer is 1-6 words in CAPS that '
              'fit the bullets and the position, e.g. "WORLD CLASS MIDFIELDER.", "THIS GUY IS NOT NORMAL")')
    example = ("🇺🇸💥 **JULIAN HALL (18)** vs Jamaica:\n\n• 1 GOAL\n• 1 ASSIST\n• 100% Shots On Target\n"
               "• 100% Successful Dribbles\n• 80% Pass Accuracy\n• 6 Touches In Opposition Box\n\nSTARBOY ⭐"
               "\n\n—— an exceptional one ——\n\n🇨🇲💥 Probably the MASTERCLASS of the week...\n\n"
               "**MAHAMADOU NAGIDA (21)** completely DESTROYED AS Monaco...\n\n• MOTM\n• 3 ASSISTS\n"
               "• MOST CHANCES CREATED (6)\n• 93% Pass Accuracy\n• 10 Ball Recoveries\n\nTOP TOP TOP. 🔥")

    def fits(self, facts: dict) -> bool:
        """Precisa das linhas escolhidas e do adversário."""
        return bool(facts.get("bullets")) and bool(facts.get("opponent"))

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet com as linhas do código e o tom escrito pelo LLM."""
        if not ctx.opponent or not ctx.bullets:
            raise FormatError("This format needs the opponent and the bullets chosen by the code.")
        intro, verb = clean(data.get("intro"), max_len=100), clean(data.get("verb"), max_len=40)
        if (intro or verb) and not ctx.exceptional:
            raise FormatError('"intro" and "verb" are only for exceptional performances: set both to null.')
        if len(intro.split()) > _WORD_CAP_INTRO:
            raise FormatError(f'"intro" must be at most {_WORD_CAP_INTRO} words.')
        if verb and (len(verb.split()) > _WORD_CAP_VERB or _HAS_DIGIT.search(verb)):
            raise FormatError(f'"verb" must be 1-{_WORD_CAP_VERB} words without numbers, like "completely DESTROYED".')
        mark = emoji(data, default="💥")
        line = f"{ctx.player()} {verb} {ctx.opponent}..." if verb else f"{ctx.player()} vs {ctx.opponent}:"
        head = f"{ctx.flag}{mark} {intro}\n\n{line}" if intro else f"{ctx.flag}{mark} {line}"
        end = closer(data)
        text = "\n\n".join(b for b in (head, "\n".join(f"• {b}" for b in ctx.bullets), end) if b)
        card = card_from_lines([b.split(",")[0] for b in ctx.bullets])
        return Post(self.key, text, "\n".join(p for p in (intro, verb, end) if p), card=list(reversed(card[:4])))


class TalentListFormat(PostFormat):
    """Lista de talentos sub-23 de uma equipa ou seleção: frase opcional, a lista (do código) e o remate."""

    key = "talents"
    names_player = False
    use_when = "a list of the U23 talents of one club or national team (facts.talent_count)."
    fields = ('{"headline": null, "headline_emoji": "🍿", "closer": "LIVERPOOL\'S FUTURE LOOKS SCARY. FOR EVERYONE '
              'ELSE.", "closer_emoji": "🔴🥶"}  (the code adds the list, one line per player with age, position and '
              'flag. "headline" is optional: one short CAPS line above the list. The closer, in CAPS (max 10 words), '
              'says what this generation means for the club or country; wrap it in ** for bold if it is the punchline)')
    example = ("I'M READY FOR THE POST MESSI ERA. 🍿\n\n★ Franco Mastantuono (19, RW) 🇦🇷\n★ Tomás Aranda (19, AM) 🇦🇷"
               "\n★ Nico Paz (22, AM) 🇦🇷\n\nA GENERATION FULL OF TALENT 🌟\n\n—— another one ——\n\n"
               "★ Rio Ngumoha (18, LW) 🏴󠁧󠁢󠁥󠁮󠁧󠁿\n★ Trey Nyoni (19, CM) 🏴󠁧󠁢󠁥󠁮󠁧󠁿\n★ Giovanni Leoni (19, CB) 🇮🇹\n"
               "★ Jérémy Jacquet (21, CB) 🇫🇷\n\n**LIVERPOOL'S FUTURE LOOKS SCARY. FOR EVERYONE ELSE.** 🔴🥶")

    def fits(self, facts: dict) -> bool:
        """Só para listas de talentos (o número de jogadores segue mesmo quando os nomes não seguem para o LLM)."""
        return max(len(facts.get("talents") or []), facts.get("talent_count") or 0) >= 3

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta a lista: as linhas vêm da fonte, pela ordem dada pelo código."""
        if len(ctx.talents) < 3:
            raise FormatError("A talent list needs at least 3 players.")
        headline = clean(data.get("headline"), max_len=100)
        if len(headline.replace("*", "").split()) > _WORD_CAP_INTRO:
            raise FormatError(f'"headline" must be at most {_WORD_CAP_INTRO} words.')
        head = f"{headline.upper()} {emoji(data, 'headline_emoji')}".strip() if headline else ""
        end = closer(data, required=True, max_words=10)
        rows = "\n".join(row.render() for row in ctx.talents)
        text = "\n\n".join(b for b in (head, rows, end) if b)
        return Post(self.key, text, "\n".join(p for p in (headline, end) if p))


class StatLeaderFormat(PostFormat):
    """Líder de uma ou mais estatísticas de uma liga (FotMob), com as linhas escolhidas pelo código.

    Uma só estatística: frase de superlativo escrita pelo LLM ("is the player with the MOST SUCCESSFUL DRIBBLES per
    90 in the Premier League.") e o valor numa linha do código ("**4.6** Successful Dribbles per 90."), como nos
    posts de uma liderança da conta. Duas ou mais: uma linha por estatística ("◉ Successful Dribbles per 90 – 1st
    (4.6)"), como nos posts de comparação. Em ambos o código põe a bandeira e o nome; o LLM, o emoji e o remate.

    A frase tem de começar por "is the", nomear a liga e a estatística e não ter outros números além dos que fazem
    parte desses nomes ("Ligue 1", "per 90"): os valores são do código, e o âmbito é o da fonte (todos os jogadores da
    liga), por isso não cabem "U22" nem "in the world".
    """

    key = "leader"
    use_when = ("the player LEADS (ranks 1st in) one or more statistics of a league; lines chosen by the code "
                "(facts.leads).")
    fields = ('{"emoji": "📊", "claim": "is the player with the **MOST SUCCESSFUL DRIBBLES** per 90 in **the** '
              'Premier League.", "closer": null, "closer_emoji": null}  ("claim" ONLY when facts.leads has exactly '
              'ONE statistic, otherwise null: it follows the name, starts with "is the", names the statistic and the '
              'league exactly as in facts.competition, has NO numbers except those inside these two names and no other '
              'scope (no age group, no "world"); CAPS and ** on the key words. The code adds the name, then the value '
              'line, or one line per statistic when there are several. Optional closer: 1-6 words in CAPS, e.g. '
              '"BRILLIANT", "NOBODY CAN STOP HIM.")')
    example = ("🇧🇪⚡ **JÉRÉMY DOKU (24)** is the player with the **MOST SUCCESSFUL DRIBBLES** per 90 in **the** "
               "Premier League.\n\n**4.6** Successful Dribbles per 90.\n\nBRILLIANT 👏\n\n—— several "
               "statistics ——\n\n🇪🇸📊 **LAMINE YAMAL (19, RW)** vs LaLiga:\n\n◉ Assists – 1st (11)\n"
               "◉ FotMob Rating – 1st (8.62)\n\nNOT NORMAL. 👽")

    def fits(self, facts: dict) -> bool:
        """Só para lideranças escolhidas pelo código."""
        return bool(facts.get("leads"))

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet com as estatísticas lideradas e o remate do LLM."""
        if not ctx.leads or not ctx.competition:
            raise FormatError("This format needs the statistics the player leads and the league.")
        end = closer(data)
        mark = emoji(data, default="📊")
        if len(ctx.leads) == 1:
            claim = self._claim(data, ctx)
            label, value = ctx.leads[0]
            head = f"{ctx.flag}{mark} {ctx.player()} {claim}"
            text = "\n\n".join(b for b in (head, f"**{value.upper()}** {_title(label)}.", end) if b)
            return Post(self.key, text, "\n".join(p for p in (claim, end) if p))
        rows = [f"◉ {_title(label)} – 1st ({value})" for label, value in ctx.leads]
        head = f"{ctx.flag}{mark} {ctx.player(with_position=True)} vs {ctx.competition}:"
        text = "\n\n".join(b for b in (head, "\n".join(rows), end) if b)
        return Post(self.key, text, end)

    @staticmethod
    def _claim(data: dict, ctx: PostContext) -> str:
        """Frase de superlativo de uma liderança única, validada (ver a docstring da classe)."""
        claim = clean(data.get("claim"), max_len=160)
        plain, label = _fold(claim.replace("*", "")), ctx.leads[0][0]
        if not plain.startswith("is the "):
            raise FormatError('"claim" is required with one statistic and must start with "is the".')
        if stray := stray_numbers(plain, ctx.competition or "", label):
            raise FormatError(f'"claim" must not contain numbers or age groups other than those in the names '
                              f'"{ctx.competition}" and "{label}" (found: {", ".join(stray)}): the code adds the value '
                              'line.')
        if _fold(ctx.competition or "") not in plain:
            raise FormatError(f'"claim" must name the league exactly as "{ctx.competition}".')
        words = [w for w in re.findall(r"[a-z]+", _fold(label)) if len(w) >= 4]
        if words and not any(w in plain for w in words):
            raise FormatError(f'"claim" must name the statistic ("{label}").')
        if len(plain.split()) > 25:
            raise FormatError('"claim" must be at most 25 words.')
        return claim if claim.endswith((".", "!")) else claim + "."


class SeasonTotalsFormat(PostFormat):
    """Totais da época numa liga (jogos, golos, assistências, minutos por G/A), com as linhas escolhidas pelo código.

    Como nos posts de números da conta: uma linha curta por total e o nome no fim. O LLM escolhe o emoji e o remate.
    """

    key = "season"
    use_when = "a player's league totals this season; lines chosen by the code (facts.season_totals)."
    fields = ('{"emoji": "🔥", "closer": "UNREAL NUMBERS", "closer_emoji": "👏"}  (the code adds the lines, the name '
              'and the league. Optional closer: 1-6 words in CAPS, without numbers; null when the totals are modest)')
    example = ("15 GAMES.\n12 GOALS.\n11 ASSISTS.\n54 MINUTES PER G/A.\n\n**LAMINE YAMAL (19)** in LaLiga this "
               "season. 🇪🇸🔥\n\nUNREAL NUMBERS 👏")

    def fits(self, facts: dict) -> bool:
        """Só para totais escolhidos pelo código."""
        return bool(facts.get("season_totals"))

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet com os totais e o remate do LLM."""
        if not ctx.season_totals or not ctx.competition:
            raise FormatError("This format needs the season totals and the league.")
        end = closer(data)
        body = "\n".join(f"{value} {label}." for label, value in ctx.season_totals)
        scope = f"{ctx.competition} this season"
        if ctx.past_season:
            scope = f"the {ctx.past_season} {ctx.competition} season"
        name = f"{ctx.player()} in {scope}. {ctx.flag}{emoji(data, default='🔥')}"
        text = "\n\n".join(b for b in (body, name, end) if b)
        return Post(self.key, text, end, card=[CardStat(value, label) for label, value in ctx.season_totals])


class LastGamesFormat(PostFormat):
    """Últimos jogos na liga, uma linha por jogo com um símbolo por golo e assistência, escolhidos pelo código.

    O LLM escolhe só o emoji e o remate.
    """

    key = "last_games"
    use_when = "a player's last league games, one line per game; lines chosen by the code (facts.last_games)."
    fields = ('{"emoji": "🥶", "closer": "ON THE RISE", "closer_emoji": "🚀"}  (the code adds the sentence with the '
              'name and one line per game: ⚽ goal, 🅰️ assist, 🧤 clean sheet, ❌ none. Optional closer: 1-6 words in '
              'CAPS, without numbers, true to the form these games show; null when most games are ❌)')
    example = ("🏴󠁧󠁢󠁥󠁮󠁧󠁿🥶 **MIKEY MOORE (19)** in his last four Bundesliga games for Köln:\n\n⚽ vs Bayern München\n"
               "🅰️ vs Elversberg\n❌ vs Augsburg\n⚽⚽ vs RB Leipzig\n\nON THE RISE 🚀")
    _COUNTS = {2: "two ", 3: "three ", 4: "four ", 5: "five "}

    def fits(self, facts: dict) -> bool:
        """Só para jogos escolhidos pelo código."""
        return bool(facts.get("last_games"))

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet com os jogos e o remate do LLM."""
        if not ctx.last_games or not ctx.competition or not ctx.club:
            raise FormatError("This format needs the games, the league and the club.")
        end = closer(data)
        count = len(ctx.last_games)
        games = f"{self._COUNTS.get(count, '')}{ctx.competition} game{'s' if count > 1 else ''}"
        head = (f"{ctx.flag}{emoji(data, default='🔥')} {ctx.player()} in {ctx.pronoun} last {games} "
                f"for {ctx.club}:")
        rows = "\n".join(f"{marks} vs {opponent}" for marks, opponent in ctx.last_games)
        return Post(self.key, "\n\n".join(b for b in (head, rows, end) if b), end)


def _title(label: str) -> str:
    """Rótulo em Title Case, mantendo siglas e "per" ("Expected goals (xG) per 90" → "Expected Goals (xG) per 90")."""
    small = {"per", "in", "of", "on", "and", "+"}
    words = label.split()
    return " ".join(w.capitalize() if w.islower() and w.isalpha() and not (i and w in small) else w
                    for i, w in enumerate(words))


FORMATS: tuple[PostFormat, ...] = (MatchFormat(), SeasonFormat(), ComparisonFormat(), QuoteFormat(), HighlightFormat(),
                                   TransferFormat(), NewsFormat(), RankingFormat())


def allowed_formats(facts: dict) -> list[PostFormat]:
    """Tipos possíveis para estes factos.

    Uma lista de talentos só pode ser publicada como lista; uma liderança ou uma exibição com as linhas escolhidas
    pelo código, só nesse formato; um ranking, só como ranking.
    """
    for special in (TalentListFormat(), LastGamesFormat(), SeasonTotalsFormat(), StatLeaderFormat(),
                    PresetMatchFormat()):
        if special.fits(facts):
            return [special]
    ranking = [f for f in FORMATS if isinstance(f, RankingFormat) and f.fits(facts)]
    return ranking or [f for f in FORMATS if not isinstance(f, RankingFormat) and f.fits(facts)]


def missing_stats(written: str, facts: dict) -> list[str]:
    """Estatísticas dos factos cujos números não aparecem no texto escrito (pela ordem dos factos).

    Args:
        written: Texto escrito pelo LLM.
        facts: Factos enviados ao LLM (com "stats" em pares [rótulo, valor]).
    """
    used = _numbers(written)
    missing = []
    for label, value in facts.get("stats") or []:
        numbers = _numbers(str(value))
        if numbers and not numbers <= used:
            missing.append(f"{label} {value}")
    return missing


def _numbers(text: str) -> set[str]:
    """Números de um texto, normalizados (vírgula decimal → ponto)."""
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}


def repeats(written: str, text: str, copies: list[str]) -> bool:
    """Indica se um tweet repete um copy já enviado: o texto todo ou a última linha do LLM (remate ou frase).

    Nos formatos com as linhas escolhidas pelo código, o remate é a única parte que muda; sem nada escrito pelo LLM,
    o tweet sairia igual e conta como repetido. Emojis e negrito não contam na comparação (ver _fold).

    Args:
        written: Texto escrito pelo LLM.
        text: Tweet completo.
        copies: Copies já enviados da mesma história (vazio na primeira versão).
    """
    last, whole = _fold(written.strip().rpartition("\n")[2]), _fold(text)
    sent = [_fold(copy) for copy in copies]
    return any(not last or whole == copy or f" {last} " in f" {copy} " for copy in sent)


def mentions_name(written: str, name: str) -> bool:
    """Indica se o texto escrito pelo LLM repete o apelido do jogador (o nome é posto só pelo código)."""
    surname = _fold(name).split()[-1:] or [""]
    return bool(surname[0]) and f" {surname[0]} " in f" {_fold(written)} "
