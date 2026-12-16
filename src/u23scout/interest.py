"""Interesse internacional de uma notícia: escala usada pelo LLM e limiar que rejeita as de interesse só local.

A escala entra nas chamadas que já existem (triagem pelos títulos e extração), com o mesmo significado nas duas.
É independente da relevância ("newsworthiness"), que mede o feito e recebe bónus das competições prioritárias: uma
estreia é notícia, mas num clube amador não interessa a quem segue os melhores jovens do mundo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

INTEREST_SCALE = """Interest scale (1-10): how much the story matters to an INTERNATIONAL audience that follows the
world's best young footballers, as opposed to the supporters of one local club. Judge it from what you know about
football: the level of the clubs and competition in the story, and the profile of the player.
9-10: a young player already famous worldwide, or a key story at one of the biggest clubs or competitions;
7-8: first-team player, signing or target of a club followed abroad; a youth international who stood out in, or just
won, a major youth tournament; a standout in a continental youth competition; a ranking or study of young players
across several top leagues;
5-6: any youth international or youth-tournament story; an academy player of a club well known outside its country;
a first-team regular in a professional top division;
3-4: lower professional divisions or clubs hardly known abroad, with nothing that points higher (no national youth
team, no bigger club involved);
1-2: amateur, semi-professional, regional or grassroots football, and stories of purely local interest.
The highest level that is really part of the news counts: a lower-division player wanted by a big club scores by the
big club, and real news about a youth international scores at least 5 wherever he plays. A club only mentioned in
passing (a former club, the club he supports, a nostalgic comment) does not count. Routine interviews and
human-interest pieces score 2 points below real news about the same player. The language and country of the outlet
never change the score."""


def to_int(value: object) -> int | None:
    """Número inteiro de um campo do LLM (7, 7.0, "7" ou "7/10"), ou None se não for um número."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    match = re.match(r"\s*(\d+)", value) if isinstance(value, str) else None
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class InterestFilter:
    """Rejeita as notícias abaixo do interesse internacional mínimo.

    Attributes:
        min_interest: Interesse mínimo (1-10) para seguir; 0 desliga o filtro.
    """

    min_interest: int = 0

    def rejection(self, interest: object, reason: object = None) -> str | None:
        """Motivo para rejeitar a notícia, ou None se segue.

        Sem um interesse legível na resposta do LLM a notícia segue: uma falha do modelo não a faz perder.

        Args:
            interest: Interesse (1-10) tal como veio do LLM.
            reason: Justificação do LLM, para o log.
        """
        score = to_int(interest)
        if score is None or score >= self.min_interest:
            return None
        why = str(reason or "").strip()
        return f"interesse internacional {score} < {self.min_interest}" + (f" ({why})" if why else "")
