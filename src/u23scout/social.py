"""Publicações de redes sociais como fontes de notícias: Reddit (API oficial) e Bluesky (API pública).

Cada publicação vira um NewsItem com o texto completo em `body` (é ele a notícia) e, quando partilha um artigo,
o link desse artigo em `article_url` para ser lido como os restantes. Daí para a frente o percurso é o mesmo
das notícias: triagem, extração, idade, copy e envio.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlparse

import requests

from .http import DEFAULT_TIMEOUT
from .sources import NewsItem, Source, make_uid

log = logging.getLogger(__name__)

TITLE_CHARS = 200
SUMMARY_CHARS = 600

# Páginas que não se leem sem JavaScript ou que não são artigos: a publicação já traz o texto que interessa.
UNREADABLE_HOSTS = ("x.com", "twitter.com", "instagram.com", "tiktok.com", "youtube.com", "youtu.be",
                    "reddit.com", "redd.it", "bsky.app", "t.me")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")


def readable_article(url: str | None) -> str | None:
    """Devolve o link se for uma página de artigo que vale a pena ler; None para redes sociais, vídeos e imagens.

    Args:
        url: Link partilhado na publicação.
    """
    if not url or not url.startswith(("http://", "https://")):
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":")[0]
    if any(host == h or host.endswith("." + h) for h in UNREADABLE_HOSTS):
        return None
    if parsed.path.lower().endswith(IMAGE_EXTENSIONS):
        return None
    return url


def _title(text: str) -> str:
    """Primeira linha não vazia do texto, cortada a TITLE_CHARS (serve de título na triagem)."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first if len(first) <= TITLE_CHARS else first[: TITLE_CHARS - 1].rstrip() + "…"


# ---------------------------------------------------------------- Reddit

