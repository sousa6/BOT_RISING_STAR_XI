"""Análise das notícias com o LLM: triagem rápida pelos títulos e extração de factos do artigo."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .graphics import CardStat
from .interest import INTEREST_SCALE, InterestFilter, to_int
from .llm import LLMClient, llm_stage
from .owner_feedback import RejectedStory, feedback_prompt
from .sources import NewsItem

log = logging.getLogger(__name__)

CATEGORIES = ("performance", "stats", "record", "transfer", "quote", "callup", "award", "debut", "injury", "news")

PREFILTER_SYSTEM = """You triage football news for an X account about young players (age {max_age} or under).
Only association football (soccer). Exclude every other sport (cricket, rugby, American football, basketball,
tennis, Australian rules, etc.), even if the player is young.
Select the items whose main subject is a specific individual footballer who is, or very likely is,
{max_age} years old or younger, and the story is about: a match performance, statistics or a record,
a transfer or contract, a national-team call-up, an award, a debut, a significant injury, or other notable news.
Also select rankings of young players published by a data source (CIES, Opta, Transfermarkt, etc.).
Exception to the age limit: a player aged {lead_age} or under also counts when the story is that he LEADS (ranks 1st
in) a statistic among a peer group (a league, a position, players of an age), e.g. CIES, Opta, WhoScored, Sofascore,
FotMob, DataMB or Gradient Sports data.
Exclude: generic match reports without an individual young player at the centre, managers, veterans,
opinion listicles, betting, retrospectives/anniversaries of old events, round-ups of past weeks, and items about
players clearly older than {max_age}. The account posts news of the day: skip items clearly about older events.
Then score the interest of every selected item. Do not leave an item out because its interest is low: select it and
give it the low score.
{interest_scale}
Reply with JSON: {{"relevant": [{{"item": int, "interest": int|null, "why": str}}]}}
"interest" is null when the title and summary do not show the level of the clubs and of the player (the article is
read and scored later); "why" is the reason for the score in at most 10 words, in English."""

EXTRACT_SYSTEM = """You extract facts about a young footballer from a news article or social-media post.
Use ONLY information present in the text. Never invent numbers, ages, clubs or quotes. Use null when unknown.
Today is {today}. The account only posts news of the day: an article published today about a match or event from
several days ago is NOT current.
Reply with JSON:
{{
 "sport": str,                         // "football" for association football (soccer); otherwise the sport's name
 "event_date": str,                    // YYYY-MM-DD of the match/event the story is about. Relative words
                                       // ("last night", "on Saturday", "this week") count from PUBLISHED. When the
                                       // story is the news itself (a transfer report, a ranking, an interview), the
                                       // day it was first reported; if the text says it was reported earlier,
                                       // that earlier day. Your best estimate, never null
 "is_current": bool,                   // false if the main event is not from today or yesterday: old matches,
                                       // weekly round-ups, anniversaries, retrospectives, career summaries,
                                       // re-reports of news already known
 "is_young_player_story": bool,       // true if a football player aged {max_age} or under is the main subject or one
                                       // of the main subjects: match hero, goals/saves/assists, record, stats,
                                       // transfer interest or bid, contract, future/speculation, call-up, debut,
                                       // award, injury, disciplinary case, quotes. Also true for a ranking of young
                                       // players from a data source (see "ranking"). A player in an age-group team or
                                       // competition (U17, U19, U20, U21, Youth League, academy) counts as young even
                                       // if the text gives no age. NEVER false just because the text does not say how
                                       // old he is: judge his age by what you know about him, and if you cannot tell,
                                       // answer true. False if you know he is older. The code checks his date of birth
 "leads_statistic": bool,              // true only if the main player RANKS 1ST in a statistic among a peer group
                                       // (league, position, age group) according to a data source (CIES, Opta,
                                       // WhoScored, Sofascore, FotMob, DataMB, Gradient Sports...). Then a player
                                       // aged {lead_age} or under also counts as young for is_young_player_story
 "reject_reason": str|null,            // when is_young_player_story is false: short reason in English
 "player_name": str|null,              // name as commonly known (e.g. "Lamine Yamal"). If several young players
                                       // feature, pick the most prominent (decisive goal/save, transfer target, most
                                       // detail) and mention the others in "facts". In a ranking, the 1st player
 "full_name": str|null,                // first + last name if the text gives it (e.g. "Andreas Schjelderup")
 "age_in_text": int|null,              // only if the text states it
 "age_basis": "text"|"knowledge"|"unknown", // how you know he is young enough: the text shows it (age, birth
                                       // year, youth team), you know the player, or you cannot tell
 "age_group": int|null,                // age limit of the youth team/competition he plays for in this story
                                       // (U17 → 17, U19/Youth League → 19, U20 → 20, U21 → 21); null otherwise
 "club": str|null,
 "nationality": str|null,              // country the player represents
 "nationality_code": str|null,         // ISO 3166-1 alpha-2 of that country ("ES", "MA"); England "GB-ENG",
                                       // Scotland "GB-SCT", Wales "GB-WLS"; null if unknown
 "position": str|null,                 // short: GK, CB, RB, LB, CM, DM, AM, RW, LW, ST
 "category": one of {categories},
 "competition": str|null,              // competition of the match/story (e.g. "UEFA Youth League", "Serie A")
 "opponent": str|null,                 // for a match performance
 "related_club": str|null,             // transfer: the club buying/interested; otherwise null
 "credit": str|null,                   // organisation, outlet or journalist the text cites as the ORIGIN of the
                                       // data or news (e.g. "CIES", "Opta", "Fabrizio Romano", "The Athletic").
                                       // A data provider cited by its @account counts, by its name
                                       // ("data: @gradientsports.bsky.social" → "Gradient Sports").
                                       // NEVER the account or user who posted/shared it; null if none is cited
 "quotes": [str],                      // player's quotes, translated to English if needed
 "facts": [str],                       // 2-10 short factual points IN ENGLISH, with the numbers from the text;
                                       // say whether each number is from one match or a season/period. For data
                                       // studies (CIES, Opta…): what is measured, the peer group (e.g. "U22
                                       // centre-backs in 50 leagues"), the period and the player's rank
 "stats": [[str, str]],                // EVERY numeric stat the text gives for the main player, in [label, value]
                                       // pairs, most notable first: all match stats (minutes, goals, assists,
                                       // shots, passes, pass accuracy, key passes, dribbles, duels, tackles,
                                       // interceptions, clearances, recoveries, saves, rating, speed, distance…),
                                       // never only the top 2-3. Label says the scope when it is not the match
                                       // ("Season goals"). A rank among peers is a stat too: ["Forward passes per
                                       // 90", "1st"]
 "ranking": [{{"name": str, "nationality_code": str|null, "value": str|null}}],
                                       // only for a ranking of players: all entries in the source's order;
                                       // value = the measured figure for that player if given ("€80M", "2,345'")
 "ranking_metric": str|null,           // only for a ranking: what the value measures ("Transfer value")
 "ranking_age_limit": int|null,        // only for a ranking: its age group (U23 → 23, U21 → 21)
 "newsworthiness": int,                // 1-10: how much followers of a wonderkid account would care
 "audience_interest": int,             // 1-10: see the interest scale; judged separately from newsworthiness
 "interest_reason": str                // why that interest score, in at most 10 words, in English
}}
Newsworthiness scale: 9-10 historic record, standout big-match performance with stats, major transfer (fee stated);
7-8 award, notable stats ranking, first senior call-up, debut at a top club, concrete transfer interest;
4-6 routine appearance, contract talk, generic praise; 1-3 press-conference previews, routine quotes, rumours
without a named source.
{interest_scale}"""

FOOTBALL_WORDS = ("football", "soccer", "association football", "futebol", "futbol", "fútbol", "calcio")
_PLATFORMS = re.compile(r"\b(bluesky|bsky|reddit|r/\w+|twitter|x\.com|instagram|tiktok|youtube)\b", re.I)


def clean_credit(credit: str, item_source: str, text: str) -> str | None:
    """Crédito válido: tem de ser citado no texto e não pode ser a conta ou a rede onde a notícia apareceu.

    Args:
        credit: Crédito proposto pelo LLM.
        item_source: Fonte do item (ex.: "Bluesky @conta.bsky.social", "Reddit r/soccer", "BBC Sport").
        text: Título e texto da notícia.

    Returns:
        O crédito, ou None se não for uma origem verificável dos dados.
    """
    name = credit.strip().strip("[]").strip()
    bare = name.lstrip("@").lower()
    account = re.sub(r"[\W_]", "", bare)  # "Gradient Sports" → a conta @gradientsports
    if not account or _PLATFORMS.search(name) or bare in item_source.lower() or account in _accounts(item_source):
        return None
    return name if bare in text.lower().replace("@", "") or account in _accounts(text) else None


def _accounts(text: str) -> set[str]:
    """Contas mencionadas com @ no texto, sem o domínio nem pontuação ("@Gradient_Sports" → "gradientsports")."""
    return {handle.replace("_", "").replace("-", "") for handle in re.findall(r"@([\w-]+)", text.lower())}


@dataclass(frozen=True)
class RankedPlayer:
    """Uma entrada de um ranking extraído da notícia.

    Attributes:
        name: Nome do jogador.
        nationality_code: Código ISO do país (bandeira).
        value: Valor medido pela fonte para este jogador ("€80M"), se a notícia o der.
    """

    name: str
    nationality_code: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class TalentEntry:
    """Um jogador de uma lista de talentos sub-23.

    Attributes:
        name: Nome do jogador.
        age: Idade.
        position: Posição curta (CB, RW…).
        nationality_code: Código ISO do país (bandeira).
        club: Clube atual.
        image_url: Foto livre (Wikimedia), se existir.
    """

    name: str
    age: int
    position: str | None = None
    nationality_code: str | None = None
    club: str | None = None
    image_url: str | None = None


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
        nationality_code: Código ISO do país (bandeira); o da Wikidata substitui o do LLM.
        position: Posição.
        competition: Competição da história (ex.: "UEFA Youth League").
        opponent: Adversário (exibições).
        related_club: Clube comprador/interessado (transferências).
        credit: Fonte original dos dados/notícia citada no texto.
        quotes: Citações do jogador.
        card_stats: Números para o cartão gráfico (vêm do tweet montado, ver Copywriter).
        ranking: Entradas de um ranking (histórias de ranking).
        ranking_age_limit: Escalão do ranking (U23 → 23).
        ranking_metric: O que o valor de cada entrada do ranking mede ("Transfer value"), se houver.
        event_date: Data do acontecimento (jogo, notícia), segundo a extração; None se desconhecida.
        age_group: Escalão da equipa/competição em que joga na história (Sub-17 → 17), se for de formação.
        image_url: Imagem do artigo, se existir.
        verified_age: Idade confirmada pela Wikidata (preenchida depois).
        wikimedia_image: Foto livre da Wikimedia (preenchida depois).
        requires_verified_age: Se True, só segue com idade confirmada na Wikidata (ex.: estatísticas de jogo,
            onde a maioria dos jogadores não é sub-23 e o texto não indica idades).
        age_source: Fonte estruturada da idade já confirmada (ex.: "FotMob"); sem ela, confirma-se na Wikidata.
        bullets: Linhas de um post de exibição já escolhidas pelo código (ver highlights.StatSelector).
        rating: Nota do jogador no jogo (FotMob).
        exceptional: Exibição excecional (nota 9+ ou 3+ golos/assistências): permite a frase de abertura.
        match_url: Página do jogo no FotMob (para o print da nota).
        talents: Lista de talentos sub-23 de uma equipa ou seleção (posts de lista).
        talents_for_llm: Se os jogadores da lista podem seguir para o LLM; False quando a fonte o proíbe
            (Transfermarkt): o LLM recebe só o número de jogadores e escreve a frase e o remate sem os nomes.
        age_limit: Idade máxima desta história, quando é diferente da geral: numa liderança de uma estatística
            (1.º lugar) aceita-se um ano a mais (sub-24). None = a idade máxima geral.
        leads: Estatísticas que o jogador lidera (rótulo, valor), já escolhidas pelo código (ver statleaders).
        season_totals: Totais da época numa liga (rótulo, valor), já escolhidos pelo código (ver seasonstats).
        previous_copies: Copies já enviados desta história, quando se pede outra versão (a nova tem de ser diferente).
        past_season: Época desses totais ("2025/2026") quando já não é a atual; None = «this season».
        last_games: Últimos jogos na liga (símbolos, adversário), pela ordem em que foram jogados (ver lastgames).
        pronoun: Determinante da frase desses jogos ("his", "her" ou "the").
    """

    item: NewsItem
    player_name: str
    category: str
    facts: list[str]
    stats: list[tuple[str, str]]
    score: int
    age_in_text: int | None = None
    age_group: int | None = None
    full_name: str | None = None
    club: str | None = None
    nationality: str | None = None
    nationality_code: str | None = None
    position: str | None = None
    competition: str | None = None
    opponent: str | None = None
    related_club: str | None = None
    credit: str | None = None
    quotes: list[str] = field(default_factory=list)
    card_stats: list[CardStat] = field(default_factory=list)
    ranking: list[RankedPlayer] = field(default_factory=list)
    ranking_age_limit: int | None = None
    ranking_metric: str | None = None
    event_date: date | None = None
    image_url: str | None = None
    verified_age: int | None = None
    wikimedia_image: str | None = None
    requires_verified_age: bool = False
    notes: list[str] = field(default_factory=list)
    age_source: str | None = None
    bullets: list[str] = field(default_factory=list)
    rating: float | None = None
    exceptional: bool = False
    match_url: str | None = None
    talents: list[TalentEntry] = field(default_factory=list)
    talents_for_llm: bool = True
    age_limit: int | None = None
    leads: list[tuple[str, str]] = field(default_factory=list)
    season_totals: list[tuple[str, str]] = field(default_factory=list)
    previous_copies: list[str] = field(default_factory=list)
    past_season: str | None = None
    last_games: list[tuple[str, str]] = field(default_factory=list)
    pronoun: str = "the"

    @property
    def best_age(self) -> int | None:
        """Idade a usar: a verificada, senão a indicada no texto."""
        return self.verified_age if self.verified_age is not None else self.age_in_text


