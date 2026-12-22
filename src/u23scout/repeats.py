"""Notícias repetidas em dias seguidos: a mesma novidade sobre o mesmo jogador, contada por outro jornal.

Dois jornais escrevem a mesma notícia com títulos, línguas e números diferentes, por isso quem compara é o LLM, e só
quando o mesmo jogador já teve uma notícia enviada nos últimos dias. As histórias do FotMob (exibições, líderes,
números da época, listas) têm regras próprias e não passam por aqui.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timedelta

from .analyst import StoryFacts
from .llm import LLMClient, LLMResponseError, llm_stage
from .players import fold
from .state import same_story, story_key

log = logging.getLogger(__name__)

META_KEY = "sent_news"
_MAX_FACTS = 5
_MAX_TEXT_CHARS = 200

REPEAT_SYSTEM = """You stop an X account about young footballers from posting the same news twice. You get a NEW story
and the stories about the same player that the account ALREADY POSTED in the last few days. They come from different
outlets, often in different words or languages.
Compare what happened, never the wording: the event, when it happened, the clubs, opponent, competition and figures.
It is a REPEAT when its main news is something an already posted story reported, even with another headline or angle,
rounded or converted figures, more background or detail, or quotes and reactions about that same event. Outlets often
publish the same news a day or more later: a later date alone does not make it new.
It is NOT a repeat when something new happened: a new or improved bid, another club involved, a next step (interest,
bid, agreement, signing; injury, diagnosis, return), another record or award, another match, another call-up. It is also
not a repeat when the posted stories are about a different person with a similar name.
If the information is not enough to tell, it is not a repeat.
Reply with JSON: {"repeat": bool, "of": int|null, "reason": str}
"of" is the number of the posted story it repeats; "reason" is one short sentence in English."""

_UNDECOMPOSED = str.maketrans({"ı": "i", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ß": "ss", "æ": "ae",
                               "œ": "oe"})  # letras que a normalização Unicode não separa do sinal


def same_player(names: Iterable[str], others: Iterable[str]) -> bool:
    """Indica se os nomes podem ser do mesmo jogador (quem decide nos casos ambíguos é o LLM).

    Basta um par compatível: o mesmo apelido com nomes próprios compatíveis (ver state.same_story) ou um nome contido
    no outro ("Endrick" / "Endrick Felipe").
    """
    day = datetime.min  # só interessa o nome: a mesma data nas duas chaves
    others = [o.lower().translate(_UNDECOMPOSED) for o in others]
    for name in (n.lower().translate(_UNDECOMPOSED) for n in names):
        words = _words(name)
        for other in others:
            other_words = _words(other)
            if not words or not other_words:
                continue
            if words <= other_words or other_words <= words:
                return True
            if same_story(story_key(name, day), story_key(other, day)):
                return True
    return False


def _words(name: str) -> set[str]:
    """Palavras do nome, sem acentos nem pontuação."""
    return set(re.findall(r"[a-z0-9]+", fold(name)))


class NewsRepeatGuard:
    """Memória das notícias enviadas nos últimos dias e comparação das novas com elas."""

    def __init__(self, llm: LLMClient, meta: dict, days: int) -> None:
        """Cria a verificação.

        Args:
            llm: Cliente LLM.
            meta: Estado persistente (SeenStore.meta); as notícias enviadas ficam em meta["sent_news"].
            days: Dias em que a mesma notícia não volta a sair (0 = desligado).
        """
        self.llm = llm
        self.meta = meta
        self.window = timedelta(days=max(days, 0))

    def is_repeat(self, story: StoryFacts, now: datetime) -> bool:
        """Indica se a notícia repete outra já enviada sobre o mesmo jogador dentro da janela.

        Sem notícias anteriores do jogador não há chamada ao LLM. Se a resposta não servir, a notícia segue; uma falha
        da API (quota, chave, rede) continua a interromper a execução, como nas outras chamadas.

        Raises:
            LLMError: se a API falhar.
        """
        earlier = [e for e in self._recent(now) if same_player(_names(story), e["names"])]
        if not earlier:
            return False
        try:
            with llm_stage("repetidas"):
                answer = self.llm.json(REPEAT_SYSTEM, self._question(story, earlier))
        except LLMResponseError as exc:
            log.warning("Comparação com as notícias já enviadas falhou (%s): %s segue", exc, story.player_name)
            return False
        if not isinstance(answer, dict) or answer.get("repeat") is not True:
            return False
        number = answer.get("of")
        known = earlier[number - 1] if type(number) is int and 1 <= number <= len(earlier) else earlier[-1]
        log.info("Rejeitado %s (%s): repete a notícia enviada em %s, «%s» (%s) — %s", story.player_name,
                 story.item.source, known["sent"][:10], known["title"][:90], answer.get("reason") or "sem motivo",
                 story.item.title[:90])
        return True

    def register(self, story: StoryFacts, now: datetime) -> None:
        """Guarda uma notícia acabada de enviar e apaga as que saíram da janela."""
        if self.window:
            self.meta[META_KEY] = [*self._recent(now), {"sent": now.isoformat(), "names": _names(story),
                                                        **_summary(story)}]

    def _recent(self, now: datetime) -> list[dict]:
        """Notícias enviadas dentro da janela, da mais antiga para a mais recente."""
        cutoff = now - self.window
        return [e for e in self.meta.get(META_KEY, []) if self.window and datetime.fromisoformat(e["sent"]) >= cutoff]

    @staticmethod
    def _question(story: StoryFacts, earlier: list[dict]) -> str:
        """Pedido ao LLM: a notícia nova e as já enviadas, numeradas."""
        new = json.dumps({"player": story.player_name, **_summary(story)}, ensure_ascii=False)
        posted = [f"{n}. " + json.dumps({"posted_on": e["sent"][:10], "player": e["names"][0],
                                         **{k: v for k, v in e.items() if k not in ("sent", "names")}},
                                        ensure_ascii=False) for n, e in enumerate(earlier, start=1)]
        return f"NEW STORY:\n{new}\n\nALREADY POSTED:\n" + "\n".join(posted)


def _names(story: StoryFacts) -> list[str]:
    """Nomes conhecidos do jogador: o mais usado e o completo."""
    return list(dict.fromkeys(n for n in (story.player_name, story.full_name) if n))


def _summary(story: StoryFacts) -> dict:
    """O que é preciso para comparar a notícia com outras, sem campos vazios."""
    data = {
        "title": story.item.title[:_MAX_TEXT_CHARS],
        "category": story.category,
        "event_date": story.event_date.isoformat() if story.event_date else None,
        "club": story.club,
        "related_club": story.related_club,
        "opponent": story.opponent,
        "competition": story.competition,
        "facts": [f[:_MAX_TEXT_CHARS] for f in story.facts[:_MAX_FACTS]],
    }
    return {key: value for key, value in data.items() if value}
