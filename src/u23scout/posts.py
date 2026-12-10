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

from .graphics import CardStat

PLAYER = "{player}"
KEYCAPS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
_FLAG_CHARS = re.compile("[\U0001F1E6-\U0001F1FF\U000E0020-\U000E007F\U0001F3F4]")
_HAS_DIGIT = re.compile(r"\d")
_LEADING_NUMBER = re.compile(r"^\**\s*([€£$]?\d[\d.,/%]*\s*(?:[%KkMm]|KM/H|MPH)?)\**\s+(.+?)\.?$")
_TRAILING_COUNT = re.compile(r"^(.+?)\s*\((\d[\d.,/%]*)\)$")


class FormatError(ValueError):
    """Os campos devolvidos pelo LLM não servem para montar este tipo de tweet."""


@dataclass(frozen=True)
class RankEntry:
    """Uma linha de um ranking: nome do jogador e bandeira."""

    name: str
    flag: str = ""


@dataclass(frozen=True)
class PostContext:
    """Dados que o código põe no tweet (o LLM não os escreve).

    Attributes:
        name: Nome do jogador como aparece no tweet (fica em maiúsculas).
        age: Idade confirmada ou indicada no texto (None = sem parêntese).
        position: Posição curta (CB, ST…), usada nas exibições.
        flag: Bandeira da nacionalidade ("" se desconhecida).
        opponent: Adversário (exibições).
        quotes: Citações extraídas da notícia (as do tweet têm de ser estas).
        ranking: Linhas do ranking, pela ordem da fonte.
    """

    name: str
    age: int | None = None
    position: str | None = None
    flag: str = ""
    opponent: str | None = None
    quotes: tuple[str, ...] = ()
    ranking: tuple[RankEntry, ...] = ()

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


def closer(data: dict, required: bool = False) -> str:
    """Remate final: 1-4 palavras em maiúsculas + 1 emoji ("WHAT A PLAYER ⭐️"); vazio se não houver."""
    words = clean(data.get("closer"), max_len=40)
    if not words:
        if required:
            raise FormatError('"closer" is required for this format.')
        return ""
    if len(words.replace("*", "").split()) > 4:
        raise FormatError(f'"closer" must be 1-4 words, got "{words}".')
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
    """Minúsculas sem acentos nem pontuação (para comparar citações e nomes)."""
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


# ---------------------------------------------------------------- tipos de tweet

