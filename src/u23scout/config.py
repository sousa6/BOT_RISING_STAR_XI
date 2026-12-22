"""Carregamento da configuração (config.yaml) e dos segredos (variáveis de ambiente)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .flex import FlexConfig


@dataclass(frozen=True)
class FeedConfig:
    """Um feed RSS configurado.

    Attributes:
        name: Nome legível da fonte (aparece na notificação).
        url: URL do feed RSS/Atom.
    """

    name: str
    url: str


@dataclass(frozen=True)
class MatchStatsConfig:
    """Configuração das estatísticas de jogos (secção match_stats do config.yaml).

    Attributes:
        provider: "fotmob" (nota, idade e estatísticas do FotMob; sem chave) ou "api-football".
        fotmob_leagues: Ligas do FotMob acompanhadas (id, nome).
        exceptional_rating: Nota FotMob a partir da qual a exibição é excecional (frase de abertura no post).
        max_matches_per_run: Páginas de jogos do FotMob lidas por execução.
        fotmob_interval_seconds: Segundos entre pedidos ao FotMob.
        rating_print: Tirar o print da nota FotMob (precisa do Playwright).
        always_post_rating: Nota a partir da qual a exibição sai sempre, seja qual for a relevância.
        max_notifications_per_run: Exibições enviadas por execução (à parte do limite geral).
    """

    enabled: bool = False
    provider: str = "fotmob"
    daily_request_limit: int = 90
    check_after_minutes: int = 115
    max_attempts: int = 4
    min_minutes: int = 30
    min_rating: float = 7.5
    exceptional_rating: float = 9.0
    min_leads: int = 2
    min_score: int = 7
    min_request_interval_seconds: float = 6.5
    max_matches_per_run: int = 15
    fotmob_interval_seconds: float = 2.0
    rating_print: bool = True
    always_post_rating: float | None = 8.0
    max_notifications_per_run: int = 25
    competitions: tuple[tuple[str, str | None], ...] = ()
    fotmob_leagues: tuple[tuple[int, str], ...] = ()

    @classmethod
    def from_dict(cls, raw: dict | None) -> MatchStatsConfig:
        """Cria a configuração a partir do YAML (secção ausente = desligado)."""
        raw = raw or {}
        comps = tuple((str(c["name"]), c.get("country")) for c in raw.get("competitions", []))
        leagues = tuple((int(c["id"]), str(c.get("name", ""))) for c in raw.get("fotmob_leagues", []))
        known = {k: raw[k] for k in ("enabled", "provider", "daily_request_limit", "check_after_minutes",
                                     "max_attempts", "min_minutes", "min_rating", "exceptional_rating", "min_leads",
                                     "min_score", "min_request_interval_seconds", "max_matches_per_run",
                                     "fotmob_interval_seconds", "rating_print", "always_post_rating",
                                     "max_notifications_per_run") if k in raw}
        return cls(competitions=comps, fotmob_leagues=leagues, **known)


@dataclass(frozen=True)
class TalentsConfig:
    """Listas de talentos sub-23 (secção talents do config.yaml); ver talents.TalentSettings."""

    enabled: bool = False
    source: str = "transfermarkt"
    leagues: tuple[int, ...] = ()
    post_hour_utc: int = 11
    min_players: int = 5
    max_players: int = 10
    min_market_value: int = 2_000_000
    repeat_after_days: int = 45
    squads_per_run: int = 3
    refresh_days: int = 7
    ranking_pages: int = 8
    max_subject_checks: int = 3
    subjects: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict | None) -> TalentsConfig:
        """Cria a configuração a partir do YAML (secção ausente = desligado)."""
        raw = raw or {}
        known = {k: raw[k] for k in ("enabled", "source", "post_hour_utc", "min_players", "max_players",
                                     "min_market_value", "repeat_after_days", "squads_per_run", "refresh_days",
                                     "ranking_pages", "max_subject_checks") if k in raw}
        if known.get("source", "transfermarkt") not in ("transfermarkt", "fotmob"):
            raise ValueError(f'talents.source deve ser "transfermarkt" ou "fotmob", não {known["source"]!r}')
        return cls(leagues=tuple(int(x) for x in raw.get("leagues") or []),
                   subjects=tuple(str(x) for x in raw.get("subjects") or []), **known)


@dataclass(frozen=True)
class StatLeadersConfig:
    """Líderes de estatísticas das ligas (secção stat_leaders do config.yaml); ver statleaders.StatLeaderSettings."""

    enabled: bool = False
    leagues: tuple[int, ...] = ()
    league_names: tuple[tuple[int, str], ...] = ()
    excluded_stats: tuple[str, ...] = ()
    headline_stats: tuple[str, ...] = ()
    refresh_hours: int = 12
    leagues_per_run: int = 3
    squads_per_run: int = 6
    age_cache_days: int = 7
    min_minutes_rate_stats: int = 450
    players_per_run: int = 10

    @classmethod
    def from_dict(cls, raw: dict | None) -> StatLeadersConfig:
        """Cria a configuração a partir do YAML (secção ausente = desligado)."""
        raw = raw or {}
        known = {k: raw[k] for k in ("enabled", "refresh_hours", "leagues_per_run", "squads_per_run",
                                     "age_cache_days", "min_minutes_rate_stats", "players_per_run") if k in raw}
        entries = [x if isinstance(x, dict) else {"id": x} for x in raw.get("leagues") or []]
        return cls(leagues=tuple(int(e["id"]) for e in entries),
                   league_names=tuple((int(e["id"]), str(e["name"])) for e in entries if e.get("name")),
                   excluded_stats=tuple(str(x) for x in raw.get("excluded_stats") or []),
                   headline_stats=tuple(str(x) for x in raw.get("headline_stats") or []), **known)


@dataclass(frozen=True)
class SeasonStatsConfig:
    """Números da época sub-23 (secção season_stats do config.yaml); ver seasonstats.SeasonStatsSettings."""

    enabled: bool = False
    leagues: tuple[int, ...] = ()
    options: tuple[tuple[str, int], ...] = ()

    @classmethod
    def from_dict(cls, raw: dict | None) -> SeasonStatsConfig:
        """Cria a configuração a partir do YAML (secção ausente = desligado)."""
        raw = raw or {}
        names = ("min_contributions", "max_minutes_per_contribution", "step", "posts_per_day", "post_hour_utc",
                 "refresh_hours", "leagues_per_run", "players_per_run")
        return cls(enabled=bool(raw.get("enabled", False)), leagues=tuple(int(x) for x in raw.get("leagues") or []),
                   options=tuple((k, int(raw[k])) for k in names if k in raw))


@dataclass(frozen=True)
class SocialConfig:
    """Redes sociais como fontes (secção social do config.yaml).

    Attributes:
        reddit_subreddits: Subreddits cujas publicações novas são lidas.
        reddit_searches: Pares (subreddit, pesquisa) com publicações do último dia.
        bluesky_queries: Pesquisas no Bluesky.
        bluesky_accounts: Contas do Bluesky a seguir: pares (conta, crédito dos dados ou None).
        bluesky_language: Língua das publicações nas pesquisas (ex.: "en"); vazio = todas.
    """

    reddit_subreddits: tuple[str, ...] = ()
    reddit_searches: tuple[tuple[str, str], ...] = ()
    bluesky_queries: tuple[str, ...] = ()
    bluesky_accounts: tuple[tuple[str, str | None], ...] = ()
    bluesky_language: str | None = None

    @classmethod
    def from_dict(cls, raw: dict | None) -> SocialConfig:
        """Cria a configuração a partir do YAML (secção ausente = sem redes sociais)."""
        raw = raw or {}
        reddit = raw.get("reddit") or {}
        bluesky = raw.get("bluesky") or {}
        accounts = [a if isinstance(a, dict) else {"account": a} for a in bluesky.get("accounts") or []]
        return cls(
            reddit_subreddits=tuple(str(s) for s in reddit.get("subreddits") or []),
            reddit_searches=tuple((str(x["subreddit"]), str(x["query"])) for x in reddit.get("searches") or []),
            bluesky_queries=tuple(str(q) for q in bluesky.get("queries") or []),
            bluesky_accounts=tuple((str(a["account"]), a.get("credit") or None) for a in accounts),
            bluesky_language=bluesky.get("language") or None,
        )


@dataclass(frozen=True)
class HealthReportConfig:
    """Resumo diário da saúde do bot (secção health_report do config.yaml).

    Attributes:
        hour: Hora UTC a partir da qual sai o resumo da véspera.
        expected_runs_per_day: Execuções de um dia normal (0 para não avisar quando há poucas).
    """

    enabled: bool = False
    hour: int = 7
    expected_runs_per_day: int = 144

    @classmethod
    def from_dict(cls, raw: dict | None) -> HealthReportConfig:
        """Cria a configuração a partir do YAML (secção ausente = desligado)."""
        raw = raw or {}
        config = cls(**{k: raw[k] for k in ("enabled", "hour", "expected_runs_per_day") if k in raw})
        if config.hour not in range(24):
            raise ValueError(f"health_report.hour deve ser uma hora de 0 a 23, não {config.hour!r}")
        return config


@dataclass(frozen=True)
class Settings:
    """Configuração completa de uma execução."""

    feeds: list[FeedConfig]
    news_searches: list[tuple[str, str]]
    news_engines: list[str]
    news_searches_per_run: int
    news_search_interval: float
    max_age: int
    lead_max_age: int
    max_item_age_hours: int
    max_event_age_days: int
    min_score: int
    max_notifications_per_run: int
    max_extractions_per_run: int
    priority_competitions: list[list[str]]
    priority_bonus: int
    match_stats: MatchStatsConfig
    social: SocialConfig
    talents: TalentsConfig
    stat_leaders: StatLeadersConfig
    copy_language: str
    max_copy_chars: int
    bold_style: str
    stat_cards: bool
    card_accent: str
    llm_model: str
    llm_reasoning_effort: str | None
    photo_preference: list[str]
    style_dir: Path
    state_path: Path
    state_retention_days: int
    season_stats: SeasonStatsConfig = field(default_factory=SeasonStatsConfig)
    health_report: HealthReportConfig = field(default_factory=HealthReportConfig)
    llm_flex: FlexConfig = field(default_factory=FlexConfig)
    topics_path: Path = Path("state/topics.json")
    min_interest: int = 5
    repeat_news_days: int = 4
    feedback_path: Path = Path("state/feedback.json")
    telegram_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = None
    llm_api_key: str | None = field(default=None, repr=False)
    llm_base_url: str | None = None
    api_football_key: str | None = field(default=None, repr=False)
    reddit_client_id: str | None = None
    reddit_client_secret: str | None = field(default=None, repr=False)

    @property
    def secrets(self) -> tuple[str, ...]:
        """Valores que nunca podem aparecer no estado (o repositório é público) nem numa mensagem."""
        values = (self.telegram_token, self.telegram_chat_id, self.llm_api_key, self.llm_base_url,
                  self.api_football_key, self.reddit_client_id, self.reddit_client_secret)
        return tuple(v for v in values if v)


def _load_dotenv(path: Path) -> None:
    """Carrega um ficheiro .env simples (CHAVE=valor) sem sobrepor variáveis já definidas.

    Args:
        path: Caminho do ficheiro .env; se não existir, não faz nada.
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env(name: str) -> str | None:
    """Devolve a variável de ambiente ou None se estiver vazia."""
    value = os.environ.get(name, "").strip()
    return value or None


