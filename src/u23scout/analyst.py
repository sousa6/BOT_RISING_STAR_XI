"""Análise das notícias com o LLM: triagem rápida pelos títulos e extração de factos do artigo."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .graphics import CardStat
from .llm import LLMClient
from .sources import NewsItem

log = logging.getLogger(__name__)

CATEGORIES = ("performance", "stats", "record", "transfer", "quote", "callup", "award", "debut", "injury", "news")

PREFILTER_SYSTEM = """You triage football news for an X account about young players (age {max_age} or under).
Only association football (soccer). Exclude every other sport (cricket, rugby, American football, basketball,
tennis, Australian rules, etc.), even if the player is young.
Select the items whose main subject is a specific individual footballer who is, or very likely is,
{max_age} years old or younger, and the story is about: a match performance, statistics or a record,
a transfer or contract, a national-team call-up, an award, a debut, a significant injury, or other notable news.
Exclude: generic match reports without an individual young player at the centre, managers, veterans,
listicles of many players, betting, and items about players clearly older than {max_age}.
Reply with JSON: {{"relevant": [<item numbers>]}}"""

EXTRACT_SYSTEM = """You extract facts about a young footballer from a news article for a social media account.
Use ONLY information present in the text. Never invent numbers, ages, clubs or quotes. Use null when unknown.
Reply with JSON:
{{
 "is_young_player_story": bool,       // true only if the story centres on ONE association-football (soccer)
                                       // player aged {max_age} or under; false for any other sport
 "player_name": str|null,              // name as commonly known (e.g. "Lamine Yamal")
 "full_name": str|null,                // first + last name if the text gives it (e.g. "Andreas Schjelderup")
 "age_in_text": int|null,              // only if the text states it
 "club": str|null,
 "nationality": str|null,              // country the player represents
 "position": str|null,                 // short: GK, CB, RB, LB, CM, DM, AM, RW, LW, ST
 "category": one of {categories},
 "competition": str|null,              // competition of the match/story (e.g. "UEFA Youth League", "Serie A")
 "opponent": str|null,                 // for a match performance
 "related_club": str|null,             // transfer: the club buying/interested; otherwise null
 "credit": str|null,                   // original data/news source named in the text (e.g. "CIES", "Opta",
                                       // "Tuttosport", "@FabrizioRomano"); null if none is named
 "quotes": [str],                      // player's quotes, translated to English if needed
 "facts": [str],                       // 2-6 short factual points IN ENGLISH, with the numbers from the text
 "stats": [[str, str]],                // ordered [label, value] pairs stated in the text, most notable first
 "card_stats": [{{"value": str, "label": str}}],
                                       // 2-4 headline NUMBERS for a graphic (e.g. 21 GAMES, 18 GOALS,
                                       // 83 MINUTES PER GOAL); value = short number only; most impressive LAST;
                                       // empty if the text has fewer than 2 such numbers
 "newsworthiness": int                 // 1-10: how much followers of a wonderkid account would care
}}
Newsworthiness scale: 9-10 historic record, standout big-match performance with stats, major transfer (fee stated);
7-8 award, notable stats ranking, first senior call-up, debut at a top club, concrete transfer interest;
4-6 routine appearance, contract talk, generic praise; 1-3 press-conference previews, routine quotes, rumours
without a named source."""


_NULL_WORDS = {"null", "none", "unknown", "n/a", "na", "-"}


def _text(value: object) -> str:
    """Texto limpo de um campo do LLM; "null", "unknown" e afins contam como vazio."""
    text = str(value or "").strip()
    return "" if text.lower() in _NULL_WORDS else text


@dataclass
class StoryFacts:
    """Factos extraídos sobre um jogador a partir de uma notícia.

    Attributes:
        item: Notícia de origem.
        player_name: Nome do jogador.
        full_name: Nome completo, se o texto o der (melhora a verificação da idade).
        category: Tipo de história (ver CATEGORIES).
        facts: Pontos factuais curtos.
        stats: Estatísticas indicadas no texto, por ordem (rótulo, valor).
        score: Relevância 1-10 atribuída pelo LLM.
        age_in_text: Idade indicada no texto, se existir.
        club: Clube.
        nationality: Nacionalidade.
        position: Posição.
        competition: Competição da história (ex.: "UEFA Youth League").
        opponent: Adversário (exibições).
        related_club: Clube comprador/interessado (transferências).
        credit: Fonte original dos dados/notícia citada no texto.
        quotes: Citações do jogador.
        card_stats: Números para o cartão gráfico.
        image_url: Imagem do artigo, se existir.
        verified_age: Idade confirmada pela Wikidata (preenchida depois).
        wikimedia_image: Foto livre da Wikimedia (preenchida depois).
        requires_verified_age: Se True, só segue com idade confirmada na Wikidata (ex.: estatísticas de jogo,
            onde a maioria dos jogadores não é sub-23 e o texto não indica idades).
    """

    item: NewsItem
    player_name: str
    category: str
    facts: list[str]
    stats: list[tuple[str, str]]
    score: int
    age_in_text: int | None = None
    full_name: str | None = None
    club: str | None = None
    nationality: str | None = None
    position: str | None = None
    competition: str | None = None
    opponent: str | None = None
    related_club: str | None = None
    credit: str | None = None
    quotes: list[str] = field(default_factory=list)
    card_stats: list[CardStat] = field(default_factory=list)
    image_url: str | None = None
    verified_age: int | None = None
    wikimedia_image: str | None = None
    requires_verified_age: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def best_age(self) -> int | None:
        """Idade a usar: a verificada, senão a indicada no texto."""
        return self.verified_age if self.verified_age is not None else self.age_in_text


class StoryAnalyst:
    """Usa o LLM para escolher as notícias relevantes e extrair os factos."""

    def __init__(self, llm: LLMClient, max_age: int, batch_size: int = 40) -> None:
        """Cria o analista.

        Args:
            llm: Cliente LLM.
            max_age: Idade máxima considerada sub-23.
            batch_size: Número de títulos por pedido de triagem.
        """
        self.llm = llm
        self.max_age = max_age
        self.batch_size = batch_size

    def prefilter(self, items: list[NewsItem]) -> list[NewsItem]:
        """Triagem barata só com títulos e resumos.

        Args:
            items: Notícias candidatas.

        Returns:
            As notícias que o LLM considerou sobre um jogador jovem.
        """
        selected: list[NewsItem] = []
        system = PREFILTER_SYSTEM.format(max_age=self.max_age)
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            listing = "\n".join(
                f"{n}. {it.title} — {it.summary[:200]}" for n, it in enumerate(batch, start=1)
            )
            answer = self.llm.json(system, listing)
            for number in answer.get("relevant", []):
                if isinstance(number, int) and 1 <= number <= len(batch):
                    selected.append(batch[number - 1])
        log.info("Triagem: %d de %d notícias selecionadas", len(selected), len(items))
        return selected

    def extract(self, item: NewsItem, article_text: str, image_url: str | None) -> StoryFacts | None:
        """Extrai os factos de uma notícia.

        Args:
            item: Notícia.
            article_text: Texto do artigo (pode ser vazio; usa-se então o resumo).
            image_url: Imagem do artigo, se houver.

        Returns:
            StoryFacts, ou None se não for uma história sobre um jogador jovem.
        """
        system = EXTRACT_SYSTEM.format(max_age=self.max_age, categories=list(CATEGORIES))
        body = article_text or item.summary
        user = f"TITLE: {item.title}\nSOURCE: {item.source}\n\nTEXT:\n{body}"
        data = self.llm.json(system, user)
        name = _text(data.get("player_name"))
        if not data.get("is_young_player_story") or not name:
            return None
        category = data.get("category") if data.get("category") in CATEGORIES else "news"
        age = data.get("age_in_text")
        return StoryFacts(
            item=item,
            player_name=name,
            category=category,
            facts=[str(f) for f in data.get("facts") or []][:6],
            stats=self._pairs(data.get("stats")),
            score=int(data.get("newsworthiness") or 0),
            age_in_text=age if isinstance(age, int) else None,
            full_name=_text(data.get("full_name")) or None,
            club=_text(data.get("club")) or None,
            nationality=_text(data.get("nationality")) or None,
            position=_text(data.get("position")) or None,
            competition=_text(data.get("competition")) or None,
            opponent=_text(data.get("opponent")) or None,
            related_club=_text(data.get("related_club")) or None,
            credit=_text(data.get("credit")) or None,
            quotes=[str(q) for q in data.get("quotes") or []][:3],
            card_stats=self._card_stats(data.get("card_stats")),
            image_url=image_url,
        )

    @staticmethod
    def _pairs(raw: object) -> list[tuple[str, str]]:
        """Normaliza as estatísticas: aceita [[rótulo, valor]] ou {rótulo: valor}."""
        if isinstance(raw, dict):
            return [(str(k), str(v)) for k, v in raw.items()]
        if isinstance(raw, list):
            return [(str(p[0]), str(p[1])) for p in raw if isinstance(p, list | tuple) and len(p) == 2]
        return []

    @staticmethod
    def _card_stats(raw: object) -> list[CardStat]:
        """Valida os números do cartão: valores curtos que contenham pelo menos um dígito."""
        result = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            value, label = str(entry.get("value", "")).strip(), str(entry.get("label", "")).strip()
            if value and label and len(value) <= 6 and any(ch.isdigit() for ch in value):
                result.append(CardStat(value=value, label=label))
        return result[:4]