class StoryAnalyst:
    """Usa o LLM para escolher as notícias relevantes e extrair os factos."""

    def __init__(self, llm: LLMClient, max_age: int, batch_size: int = 40, max_event_age_days: int = 1,
                 lead_age: int | None = None, min_interest: int = 0,
                 rejections: list[RejectedStory] | None = None) -> None:
        """Cria o analista.

        Args:
            llm: Cliente LLM.
            max_age: Idade máxima considerada sub-23.
            batch_size: Número de títulos por pedido de triagem.
            max_event_age_days: Dias máximos entre o acontecimento e hoje (1 = hoje ou ontem: o jogo da noite
                anterior ainda conta).
            lead_age: Idade máxima quando o jogador lidera uma estatística (por omissão, max_age).
            min_interest: Interesse internacional mínimo (1-10), na triagem e na extração; 0 = sem filtro.
            rejections: Histórias que o dono marcou como «Não interessa» (exemplos para a triagem).
        """
        self.llm = llm
        self.interest = InterestFilter(min_interest)
        self.rejections = rejections or []
        self.max_age = max_age
        self.lead_age = max(lead_age or max_age, max_age)
        self.max_event_age = timedelta(days=max_event_age_days)
        self.batch_size = batch_size

    def prefilter(self, items: list[NewsItem]) -> list[NewsItem]:
        """Triagem barata só com títulos e resumos.

        Args:
            items: Notícias candidatas.

        Returns:
            As notícias que o LLM considerou sobre um jogador jovem e com interesse internacional.
        """
        selected: list[NewsItem] = []
        system = PREFILTER_SYSTEM.format(max_age=self.max_age, lead_age=self.lead_age,
                                         interest_scale=INTEREST_SCALE) + feedback_prompt(self.rejections)
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            listing = "\n".join(
                f"{n}. {it.title} — {it.summary[:200]}" for n, it in enumerate(batch, start=1)
            )
            with llm_stage("triagem"):
                answer = self.llm.json(system, listing)
            for number, entry in self._triaged(answer.get("relevant"), len(batch)).items():
                item = batch[number - 1]
                reason = self.interest.rejection(entry.get("interest"), entry.get("why"))
                if reason:
                    log.info("Rejeitado na triagem (%s): %s — %s", item.source, reason, item.title[:90])
                else:
                    selected.append(item)
        log.info("Triagem: %d de %d notícias selecionadas", len(selected), len(items))
        return selected

    @staticmethod
    def _triaged(raw: object, count: int) -> dict[int, dict]:
        """Notícias escolhidas na triagem, por número, com o interesse e o motivo.

        Aceita também só o número, sem interesse: a notícia segue e é avaliada na extração.
        """
        chosen: dict[int, dict] = {}
        for entry in raw if isinstance(raw, list) else []:
            data = entry if isinstance(entry, dict) else {"item": entry}
            number = to_int(data.get("item"))
            if number is not None and 1 <= number <= count:
                chosen.setdefault(number, data)
        return chosen

    def extract(self, item: NewsItem, article_text: str, image_url: str | None,
                now: datetime | None = None) -> StoryFacts | None:
        """Extrai os factos de uma notícia e rejeita as que não são de futebol ou não são atuais.

        Args:
            item: Notícia.
            article_text: Texto do artigo (pode ser vazio; usa-se então o resumo).
            image_url: Imagem do artigo, se houver.
            now: Momento de referência (por omissão, agora).

        Returns:
            StoryFacts, ou None se não for uma história atual de futebol sobre um jogador jovem, com interesse
            internacional.
        """
        today = (now or datetime.now().astimezone()).date()
        system = EXTRACT_SYSTEM.format(max_age=self.max_age, lead_age=self.lead_age, categories=list(CATEGORIES),
                                       today=today.isoformat(), interest_scale=INTEREST_SCALE)
        body = article_text or item.summary
        user = f"TITLE: {item.title}\nSOURCE: {item.source}\nPUBLISHED: {item.published or 'unknown'}\n\nTEXT:\n{body}"
        with llm_stage("extracao"):
            data = self.llm.json(system, user)
        name = _text(data.get("player_name"))
        if not data.get("is_young_player_story") or not name:
            log.info("Descartado (%s): %s — %s", item.source,
                     _text(data.get("reject_reason")) or "não é sobre um jogador jovem", item.title[:90])
            return None
        reason = self.rejection(data, item, today)
        if reason:
            log.info("Rejeitado %s (%s): %s — %s", name, item.source, reason, item.title[:90])
            return None
        category = data.get("category") if data.get("category") in CATEGORIES else "news"
        log.info("Extraído %s (%s, acontecimento %s, interesse %s): %s", name, item.source,
                 _text(data.get("event_date")) or "?", _text(data.get("audience_interest")) or "?", item.title[:90])
        age = data.get("age_in_text")
        credit = _text(data.get("credit"))
        return StoryFacts(
            item=item,
            player_name=name,
            category=category,
            facts=[str(f) for f in data.get("facts") or []][:10],
            stats=self._pairs(data.get("stats")),
            score=int(data.get("newsworthiness") or 0),
            age_in_text=age if isinstance(age, int) else None,
            age_group=data.get("age_group") if isinstance(data.get("age_group"), int) else None,
            full_name=_text(data.get("full_name")) or None,
            club=_text(data.get("club")) or None,
            nationality=_text(data.get("nationality")) or None,
            nationality_code=_text(data.get("nationality_code")).upper() or None,
            position=_text(data.get("position")) or None,
            competition=_text(data.get("competition")) or None,
            opponent=_text(data.get("opponent")) or None,
            related_club=_text(data.get("related_club")) or None,
            credit=item.credit or (clean_credit(credit, item.source, f"{item.title}\n{body}") if credit else None),
            quotes=[str(q) for q in data.get("quotes") or []][:3],
            ranking=self._ranking(data.get("ranking")),
            ranking_age_limit=data.get("ranking_age_limit") if isinstance(data.get("ranking_age_limit"), int) else None,
            ranking_metric=_text(data.get("ranking_metric")) or None,
            event_date=self.event_date(data),
            image_url=image_url,
            age_limit=self.lead_age if data.get("leads_statistic") is True and self.lead_age > self.max_age else None,
            requires_verified_age=data.get("age_basis") == "unknown",  # ninguém sabe a idade: só com a Wikidata
        )

    def rejection(self, data: dict, item: NewsItem, today: date) -> str | None:
        """Motivo para rejeitar a história (outro desporto, não é do dia, interesse só local), ou None se segue.

        A referência é hoje, não a data de publicação: uma notícia publicada hoje sobre um jogo de há três dias
        já não é do dia. Sem data do acontecimento não há como garantir que é atual, e a notícia é rejeitada.

        Args:
            data: Resposta do LLM.
            item: Notícia (só para o log).
            today: Data de hoje.
        """
        sport = _text(data.get("sport")).lower()
        if sport not in FOOTBALL_WORDS:
            return f"não é futebol ({sport or 'desporto desconhecido'})"
        if data.get("is_current") is False:
            return "não é atual (fala de acontecimentos passados)"
        event = self.event_date(data)
        if event is None:
            return "sem data do acontecimento"
        if event < today - self.max_event_age:
            return f"acontecimento de {event.isoformat()}, não é do dia ({today.isoformat()})"
        return self.interest.rejection(data.get("audience_interest"), data.get("interest_reason"))

    @staticmethod
    def event_date(data: dict) -> date | None:
        """Data do acontecimento indicada pelo LLM (YYYY-MM-DD), ou None se não vier ou não for válida."""
        try:
            return date.fromisoformat(_text(data.get("event_date"))[:10])
        except ValueError:
            return None

    @staticmethod
    def _pairs(raw: object) -> list[tuple[str, str]]:
        """Normaliza as estatísticas: aceita [[rótulo, valor]] ou {rótulo: valor}."""
        if isinstance(raw, dict):
            return [(str(k), str(v)) for k, v in raw.items()]
        if isinstance(raw, list):
            return [(str(p[0]), str(p[1])) for p in raw if isinstance(p, list | tuple) and len(p) == 2]
        return []

    @staticmethod
    def _ranking(raw: object) -> list[RankedPlayer]:
        """Entradas do ranking com nome, pela ordem da fonte."""
        entries = []
        for entry in raw if isinstance(raw, list) else []:
            if isinstance(entry, dict) and _text(entry.get("name")):
                code = _text(entry.get("nationality_code")).upper() or None
                entries.append(RankedPlayer(_text(entry["name"]), code, _text(entry.get("value")) or None))
        return entries