def news_searches(raw: dict) -> list[tuple[str, str]]:
    """Pares (pesquisa, edição) das pesquisas de notícias (Bing News e/ou Google News).

    Formato atual: searches: [{query, editions: ["pt-PT", "es-ES"]}]. O formato antigo (queries + language)
    continua a ser aceite: cada pesquisa corre na edição indicada em "language".
    """
    pairs = [(str(entry["query"]), str(edition)) for entry in raw.get("searches") or []
             for edition in entry.get("editions") or [raw.get("language", "en-GB")]]
    pairs += [(str(q), str(raw.get("language", "en-GB"))) for q in raw.get("queries") or []]
    return pairs


def load_settings(config_path: str | Path = "config.yaml") -> Settings:
    """Lê o config.yaml e as variáveis de ambiente e devolve as definições.

    Args:
        config_path: Caminho do ficheiro YAML de configuração.

    Returns:
        Objeto Settings pronto a usar. Caminhos relativos são resolvidos a partir da pasta do config.
    """
    config_path = Path(config_path).resolve()
    root = config_path.parent
    _load_dotenv(root / ".env")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    gnews = raw.get("news_search") or raw.get("google_news") or {}
    return Settings(
        feeds=[FeedConfig(name=f["name"], url=f["url"]) for f in raw.get("feeds", [])],
        news_searches=news_searches(gnews),
        news_engines=list(gnews.get("engines") or (["bing", "google"] if "news_search" in raw else ["google"])),
        news_searches_per_run=int(gnews.get("max_searches_per_run", 10)),
        news_search_interval=float(gnews.get("seconds_between_searches", 2)),
        max_age=int(raw.get("max_age", 23)),
        lead_max_age=max(int(raw.get("lead_max_age", raw.get("max_age", 23))), int(raw.get("max_age", 23))),
        max_item_age_hours=int(raw.get("max_item_age_hours", 12)),
        max_event_age_days=int(raw.get("max_event_age_days", 1)),
        min_score=int(raw.get("min_score", 6)),
        max_notifications_per_run=int(raw.get("max_notifications_per_run", 8)),
        max_extractions_per_run=int(raw.get("max_extractions_per_run", 20)),
        priority_competitions=[[str(a) for a in (c if isinstance(c, list) else [c])]
                               for c in raw.get("priority_competitions", [])],
        priority_bonus=int(raw.get("priority_bonus", 2)),
        match_stats=MatchStatsConfig.from_dict(raw.get("match_stats")),
        social=SocialConfig.from_dict(raw.get("social")),
        talents=TalentsConfig.from_dict(raw.get("talents")),
        stat_leaders=StatLeadersConfig.from_dict(raw.get("stat_leaders")),
        season_stats=SeasonStatsConfig.from_dict(raw.get("season_stats")),
        health_report=HealthReportConfig.from_dict(raw.get("health_report")),
        topics_path=root / raw.get("topics_path", "state/topics.json"),
        min_interest=int(raw.get("min_interest", 5)),
        repeat_news_days=int(raw.get("repeat_news_days", 4)),
        feedback_path=root / raw.get("feedback_path", "state/feedback.json"),
        copy_language=raw.get("copy_language", "en"),
        max_copy_chars=int(raw.get("max_copy_chars", 600)),
        bold_style=raw.get("bold_style", "sans"),
        stat_cards=bool(raw.get("stat_cards", True)),
        card_accent=raw.get("card_accent", "#F2C14E"),
        llm_model=_env("LLM_MODEL") or raw.get("llm_model", "gpt-4o-mini"),
        llm_reasoning_effort=_env("LLM_REASONING_EFFORT") or raw.get("llm_reasoning_effort") or None,
        llm_flex=FlexConfig.from_dict(raw.get("llm_flex")),
        photo_preference=list(raw.get("photo_preference", ["article", "wikimedia"])),
        style_dir=root / raw.get("style_dir", "style"),
        state_path=root / raw.get("state_path", "state/seen.json"),
        state_retention_days=int(raw.get("state_retention_days", 7)),
        telegram_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        llm_api_key=_env("LLM_API_KEY"),
        llm_base_url=_env("LLM_BASE_URL"),
        api_football_key=_env("API_FOOTBALL_KEY"),
        reddit_client_id=_env("REDDIT_CLIENT_ID"),
        reddit_client_secret=_env("REDDIT_CLIENT_SECRET"),
    )
