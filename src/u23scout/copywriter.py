"""Geração do copy para o X, imitando o estilo dos tweets de exemplo."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .analyst import StoryFacts
from .llm import LLMClient
from .textstyle import bold_age_bracket, render_bold_markers, x_length

COPY_SYSTEM = """You write posts for a football X account with {followers} followers about young players.
Write ONE post in {language}, at most {max_chars} characters, in EXACTLY the style of the example posts:
same structure, line breaks, emoji usage, capitalisation, bullets, credit line and closer.

STYLE GUIDE:
{guide}

EXAMPLE POSTS (style reference only, never reuse their facts). **text** marks bold:
{examples}

HARD RULES:
- Every number, score line, bullet, ranking line and result line must come from the facts. With few facts, write a
  SHORTER post: never fill a template with placeholders or generic items (e.g. "vs Team").
- Everything in {language}: translate quotes and facts that come in other languages.
- Bold (**...**) ONLY the player's name and at most one headline figure or phrase. Never bold whole sentences or quotes.
- Name format: **NAME IN CAPS (age)** or **NAME IN CAPS (age, POSITION)** when the position is known: the bracket
  is bold too. If "age" is null, no bracket.
- Mention the player only once by name.
- Flag emoji only for the given "nationality"; if it is null, start with the topic emoji alone.
- Do NOT write any credit/source line (no [..], no 📸, no @handles): it is added automatically.
- Closer: one word/short phrase in CAPS + one emoji, in the spirit of the examples; skip it for minor news.
- No links, no hashtags.
Reply with JSON: {{"copy": "<post>"}}"""

TWEET_SEPARATOR = "---"
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_CREDIT_LINE = re.compile(r"^\s*(?:📸\s*)?(?:\[[^\]]*\]|@\w+)\s*$")
_CLOSER_MAX_WORDS = 4


def apply_credit(text: str, credit: str | None) -> str:
    """Remove linhas de crédito escritas pelo LLM e põe o crédito verdadeiro no formato da conta.

    O crédito fica numa linha própria, "[Fonte]", antes do remate final (linha curta) ou no fim do texto.

    Args:
        text: Copy gerado.
        credit: Fonte dos dados citada na notícia, ou None.
    """
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    blocks = ["\n".join(ln.rstrip() for ln in b.splitlines() if not _CREDIT_LINE.match(ln)) for b in blocks]
    blocks = [b for b in blocks if b.strip()]
    if credit:
        line = f"[{credit.strip().strip('[]')}]"
        is_closer = len(blocks) > 1 and "\n" not in blocks[-1] and len(blocks[-1].split()) <= _CLOSER_MAX_WORDS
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
        text: Texto final (com negrito Unicode).
        warnings: Problemas que não foi possível corrigir (ex.: números que não estão na notícia).
    """

    text: str
    warnings: list[str] = field(default_factory=list)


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
        """Gera o copy para uma história.

        Valida o rascunho e, se houver problemas, pede uma correção (no máximo uma vez):
        tamanho acima do limite (contado como no X) ou números que não estão nos factos.

        Args:
            story: Factos verificados.

        Returns:
            Copy final e avisos que tenham ficado por resolver.
        """
        system = self._system_prompt()
        payload = self.facts_payload(story)
        user = json.dumps(payload, ensure_ascii=False)
        draft = bold_age_bracket(self._ask(system, user), payload.get("age"))
        problems = self.problems(draft, payload)
        if problems:
            draft = bold_age_bracket(self._ask(system, user + "\n\nFix your previous draft:\n" + draft
                                               + "\n\nProblems:\n- " + "\n- ".join(problems)), payload.get("age"))
            problems = self.problems(draft, payload)
        warnings = [f"⚠️ {p}" for p in problems]
        final = apply_credit(render_bold_markers(draft, self.bold_style), story.credit)
        return CopyResult(text=final, warnings=warnings)

    def problems(self, draft: str, payload: dict) -> list[str]:
        """Lista os problemas verificáveis de um rascunho.

        Args:
            draft: Rascunho com marcadores **.
            payload: Factos enviados ao LLM.
        """
        found = []
        length = x_length(render_bold_markers(draft, self.bold_style))
        if length > self.max_chars:
            found.append(f"Too long ({length} > {self.max_chars}): drop the least important lines.")
        facts_text = json.dumps(payload, ensure_ascii=False)
        claims = unsupported_claims(draft, facts_text)
        if claims:
            found.append(f"Claims not supported by the facts: {', '.join(claims)}. Remove them; use only "
                         "superlatives that appear in the facts.")
        unsupported = sorted(numbers_in(draft) - numbers_in(facts_text))
        if unsupported:
            found.append(f"Numbers not in the facts: {', '.join(unsupported)}. Remove them or the lines using them.")
        return found

    def _ask(self, system: str, user: str) -> str:
        """Pede o copy ao LLM."""
        return str(self.llm.json(system, user, temperature=0.7).get("copy", "")).strip()

    def _system_prompt(self) -> str:
        """Monta as instruções com o guia e os exemplos."""
        examples = "\n\n".join(f"[{n}]\n{ex}" for n, ex in enumerate(self.style.examples, 1)) or "(none yet)"
        return COPY_SYSTEM.format(
            followers=self.followers, language=self.language, max_chars=self.max_chars,
            guide=self.style.guide or "(none)", examples=examples,
        )

    @staticmethod
    def facts_payload(story: StoryFacts) -> dict:
        """Factos enviados ao LLM; a idade só segue como certa se foi verificada ou indicada no texto."""
        if story.verified_age is not None:
            age: int | str | None = story.verified_age
        elif story.age_in_text is not None:
            age = story.age_in_text
        else:
            age = None
        return {
            "player": story.full_name or story.player_name,
            "age": age,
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
        }
