"""Geração do copy para o X, imitando o estilo dos tweets de exemplo."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from .analyst import StoryFacts
from .flags import flag_emoji
from .graphics import CardStat
from .llm import LLMClient, llm_stage
from .posts import (
    FormatError,
    Post,
    PostContext,
    PostFormat,
    RankEntry,
    TalentRow,
    allowed_formats,
    mentions_name,
    missing_stats,
    repeats,
)
from .textstyle import render_bold_markers, x_length

log = logging.getLogger(__name__)

COPY_SYSTEM = """You prepare posts for a football X account ({followers} followers) about young players, in {language}.
You do NOT write the whole post. Choose ONE format below and fill ITS fields; the code builds the post and adds
the flag, the player's name, age and position, the opponent and the numbered ranking list.

FORMATS YOU MAY USE FOR THIS STORY:
{formats}

RULES:
- Every number, result and claim must come from the facts. Few facts → fewer lines; never pad or generalise.
- Complete: a stats post uses EVERY figure in the facts that belongs to the same match, period or data set (the
  account's match posts list 6-10 stats). Leave out only figures from another scope (e.g. season totals in a match
  post). Prefer the format that fits the most of the facts' figures.
- Superlatives (FIRST, YOUNGEST, FASTEST, RECORD, MOST …) only when the facts say exactly that.
- Never write the player's name, age or nationality flag yourself; put {{player}} where the format asks for the name.
  It is the only placeholder that exists. The match formats add the opponent; in any other format, write the
  opponent's real name when the sentence needs it.
- CAPS on 1-3 key words for emphasis; **bold** only the headline figure or phrase.
- Everything in {language}: translate quotes and facts that come in other languages.
- No credit/source lines, no links, no hashtags.

ACCOUNT TONE (word choice and closers; the structure comes from the formats):
{guide}

REAL POSTS FROM THE ACCOUNT (tone reference only, never reuse their facts):
{examples}

Reply with JSON: {{"format": "<format key>", "fields": {{...}}}}"""

REWRITE = """

