"""Envio das notificações: Telegram (produção) e consola + pasta de pré-visualização (testes)."""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .http import DEFAULT_TIMEOUT

log = logging.getLogger(__name__)

TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_TEXT_LIMIT = 4096
TELEGRAM_ALBUM_LIMIT = 10
_TOPIC_ERROR = re.compile(r"thread|topic", re.I)  # "message thread not found", "TOPIC_CLOSED", "TOPIC_DELETED"


@dataclass(frozen=True)
class Notification:
    """Uma notificação pronta a enviar.

    Attributes:
        copy: Texto pronto a publicar no X.
        details: Informação de contexto (jogador, idade, fonte, link).
        photos: Imagens já descarregadas/geradas (JPEG/PNG), pela ordem em que devem aparecer.
        slug: Nome curto para ficheiros de pré-visualização.
        topic: Assunto (ver topics.py); decide o tópico do chat.
        buttons: Linhas de botões por baixo dos detalhes (ver buttons.py).
    """

    copy: str
    details: str
    photos: list[bytes] = field(default_factory=list)
    slug: str = "story"
    topic: str | None = None
    buttons: list[list[dict[str, str]]] = field(default_factory=list)


class Notifier(ABC):
    """Interface comum dos canais de notificação."""

    @abstractmethod
    def send(self, notification: Notification) -> bool:
        """Envia a notificação; devolve True se correu bem."""

    def send_text(self, text: str, topic: str | None = None) -> bool:
        """Envia uma mensagem de texto simples (respostas a comandos); devolve True se correu bem."""
        raise NotImplementedError


class ConsoleNotifier(Notifier):
    """Escreve as notificações na consola e guarda as imagens numa pasta (modo --dry-run)."""

    def __init__(self, preview_dir: Path | None = None) -> None:
        """Cria o notificador.

        Args:
            preview_dir: Pasta onde guardar as imagens; None para não guardar.
        """
        self.preview_dir = preview_dir

    def send_text(self, text: str, topic: str | None = None) -> bool:
        """Imprime a mensagem."""
        print(text)
        return True

    def send(self, notification: Notification) -> bool:
        """Imprime a notificação e grava as imagens."""
        print("=" * 60)
        print(f"TÓPICO: {notification.topic or 'geral'}")
        print(notification.copy)
        print("-" * 60)
        print(notification.details)
        if self.preview_dir and notification.photos:
            self.preview_dir.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "-", notification.slug.lower()).strip("-") or "story"
            for index, photo in enumerate(notification.photos, 1):
                path = self.preview_dir / f"{slug}-{index}.jpg"
                path.write_bytes(photo)
                print(f"IMAGEM: {path}")
        else:
            print(f"IMAGENS: {len(notification.photos)}")
        for button in (b for row in notification.buttons for b in row):
            print(f"BOTÃO: {button['text']} → {button.get('url') or button.get('callback_data')}")
        return True


class TelegramNotifier(Notifier):
    """Envia para um chat do Telegram através de um bot.

    1 imagem → sendPhoto; várias → álbum (sendMediaGroup). O copy vai na legenda da primeira imagem
    (fácil de copiar) e os detalhes seguem numa mensagem à parte, com os botões (um álbum não os aceita). Sem imagens,
    envia só texto.
    Cada assunto vai para o seu tópico; se o tópico não existir (ou tiver sido apagado), vai para o chat geral.
    """

    def __init__(self, token: str, chat_id: str, session: requests.Session,
                 topics: dict[str, int] | None = None) -> None:
        """Cria o notificador.

        Args:
            token: Token do bot (do @BotFather).
            chat_id: Chat de destino.
            session: Sessão HTTP partilhada.
            topics: Número do tópico de cada assunto (ver topics.py).
        """
        self.topics = topics or {}
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self.session = session

    def send(self, notification: Notification) -> bool:
        """Envia imagens + copy e depois os detalhes."""
        photos, topic = notification.photos[:TELEGRAM_ALBUM_LIMIT], notification.topic
        caption = notification.copy[:TELEGRAM_CAPTION_LIMIT]
        sent = False
        if len(photos) > 1:
            sent = self._send_album(photos, caption, topic)
        if not sent and photos:
            sent = self._call("sendPhoto", {"caption": caption}, {"photo": ("photo.jpg", photos[0])}, topic)
        if not sent or len(notification.copy) > TELEGRAM_CAPTION_LIMIT:
            sent = self.send_text(notification.copy, topic)
        details = {"text": notification.details[:TELEGRAM_TEXT_LIMIT], "disable_web_page_preview": "true"}
        markup = {"reply_markup": json.dumps({"inline_keyboard": notification.buttons}, ensure_ascii=False)}
        details_ok = self._call("sendMessage", {**details, **markup} if notification.buttons else details, topic=topic)
        if not details_ok and notification.buttons:  # botões recusados: a história segue na mesma, sem eles
            details_ok = self._call("sendMessage", details, topic=topic)
        return sent and details_ok

    def send_text(self, text: str, topic: str | None = None) -> bool:
        """Envia uma mensagem de texto simples."""
        return self._call("sendMessage", {"text": text[:TELEGRAM_TEXT_LIMIT]}, topic=topic)

    def create_topic(self, name: str) -> int:
        """Cria um tópico no chat e devolve o seu número.

        Raises:
            RuntimeError: se o Telegram recusar (ex.: tópicos desligados no @BotFather).
        """
        response = self._post("createForumTopic", {"name": name})
        if not response.ok:
            raise RuntimeError(f"O Telegram não criou o tópico {name}: {response.text[:300]}")
        return int(response.json()["result"]["message_thread_id"])

    def _send_album(self, photos: list[bytes], caption: str, topic: str | None = None) -> bool:
        """Envia várias imagens como álbum, com a legenda na primeira."""
        media = [{"type": "photo", "media": f"attach://p{i}", **({"caption": caption} if i == 0 else {})}
                 for i in range(len(photos))]
        files = {f"p{i}": (f"p{i}.jpg", data) for i, data in enumerate(photos)}
        return self._call("sendMediaGroup", {"media": json.dumps(media, ensure_ascii=False)}, files, topic)

    def _post(self, method: str, data: dict, files: dict | None = None) -> requests.Response:
        """Pedido à Bot API para o chat configurado."""
        return self.session.post(f"{self.base}/{method}", data={"chat_id": self.chat_id, **data}, files=files,
                                 timeout=DEFAULT_TIMEOUT * 3)

    def _call(self, method: str, data: dict, files: dict | None = None, topic: str | None = None) -> bool:
        """Chama um método de envio da Bot API, no tópico do assunto; sem tópico válido, no chat geral."""
        thread = self.topics.get(topic or "")
        try:
            response = self._post(method, {**data, "message_thread_id": thread} if thread else data, files)
            if thread and response.status_code == 400 and _TOPIC_ERROR.search(response.text):
                log.warning("Tópico %s indisponível (%s): segue para o chat geral", topic, response.text[:200])
                response = self._post(method, data, files)
        except requests.RequestException as exc:
            log.warning("Telegram %s falhou: %s", method, exc)
            return False
        if not response.ok:
            log.warning("Telegram %s devolveu %s: %s", method, response.status_code, response.text[:300])
        return response.ok
