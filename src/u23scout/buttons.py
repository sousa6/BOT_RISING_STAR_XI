"""Botões por baixo de cada história no Telegram: «Publicar no X», «Outra versão» e «Não interessa».

O primeiro é uma ligação. Os outros dois devolvem um texto curto (callback_data, no máximo 64 bytes) ao Cloudflare
Worker (deploy/telegram-worker), que acorda o workflow certo:

- "version:<id>" e "reject:<id>" → buttons.yml, com uma história guardada em state/posts.json;
- "performance:<jogador>", "season:<jogador>" e "last4games:<jogador>" → o workflow do comando: estas
  respostas não ficam guardadas.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from .analyst import StoryFacts
from .performances import parse_uid
from .poststore import PostStore

VERSION, REJECT = "version", "reject"
X_INTENT = "https://x.com/intent/post?text="
# Comando e jogador de uma resposta: ver seasonstats.season_uid e lastgames.last_games_story
_COMMAND_UID = re.compile(r"(season|last\dgames)-\d+-(\d+)-")
MAX_URL = 8000  # o Telegram aceitou ligações até este tamanho; um copy normal dá cerca de 800

Button = dict[str, str]
Keyboard = list[list[Button]]


def share_button(copy: str) -> Button | None:
    """Botão que abre o X com o copy já escrito, ou None se a ligação ficar grande demais."""
    url = X_INTENT + quote(copy, safe="")
    return {"text": "Publicar no X", "url": url} if len(url) <= MAX_URL else None


def version_button(data: str) -> Button:
    """Botão «Outra versão»."""
    return {"text": "Outra versão", "callback_data": data}


class PostButtons:
    """Botões de uma história. Só «Publicar no X»; as subclasses juntam os que precisam de um workflow."""

    def keyboard(self, story: StoryFacts, copy: str, topic: str | None) -> Keyboard:
        """Linhas de botões da mensagem (pode ser vazia).

        Args:
            story: História, antes de lhe serem juntos os avisos do copy.
            copy: Copy final.
            topic: Assunto para onde a história segue.
        """
        share = share_button(copy)
        return [row for row in ([share] if share else [], self.actions(story, copy, topic)) if row]

    def actions(self, story: StoryFacts, copy: str, topic: str | None) -> list[Button]:
        """Botões que acordam um workflow."""
        return []


class KnownPostButtons(PostButtons):
    """Botões de outra versão de uma história já guardada: continuam a apontar para o mesmo id."""

    def __init__(self, post_id: str) -> None:
        """Cria os botões.

        Args:
            post_id: Id da história em state/posts.json.
        """
        self.post_id = post_id

    def actions(self, story: StoryFacts, copy: str, topic: str | None) -> list[Button]:
        """«Outra versão» e «Não interessa»."""
        return [version_button(f"{VERSION}:{self.post_id}"),
                {"text": "Não interessa", "callback_data": f"{REJECT}:{self.post_id}"}]


class NewPostButtons(PostButtons):
    """Botões das execuções automáticas: guardam a história antes de ela ser enviada."""

    def __init__(self, posts: PostStore) -> None:
        """Cria os botões.

        Args:
            posts: Registo das histórias enviadas.
        """
        self.posts = posts

    def actions(self, story: StoryFacts, copy: str, topic: str | None) -> list[Button]:
        """Guarda a história e devolve os botões com o seu id."""
        return KnownPostButtons(self.posts.add(story, copy, topic)).actions(story, copy, topic)


class CommandButtons(PostButtons):
    """Botões das respostas aos comandos do chat: sem «Não interessa», porque o jogador foi pedido."""

    def actions(self, story: StoryFacts, copy: str, topic: str | None) -> list[Button]:
        """«Outra versão» repete o comando com o id do jogador no FotMob."""
        uid = story.item.uid
        if ids := parse_uid(uid):
            return [version_button(f"performance:{ids[1]}")]
        command = _COMMAND_UID.match(uid)
        return [version_button(f"{command[1]}:{command[2]}")] if command else []