This story was already posted. Write ANOTHER version that reads clearly different: a new angle and opening (another
format, if another one fits), other emoji and, above all, a NEW closer with another idea, not a synonym. Same facts,
same rules."""

TWEET_SEPARATOR = "---"
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_CREDIT_LINE = re.compile(r"^\s*(?:📸\s*)?(?:\[[^\]]*\]|@\w+)\s*$")
_CLOSER_MAX_WORDS = 4
_PLACEHOLDER = re.compile(r"\{\w+\}")


def apply_credit(text: str, credit: str | None) -> str:
    """Remove linhas de crédito escritas pelo LLM e põe o crédito verdadeiro no formato da conta.

    O crédito fica numa linha própria, "[Fonte]", antes do remate final (linha curta em maiúsculas) ou no fim do
    texto.

    Args:
        text: Copy gerado.
        credit: Fonte dos dados citada na notícia, ou None.
    """
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    blocks = ["\n".join(ln.rstrip() for ln in b.splitlines() if not _CREDIT_LINE.match(ln)) for b in blocks]
    blocks = [b for b in blocks if b.strip()]
    if credit:
        line = f"[{credit.strip().strip('[]')}]"
        last = blocks[-1] if blocks else ""
        # O remate é uma linha curta em maiúsculas (closer() põe-no sempre assim); uma linha curta com minúsculas
        # (ex.: a linha do valor "**4.6** Successful Dribbles per 90.") não é remate e o crédito fica depois dela.
        is_closer = (len(blocks) > 1 and "\n" not in last and len(last.split()) <= _CLOSER_MAX_WORDS
                     and last == last.upper())
        blocks.insert(len(blocks) - 1 if is_closer else len(blocks), line)
    text = "\n\n".join(blocks)
    text = re.sub(r"[ \t\u00a0\u200b]+\n", "\n", text)  # espaços (incl. invisíveis) no fim das linhas
    return re.sub(r"\n{3,}", "\n\n", text)


SUPERLATIVES = ("first", "youngest", "fastest", "record", "only", "best", "highest")


def unsupported_claims(draft: str, facts_text: str) -> list[str]:
    """Afirmações de superlativo no rascunho que não aparecem nos factos.

    "MOST <indicador>" tem de existir nos factos com o mesmo indicador (ex.: "MOST SHOTS" só se os dados disserem
    que foi o jogador com mais remates); FIRST, YOUNGEST, RECORD, etc. têm de aparecer nos factos.
    """
    text = draft.replace("*", "").lower()
    facts = facts_text.lower()
    claims = []
    for match in re.finditer(r"\bmost\s+([a-z]+(?:\s+[a-z]+)?)", text):
        words = match.group(1).split()
        if not any(f"most {' '.join(words[:n])}" in facts for n in (len(words), 1) if n <= len(words)):
            claims.append(f"MOST {match.group(1).upper()}")
    claims += [w.upper() for w in SUPERLATIVES if re.search(rf"\b{w}\b", text) and not re.search(rf"\b{w}\b", facts)]
    return list(dict.fromkeys(claims))


def numbers_in(text: str) -> set[str]:
    """Números presentes num texto, normalizados (vírgula decimal → ponto)."""
    return {n.replace(",", ".") for n in _NUMBER.findall(text)}


@dataclass
class CopyResult:
    """Copy gerado e avisos para quem vai publicar.

    Attributes:
        text: Texto final (com negrito Unicode); vazio se não foi possível montar um tweet válido.
        warnings: Problemas que não foi possível corrigir (ex.: números que não estão na notícia).
        format: Tipo de tweet escolhido.
        card: Números do cartão gráfico, tirados do próprio tweet.
    """

    text: str
    warnings: list[str] = field(default_factory=list)
    format: str = ""
    card: list[CardStat] = field(default_factory=list)


class StyleProfile:
    """Exemplos e guia de estilo lidos da pasta style/."""

    def __init__(self, examples: list[str], guide: str) -> None:
        """Cria o perfil.

        Args:
            examples: Tweets de exemplo.
            guide: Descrição do estilo em texto livre.
        """
        self.examples = examples
        self.guide = guide

    @classmethod
    def load(cls, style_dir: Path) -> StyleProfile:
        """Lê style/tweets.txt (tweets separados por linhas '---') e style/guide.md.

        Linhas começadas por '#' no tweets.txt são comentários e são ignoradas.
        """
        tweets_file = style_dir / "tweets.txt"
        guide_file = style_dir / "guide.md"
        raw = tweets_file.read_text(encoding="utf-8") if tweets_file.exists() else ""
        lines = [ln for ln in raw.splitlines() if not ln.lstrip().startswith("#")]
        examples = [block.strip() for block in "\n".join(lines).split(TWEET_SEPARATOR) if block.strip()]
        guide = guide_file.read_text(encoding="utf-8").strip() if guide_file.exists() else ""
        return cls(examples=examples, guide=guide)


class Copywriter:
    """Escreve o copy de uma história com o LLM e aplica o negrito Unicode."""

    def __init__(self, llm: LLMClient, style: StyleProfile, language: str, max_chars: int,
                 bold_style: str = "sans", followers: str = "180k") -> None:
        """Cria o redator.

        Args:
            llm: Cliente LLM.
            style: Perfil de estilo.
            language: Língua do copy.
            max_chars: Limite de caracteres (contados como no X).
            bold_style: "sans", "serif" ou "none".
            followers: Dimensão da conta (contexto para o tom).
        """
        self.llm = llm
        self.style = style
        self.language = language
        self.max_chars = max_chars
        self.bold_style = bold_style
        self.followers = followers

    def write(self, story: StoryFacts) -> CopyResult:
        """Gera o tweet de uma história.

        O LLM escolhe o tipo e preenche os campos; o código monta o tweet e valida-o (campos do tipo, números e
        superlativos que não estão nos factos, nome repetido, tamanho como no X). Com problemas, pede uma
        correção (uma vez). Se mesmo assim não houver um tweet montável, devolve texto vazio e a história
        não é enviada; problemas só de factos seguem como avisos.

        Args:
            story: Factos verificados.
        """
        facts = self.facts_payload(story)
        formats = allowed_formats(facts)
        context = self.context(story)
        system = self._system_prompt(formats)
        user = json.dumps(facts, ensure_ascii=False) + self._rewrite_request(story)
        with llm_stage("copy"):
            answer = self.llm.json(system, user, temperature=0.7)
        post, problems = self._build(answer, formats, context, facts, story)
        if problems:
            retry = (f"{user}\n\nYour previous answer:\n{json.dumps(answer, ensure_ascii=False)}\n\n"
                     "Problems to fix:\n- " + "\n- ".join(problems))
            with llm_stage("correcao"):
                answer = self.llm.json(system, retry, temperature=0.7)
            fixed, fixed_problems = self._build(answer, formats, context, facts, story)
            if fixed is not None or post is None:  # uma correção que nem se monta não substitui um tweet válido
                post, problems = fixed, fixed_problems
        if post is None:
            log.warning("Sem tweet válido para %s: %s", story.player_name, "; ".join(problems))
            return CopyResult(text="", warnings=[f"⚠️ {p}" for p in problems])
        final = render_bold_markers(apply_credit(post.text, story.credit), self.bold_style)
        return CopyResult(text=final, warnings=[f"⚠️ {p}" for p in problems], format=post.format, card=post.card)

    @staticmethod
    def _rewrite_request(story: StoryFacts) -> str:
        """Pedido de outra versão, com os copies já enviados; vazio na primeira versão de uma história.

        Se os jogadores da lista não podem seguir para o LLM (``StoryFacts.talents_for_llm``), as linhas dos copies
        com eles também não seguem: fica só o que o LLM escreveu (a frase e o remate).
        """
        if not story.previous_copies:
            return ""
        copies = story.previous_copies
        if not story.talents_for_llm:
            copies = ["\n".join(line for line in copy.splitlines() if not line.startswith("★")
                                and not any(mentions_name(line, t.name) for t in story.talents)).strip()
                      for copy in copies]
        return REWRITE + "".join(f"\n\nVERSION ALREADY POSTED:\n{copy}" for copy in copies if copy)

    def _build(self, answer: dict, formats: list[PostFormat], context: PostContext, facts: dict,
               story: StoryFacts) -> tuple[Post | None, list[str]]:
        """Monta e valida o tweet a partir da resposta do LLM.

        Returns:
            (tweet ou None se não foi possível montá-lo, problemas encontrados).
        """
        by_key = {f.key: f for f in formats}
        chosen = by_key.get(str(answer.get("format", "")))
        if not chosen:
            return None, [f'Unknown or unavailable format "{answer.get("format")}": choose one of {list(by_key)}.']
        fields = answer.get("fields") if isinstance(answer.get("fields"), dict) else {}
        try:
            post = chosen.render(fields, context)
        except FormatError as exc:
            return None, [str(exc)]
        if unfilled := sorted(set(_PLACEHOLDER.findall(post.text))):  # um tweet com "{opponent}" não pode sair
            return None, [f"Unknown placeholders: {', '.join(unfilled)}. Only {{player}} exists, and only where the "
                          "format asks: write the real names from the facts, or rephrase."]
        problems = self.problems(post.written, facts)
        if chosen.lists_all_stats and (missing := missing_stats(post.written, facts)):
            problems.append(f"Stats from the facts left out: {'; '.join(missing)}. {chosen.completeness_hint}")
        if chosen.names_player and mentions_name(post.written, context.name):
            problems.append("Do not write the player's name: use {player} once and only where the format asks.")
        final = apply_credit(post.text, story.credit)
        if repeats(post.written, final, story.previous_copies):
            problems.append("Too close to a version already posted: change the opening and write a different closer.")
        length = x_length(render_bold_markers(final, self.bold_style))
        if length > self.max_chars:
            problems.append(f"Too long ({length} > {self.max_chars}): shorten labels or drop the least important "
                            "lines.")
        return post, problems

    def problems(self, written: str, facts: dict) -> list[str]:
        """Problemas de factos no texto escrito pelo LLM: superlativos e números que não estão nos factos.

        Args:
            written: Texto escrito pelo LLM (sem o nome, a idade e o resto que o código põe).
            facts: Factos enviados ao LLM.
        """
        found = []
        facts_text = json.dumps(facts, ensure_ascii=False)
        claims = unsupported_claims(written, facts_text)
        if claims:
            found.append(f"Claims not supported by the facts: {', '.join(claims)}. Remove them; use only "
                         "superlatives that appear in the facts.")
        unsupported = sorted(numbers_in(written) - numbers_in(facts_text))
        if unsupported:
            found.append(f"Numbers not in the facts: {', '.join(unsupported)}. Remove them or the lines using them.")
        return found

    def _system_prompt(self, formats: list[PostFormat]) -> str:
        """Monta as instruções com os tipos possíveis, o guia e os exemplos."""
        examples = "\n\n".join(f"[{n}]\n{ex}" for n, ex in enumerate(self.style.examples, 1)) or "(none yet)"
        return COPY_SYSTEM.format(
            followers=self.followers, language=self.language, guide=self.style.guide or "(none)",
            examples=examples, formats="\n\n".join(f.describe() for f in formats),
        )

    @staticmethod
    def context(story: StoryFacts) -> PostContext:
        """O que o código põe no tweet: bandeira, nome, idade, posição, adversário, citações, ranking, as linhas de
        uma exibição, as de uma lista de talentos e as estatísticas lideradas."""
        return PostContext(
            name=story.full_name or story.player_name, age=story.best_age, position=story.position,
            flag=flag_emoji(story.nationality_code), opponent=story.opponent, quotes=tuple(story.quotes),
            ranking=tuple(RankEntry(e.name, flag_emoji(e.nationality_code), e.value) for e in story.ranking),
            bullets=tuple(story.bullets), exceptional=story.exceptional,
            talents=tuple(TalentRow(t.name, t.age, t.position, flag_emoji(t.nationality_code)) for t in story.talents),
            leads=tuple(story.leads), competition=story.competition, season_totals=tuple(story.season_totals),
            past_season=story.past_season, last_games=tuple(story.last_games), pronoun=story.pronoun, club=story.club,
        )

    @staticmethod
    def facts_payload(story: StoryFacts) -> dict:
        """Factos enviados ao LLM; a idade só segue como certa se foi verificada ou indicada no texto.

        Os jogadores de uma lista de talentos só seguem se a fonte o permitir (``StoryFacts.talents_for_llm``);
        o número de jogadores segue sempre (é o que escolhe o formato de lista).
        """
        if story.verified_age is not None:
            age: int | str | None = story.verified_age
        elif story.age_in_text is not None:
            age = story.age_in_text
        else:
            age = None
        return {
            "player": story.full_name or story.player_name,
            "age": age,
            "ranking": [f"{e.name} ({e.value})" if e.value else e.name for e in story.ranking],
            "ranking_metric": story.ranking_metric,
            "ranking_age_group": f"U{story.ranking_age_limit}" if story.ranking_age_limit else None,
            "ranking_size": len(story.ranking) or None,
            "position": story.position,
            "nationality": story.nationality,
            "club": story.club,
            "category": story.category,
            "opponent": story.opponent,
            "related_club": story.related_club,
            "quotes": story.quotes,
            "facts": story.facts,
            "stats": [list(p) for p in story.stats],
            "headline": story.item.title,
            "bullets": story.bullets,
            "exceptional": story.exceptional,
            "rating": story.rating,
            "talents": [f"{t.name} ({t.age}, {t.position or '?'}, {t.club or '?'})" for t in story.talents]
            if story.talents_for_llm else [],
            "talent_count": len(story.talents) or None,
            "leads": [f"{label}: {value}" for label, value in story.leads],
            "competition": story.competition if story.leads else None,  # a frase de uma liderança tem de a nomear
            "season_totals": [f"{value} {label}" for label, value in story.season_totals],
            "last_games": [f"{marks} vs {opponent}" for marks, opponent in story.last_games],
        }