class RedditAuth:
    """Token de aplicação do Reddit (OAuth "client credentials": só leitura, sem conta de utilizador).

    O mesmo token serve todas as fontes do Reddit de uma execução e é renovado quando expira.
    """

    TOKEN_URL = "https://www.reddit.com/api/v1/access_token"

    def __init__(self, client_id: str, client_secret: str, user_agent: str,
                 clock: Callable[[], float] = time.monotonic) -> None:
        """Cria o autenticador.

        Args:
            client_id: Identificador da app (reddit.com/prefs/apps).
            client_secret: Segredo da app.
            user_agent: User-Agent descritivo, exigido pelas regras da API do Reddit.
            clock: Relógio monotónico (substituível nos testes).
        """
        self.client_id = client_id
        self.client_secret = client_secret
        self.user_agent = user_agent
        self.clock = clock
        self._token: str | None = None
        self._expires = 0.0

    def headers(self, session: requests.Session) -> dict[str, str]:
        """Cabeçalhos de um pedido autenticado (pede um token novo se for preciso).

        Raises:
            requests.RequestException: se o Reddit recusar as credenciais ou falhar.
        """
        if not self._token or self.clock() >= self._expires:
            response = session.post(self.TOKEN_URL, auth=(self.client_id, self.client_secret),
                                    data={"grant_type": "client_credentials"},
                                    headers={"User-Agent": self.user_agent}, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if "access_token" not in data:
                raise requests.HTTPError(f"Reddit recusou as credenciais: {data.get('error', data)}")
            self._token = data["access_token"]
            self._expires = self.clock() + float(data.get("expires_in", 3600)) - 60
        return {"Authorization": f"bearer {self._token}", "User-Agent": self.user_agent}


class RedditSource(Source):
    """Publicações recentes de um subreddit, ou de uma pesquisa dentro dele."""

    API = "https://oauth.reddit.com"

    def __init__(self, auth: RedditAuth, subreddit: str, query: str | None = None, limit: int = 100) -> None:
        """Cria a fonte.

        Args:
            auth: Autenticação partilhada.
            subreddit: Nome do subreddit, sem "r/".
            query: Pesquisa dentro do subreddit (None = as publicações mais recentes).
            limit: Máximo de publicações por pedido (a API aceita até 100).
        """
        self.auth = auth
        self.subreddit = subreddit
        self.query = query
        self.limit = limit
        self.name = f"Reddit r/{subreddit}" + (f" ({query})" if query else "")

    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Vai buscar as publicações. Nunca lança exceção."""
        if self.query:
            path = f"/r/{self.subreddit}/search"
            params = {"q": self.query, "restrict_sr": 1, "sort": "new", "t": "day"}
        else:
            path, params = f"/r/{self.subreddit}/new", {}
        try:
            response = session.get(self.API + path, params={**params, "limit": self.limit, "raw_json": 1},
                                    headers=self.auth.headers(session), timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
            children = response.json().get("data", {}).get("children", [])
        except (requests.RequestException, ValueError) as exc:
            log.warning("%s falhou: %s", self.name, exc)
            return []
        return [item for child in children if (item := self.parse(child.get("data", {})))]

    def parse(self, post: dict) -> NewsItem | None:
        """Converte uma publicação da API num NewsItem (None para removidas, fixadas ou +18)."""
        title = (post.get("title") or "").strip()
        permalink = post.get("permalink")
        if not title or not permalink or post.get("over_18") or post.get("stickied") \
                or post.get("removed_by_category"):
            return None
        selftext = (post.get("selftext") or "").strip()
        url = post.get("url_overridden_by_dest") or post.get("url")
        created = post.get("created_utc")
        link = "https://www.reddit.com" + permalink
        return NewsItem(
            uid=make_uid(link), title=title[:TITLE_CHARS], link=link, summary=selftext[:SUMMARY_CHARS],
            source=f"Reddit r/{post.get('subreddit') or self.subreddit}",
            published=datetime.fromtimestamp(float(created), tz=UTC) if created else None,
            body="\n\n".join(t for t in (title, selftext) if t),
            article_url=None if post.get("is_self") else readable_article(url),
            image_url=self._image(post, url),
        )

    @staticmethod
    def _image(post: dict, url: str | None) -> str | None:
        """Imagem da publicação: o próprio link se for uma imagem, senão a pré-visualização do Reddit."""
        if url and urlparse(url).path.lower().endswith(IMAGE_EXTENSIONS):
            return url
        images = (post.get("preview") or {}).get("images") or []
        return (images[0].get("source") or {}).get("url") if images else None


# ---------------------------------------------------------------- Bluesky

class BlueskySource(Source):
    """Publicações do Bluesky: uma pesquisa (q) ou as publicações de uma conta (actor). Sem conta nem chave."""

    API = "https://api.bsky.app/xrpc"

    def __init__(self, query: str | None = None, actor: str | None = None, language: str | None = None,
                 limit: int = 50, credit: str | None = None) -> None:
        """Cria a fonte (indica query ou actor).

        Args:
            query: Termos de pesquisa.
            actor: Conta a seguir (ex.: "jornalista.bsky.social").
            language: Só publicações nesta língua (pesquisa), ex. "en".
            limit: Máximo de publicações por pedido (a API aceita até 100).
            credit: Nome a creditar nos dados das publicações próprias da conta (só com actor: a conta é da empresa
                que produz os dados). As que ela republica são de outros e não levam este crédito.
        """
        if bool(query) == bool(actor):
            raise ValueError("BlueskySource precisa de query ou de actor (só um)")
        self.query = query
        self.actor = actor
        self.language = language
        self.limit = limit
        self.credit = credit
        self.name = f"Bluesky ({query})" if query else f"Bluesky @{actor}"

    def fetch(self, session: requests.Session) -> list[NewsItem]:
        """Vai buscar as publicações. Nunca lança exceção."""
        if self.query:
            method = "app.bsky.feed.searchPosts"
            params = {"q": self.query, "sort": "latest", "limit": self.limit}
            if self.language:
                params["lang"] = self.language
        else:
            method = "app.bsky.feed.getAuthorFeed"
            params = {"actor": self.actor, "limit": self.limit, "filter": "posts_no_replies"}
        try:
            response = session.get(f"{self.API}/{method}", params=params, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            log.warning("%s falhou: %s", self.name, exc)
            return []
        posts = data.get("posts") if self.query else [entry.get("post", {}) for entry in data.get("feed", [])]
        return [self._credited(item) for post in posts or [] if (item := self.parse(post))]

    def _credited(self, item: NewsItem) -> NewsItem:
        """Junta o crédito da conta às publicações dela."""
        own = self.credit and item.source == f"Bluesky @{self.actor}"
        return replace(item, credit=self.credit) if own else item

    @staticmethod
    def parse(post: dict) -> NewsItem | None:
        """Converte uma publicação (post view da API) num NewsItem; None se não tiver texto."""
        record = post.get("record") or {}
        text = (record.get("text") or "").strip()
        handle = (post.get("author") or {}).get("handle")
        uri = post.get("uri") or ""
        if not text or not handle or not uri:
            return None
        link = f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}"
        embed = post.get("embed") or {}
        media = embed.get("media") or embed  # recordWithMedia guarda as imagens/links em "media"
        external = media.get("external") or {}
        images = media.get("images") or []
        shared = external.get("uri") or BlueskySource._first_link(record)
        body = "\n\n".join(t for t in (text, external.get("title"), external.get("description")) if t)
        return NewsItem(
            uid=make_uid(link), title=_title(text), link=link, summary=text[:SUMMARY_CHARS],
            source=f"Bluesky @{handle}", published=BlueskySource._date(record.get("createdAt")),
            body=body, article_url=readable_article(shared),
            image_url=images[0].get("fullsize") if images else external.get("thumb"),
        )

    @staticmethod
    def _first_link(record: dict) -> str | None:
        """Primeiro link do texto (o texto mostra-o encurtado; o endereço completo vem nas "facets")."""
        for facet in record.get("facets") or []:
            for feature in facet.get("features") or []:
                if feature.get("uri"):
                    return feature["uri"]
        return None

    @staticmethod
    def _date(value: str | None) -> datetime | None:
        """Converte a data ISO do Bluesky em UTC; None se faltar ou for inválida."""
        try:
            parsed = datetime.fromisoformat(value) if value else None
        except ValueError:
            return None
        return parsed.astimezone(UTC) if parsed and parsed.tzinfo else (parsed.replace(tzinfo=UTC) if parsed else None)