class PostFormat(ABC):
    """Um tipo de tweet da conta."""

    key: str
    use_when: str
    fields: str
    example: str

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
                "Never put season/career totals in this format.")
    fields = ('{"emoji": "💥", "achievements": [0-4 CAPS lines from this match, e.g. "CLEAN SHEET", "2 GOALS", '
              '"MOST DEF. CONTRIBUTIONS (9)"], "stats": [2-8 {"value": "93%", "label": "Pass Accuracy"} from this '
              'match, label in Title Case], "closer": "WHAT A PLAYER", "closer_emoji": "⭐️"}')
    example = ("🇪🇸💥 **JACOBO RAMÓN (21, CB)** vs Real Betis:\n\n• CLEAN SHEET\n• MOST DEF. CONTRIBUTIONS (9)\n"
               "• 93% Pass Accuracy\n• 65 Passes Completed\n• 17 Line-Breaking Passes\n• 5 Clearances\n• 4 Tackles\n"
               "• 100% Aerial Duels Won, 3/3\n• 5/7 Ground Duels Won\n\nWHAT A PLAYER ⭐️")

    def fits(self, facts: dict) -> bool:
        """Precisa do adversário e de pelo menos 3 estatísticas com números."""
        return bool(facts.get("opponent")) and _numeric_stats(facts) >= 3

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de exibição."""
        if not ctx.opponent:
            raise FormatError("This format needs the opponent.")
        achievements = [a.upper() for a in text_list(data, "achievements", 0, 4, max_len=40)]
        if any(len(a.split()) > 6 for a in achievements):
            raise FormatError("Each achievement must be a short CAPS line (max 6 words), not a sentence.")
        stats = stat_list(data, "stats", 2, 8)
        if len(achievements) + len(stats) < 3:
            raise FormatError("A match post needs at least 3 bullets.")
        bullets = [f"• {a}" for a in achievements] + [f"• {s.value} {s.label}" for s in stats]
        end = closer(data)
        head = f"{ctx.flag}{emoji(data, default='💥')} {ctx.player(with_position=True)} vs {ctx.opponent}:"
        text = "\n\n".join(b for b in (head, "\n".join(bullets), end) if b)
        card = card_from_lines(achievements) + stats
        return Post(self.key, text, "\n".join(achievements + [f"{s.value} {s.label}" for s in stats] + [end]),
                    card=list(reversed(card[:4])))


class SeasonFormat(PostFormat):
    """Números de um período (época, últimos jogos, carreira) em linhas curtas, com o nome no fim."""

    key = "season"
    use_when = ("impressive totals over ONE period (season, last N games, career) with 2-4 numbers. Every line is a "
                "total for that same period: never mix in numbers from a single match.")
    fields = '{"lines": [2-4 {"value": "4", "label": "GOALS"}], "emoji": "🔥"}'
    example = "2 STARTS.\n4 GOALS.\n1 ASSIST.\n\n**RAYANE BOUNIDA (20)** 🇲🇦🔥"

    def fits(self, facts: dict) -> bool:
        """Precisa de pelo menos 2 estatísticas com números."""
        return _numeric_stats(facts) >= 2

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de números da época."""
        lines = stat_list(data, "lines", 2, 4)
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

    def render(self, data: dict, ctx: PostContext) -> Post:
        """Monta o tweet de frase."""
        headline = clean(data.get("headline"), max_len=220)
        lines = text_list(data, "lines", 0, 4, max_len=100)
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
    use_when = ("one impressive stat, ratio or record (e.g. CIES data, 'a goal every 60 minutes', fastest, "
                "youngest). Headline with the key figure in **bold**, optional supporting number lines.")
    fields = ('{"emoji": "😳", "headline": "{player} scores a Premier League Goal **EVERY 60 MINUTES** on the pitch.", '
              '"lines": [0-4 lines that START with a number, e.g. "238 MINUTES PLAYED.", "4 GOALS."], '
              '"closer": "**PHENOMENAL**" or null, "closer_emoji": "👏"}')
    example = ("🇳🇱😳 **EMANUEL EMEGHA (23)** scores a Premier League Goal **EVERY 60 MINUTES** on the pitch.\n\n"
               "238 MINUTES PLAYED.\n4 GOALS.\n\n**PHENOMENAL** 👏\n\n—— another one ——\n\n"
               "🇫🇷🏎️ **JOANE GADOU (19)** is the **FASTEST U22 CENTER-BACK** in the WORLD.\n\n"
               "**35.8 KM/H** of Maximum Speed Reach.\n\n[CIES]")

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


class RankingFormat(PostFormat):
    """Ranking de jogadores jovens de uma fonte de dados: frase de abertura e a lista numerada (montada pelo código)."""

    key = "ranking"
    use_when = "the story is a ranked list of young players from a data source (CIES, Opta, Transfermarkt…)."
    fields = ('{"emoji": "🌍🔝", "headline": "The **10 U23s** most likely to join one of the **10 richest clubs in the '
              'world** in the near future according to CIES:"}  (the numbered list is added by the code)')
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
        rows = [f"{KEYCAPS[i]} {entry.name} {entry.flag}".rstrip() for i, entry in enumerate(ctx.ranking[:10])]
        text = f"{emoji(data, default='📊')} {headline}\n\n" + "\n".join(rows)
        return Post(self.key, text, headline)


FORMATS: tuple[PostFormat, ...] = (MatchFormat(), SeasonFormat(), QuoteFormat(), HighlightFormat(), TransferFormat(),
                                   NewsFormat(), RankingFormat())


def allowed_formats(facts: dict) -> list[PostFormat]:
    """Tipos possíveis para estes factos. Um ranking só pode ser publicado como ranking."""
    ranking = [f for f in FORMATS if isinstance(f, RankingFormat) and f.fits(facts)]
    return ranking or [f for f in FORMATS if not isinstance(f, RankingFormat) and f.fits(facts)]


def mentions_name(written: str, name: str) -> bool:
    """Indica se o texto escrito pelo LLM repete o apelido do jogador (o nome é posto só pelo código)."""
    surname = _fold(name).split()[-1:] or [""]
    return bool(surname[0]) and f" {surname[0]} " in f" {_fold(written)} "
