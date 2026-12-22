"""Ponto de entrada: `python -m u23scout.main [--dry-run] [--performance|--season|--last-games NOME] [--button …]`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from .analyst import StoryAnalyst
from .article import ArticleFetcher
from .button_command import ButtonCommand
from .buttons import REJECT, VERSION, CommandButtons, KnownPostButtons, NewPostButtons
from .config import Settings, load_settings
from .copywriter import Copywriter, StyleProfile
from .feedback import FEEDBACK_FILE, FeedbackStore
from .flex import FlexTier
from .fotmob import FotmobClient
from .graphics import StatCardRenderer
from .health_report import HealthMonitor
from .http import Throttle, build_session
from .last_games_command import LastGamesCommand
from .lastgames import GAME_COUNTS
from .llm import LLMClient, LLMError
from .matchstats import (
    ApiFootballClient,
    MatchSource,
    MatchStatsSource,
    PerformanceRules,
    RequestBudget,
    TrackedCompetition,
)
from .media import MediaBuilder
from .notifier import ConsoleNotifier, Notifier, TelegramNotifier
from .owner_feedback import load_rejections
from .performance_command import PerformanceCommand
from .performances import FotmobMatchSource, FotmobStoryFactory, StandoutRules, TrackedLeague
from .pipeline import AgeVerifier, CompetitionPriority, ScoutPipeline
from .player_command import ANY_AGE
from .players import ClubLookup, PlayerCache, PlayerLookup
from .poststore import POSTS_FILE, PostStore
from .publisher import StoryPublisher
from .repeats import NewsRepeatGuard
from .season_command import SeasonCommand
from .seasonstats import SeasonStatsSettings, SeasonStatsSource
from .snapshot import RatingSnapshot
from .social import BlueskySource, RedditAuth, RedditSource
from .sources import SEARCH_ENGINES, FeedSource, NewsCollector, RotatingSources, Source
from .state import SeenStore
from .statebranch import StateBranch
from .statleaders import StatLeaderSettings, StatLeaderSource
from .talent_providers import FotmobTalentIndex, TransfermarktTalents
from .talents import TalentListSource, TalentProvider, TalentSettings
from .topics import TOPIC_NAMES, load_topics, save_topics
from .transfermarkt import TransfermarktClient

log = logging.getLogger("u23scout")


def build_pipeline(settings: Settings, dry_run: bool, preview_dir: Path | None = None) -> ScoutPipeline:
    """Constrói o pipeline a partir das definições.

    Args:
        settings: Definições carregadas.
        dry_run: Se True, escreve na consola em vez de enviar para o Telegram e não grava o estado.
        preview_dir: No modo dry-run, pasta onde guardar as imagens geradas.
    """
    if not settings.llm_api_key:
        raise SystemExit("Falta LLM_API_KEY")
    session = build_session()
    store = SeenStore(settings.state_path, settings.state_retention_days)
    if dry_run:
        store.save = lambda now=None: None  # type: ignore[method-assign]
    sources: list[Source] = [FeedSource(f.name, f.url) for f in settings.feeds]
    sources += build_news_searches(settings, store.meta)
    sources += build_social_sources(settings)
    notifier = build_notifier(settings, session, dry_run, preview_dir)
    match_source = build_match_source(settings, session, store)
    today = datetime.now(UTC).date()
    player_cache = PlayerCache(store.meta.setdefault("players", {}))
    player_cache.prune(today)
    player_lookup = PlayerLookup(session, cache=player_cache, today=today)
    llm = build_llm(settings, background=True)
    return ScoutPipeline(
        collector=NewsCollector(sources, session),
        analyst=StoryAnalyst(llm, settings.max_age, max_event_age_days=settings.max_event_age_days,
                             lead_age=settings.lead_max_age, min_interest=settings.min_interest,
                             rejections=load_rejections(settings.feedback_path)),
        fetcher=ArticleFetcher(session),
        verifier=AgeVerifier(player_lookup, settings.max_age),
        copywriter=build_copywriter(settings, llm),
        media=build_media(settings, session),
        notifier=notifier,
        store=store,
        max_item_age_hours=settings.max_item_age_hours,
        min_score=settings.min_score,
        max_notifications=settings.max_notifications_per_run,
        max_extractions=settings.max_extractions_per_run,
        priority=CompetitionPriority(settings.priority_competitions, settings.priority_bonus),
        match_source=match_source,
        match_min_score=settings.match_stats.min_score,
        match_always_rating=settings.match_stats.always_post_rating,
        max_match_notifications=settings.match_stats.max_notifications_per_run,
        talent_source=build_talent_source(settings, session, store, player_lookup),
        stat_leader_source=build_stat_leader_source(settings, session, store),
        season_stats_source=build_season_stats_source(settings, session, store),
        repeat_guard=NewsRepeatGuard(llm, store.meta, settings.repeat_news_days),
        buttons=NewPostButtons(PostStore(settings.state_path.with_name(POSTS_FILE), persist=not dry_run)),
    )


def build_performance_command(settings: Settings, dry_run: bool,
                              preview_dir: Path | None = None) -> PerformanceCommand:
    """Constrói o comando /performance com as mesmas peças das notificações automáticas."""
    client, *tools = build_command_tools(settings, dry_run, preview_dir)
    return PerformanceCommand(client, FotmobStoryFactory(rules=build_standout_rules(settings)), *tools)


def build_season_command(settings: Settings, dry_run: bool, preview_dir: Path | None = None) -> SeasonCommand:
    """Constrói o comando /season com as mesmas peças das notificações automáticas."""
    client, *tools = build_command_tools(settings, dry_run, preview_dir)
    return SeasonCommand(client, season_league_names(settings), *tools)


def build_last_games_command(settings: Settings, dry_run: bool, count: int,
                             preview_dir: Path | None = None) -> LastGamesCommand:
    """Constrói o comando /last<count>games com as mesmas peças das notificações automáticas."""
    client, *tools = build_command_tools(settings, dry_run, preview_dir)
    return LastGamesCommand(count, client, season_league_names(settings), *tools)


def build_command_tools(settings: Settings, dry_run: bool, preview_dir: Path | None,
                        ) -> tuple[FotmobClient, AgeVerifier, StoryPublisher, Notifier]:
    """Peças comuns dos comandos do Telegram (ver PlayerCommand).

    O estado só é lido (idades já conhecidas) e nunca gravado: os comandos correm ao lado das execuções automáticas.
    """
    if not settings.llm_api_key:
        raise SystemExit("Falta LLM_API_KEY")
    session = build_session()
    notifier = build_notifier(settings, session, dry_run, preview_dir)
    store = SeenStore(settings.state_path, settings.state_retention_days)
    lookup = PlayerLookup(session, cache=PlayerCache(store.meta.setdefault("players", {})),
                          today=datetime.now(UTC).date())
    return (
        FotmobClient(session, settings.match_stats.fotmob_interval_seconds),
        AgeVerifier(lookup, ANY_AGE),
        StoryPublisher(build_copywriter(settings, build_llm(settings)), build_media(settings, session), notifier,
                       CommandButtons()),
        notifier,
    )


def build_button_command(settings: Settings, dry_run: bool, post_id: str,
                         preview_dir: Path | None = None) -> ButtonCommand:
    """Constrói o comando dos botões para uma história já enviada.

    No GitHub Actions a rejeição é gravada no ramo do workflow; fora dele, só no ficheiro local.
    """
    if not settings.llm_api_key:
        raise SystemExit("Falta LLM_API_KEY")
    session = build_session()
    notifier = build_notifier(settings, session, dry_run, preview_dir)
    on_github = os.environ.get("GITHUB_ACTIONS") == "true" and not dry_run
    return ButtonCommand(
        PostStore(settings.state_path.with_name(POSTS_FILE), persist=False),
        FeedbackStore(settings.state_path.with_name(FEEDBACK_FILE), persist=not dry_run),
        StoryPublisher(build_copywriter(settings, build_llm(settings)), build_media(settings, session), notifier,
                       KnownPostButtons(post_id)),
        notifier,
        StateBranch(settings.state_path.parent, os.environ["GITHUB_REF_NAME"]) if on_github else None,
    )


def build_health_monitor(settings: Settings, pipeline: ScoutPipeline, dry_run: bool) -> AbstractContextManager:
    """Contagem de falhas e resumo diário da execução; no modo dry-run não conta, não envia nem grava."""
    if dry_run:
        return nullcontext()
    return HealthMonitor(pipeline.store, pipeline.publisher.notifier, settings.health_report, settings.secrets)


def build_notifier(settings: Settings, session, dry_run: bool, preview_dir: Path | None) -> Notifier:
    """Canal de envio: consola no modo dry-run, Telegram nos restantes casos."""
    if dry_run:
        return ConsoleNotifier(preview_dir)
    if not settings.telegram_token or not settings.telegram_chat_id:
        raise SystemExit("Faltam TELEGRAM_BOT_TOKEN e/ou TELEGRAM_CHAT_ID")
    return TelegramNotifier(settings.telegram_token, settings.telegram_chat_id, session,
                            load_topics(settings.topics_path))


def setup_topics(settings: Settings) -> None:
    """Cria no chat os tópicos que ainda não existem e guarda os números em state/topics.json."""
    notifier = build_notifier(settings, build_session(), dry_run=False, preview_dir=None)
    topics = load_topics(settings.topics_path)
    for key, name in TOPIC_NAMES.items():
        if key not in topics:
            topics[key] = notifier.create_topic(name)
            save_topics(settings.topics_path, topics)  # logo a seguir: se o próximo falhar, este não se repete
            log.info("Tópico criado: %s (%d)", name, topics[key])


def build_llm(settings: Settings, background: bool = False) -> LLMClient:
    """Cliente do LLM configurado.

    Args:
        settings: Definições carregadas.
        background: Execução automática, em que ninguém está à espera: pode usar o modo Flex, se estiver ligado. O Flex
            é da OpenAI: com outro endpoint (LLM_BASE_URL) não se usa.
    """
    flex = background and settings.llm_flex.enabled and not settings.llm_base_url
    return LLMClient(settings.llm_api_key, settings.llm_model, settings.llm_base_url,
                     reasoning_effort=settings.llm_reasoning_effort,
                     flex=FlexTier(settings.llm_flex) if flex else None)


def build_copywriter(settings: Settings, llm: LLMClient) -> Copywriter:
    """Redator do copy, com o estilo da conta."""
    return Copywriter(llm, StyleProfile.load(settings.style_dir), settings.copy_language, settings.max_copy_chars,
                      settings.bold_style)


def build_media(settings: Settings, session) -> MediaBuilder:
    """Construtor das imagens (foto, cartão de números e print da nota)."""
    snapshot = RatingSnapshot() if settings.match_stats.rating_print else None
    return MediaBuilder(session, StatCardRenderer(accent=settings.card_accent), ClubLookup(session),
                        settings.photo_preference, settings.stat_cards, snapshot=snapshot)


def build_standout_rules(settings: Settings) -> StandoutRules:
    """Critérios das exibições de destaque."""
    cfg = settings.match_stats
    return StandoutRules(settings.max_age, cfg.min_minutes, cfg.min_rating, cfg.exceptional_rating,
                         cfg.always_post_rating)


def build_news_searches(settings: Settings, meta: dict) -> list[Source]:
    """Pesquisas de notícias desta execução: as próximas da rotação, espaçadas entre si.

    Cada (pesquisa, edição) corre em cada motor configurado, o Bing primeiro: quando o mesmo título aparece nos dois,
    fica a versão do Bing, cujo link leva ao artigo (o do Google não se consegue abrir).
    """
    throttle = Throttle(settings.news_search_interval)
    engines = [SEARCH_ENGINES[e] for e in settings.news_engines if e in SEARCH_ENGINES]
    searches = [engine(query, edition, throttle) for query, edition in settings.news_searches for engine in engines]
    chosen = RotatingSources(searches, settings.news_searches_per_run, meta, "news_search_cursor").pick()
    log.info("Pesquisas de notícias: %d de %d nesta execução", len(chosen), len(searches))
    return chosen


REDDIT_USER_AGENT = "python:u23-scout:0.2 (personal football news monitor)"


def build_social_sources(settings: Settings) -> list[Source]:
    """Cria as fontes de redes sociais configuradas.

    O Bluesky não precisa de credenciais. O Reddit só é ligado com REDDIT_CLIENT_ID e REDDIT_CLIENT_SECRET.
    """
    cfg = settings.social
    # As contas primeiro: a mesma publicação numa pesquisa viria sem o crédito dos dados.
    sources: list[Source] = [BlueskySource(actor=a, credit=credit) for a, credit in cfg.bluesky_accounts]
    sources += [BlueskySource(query=q, language=cfg.bluesky_language) for q in cfg.bluesky_queries]
    if cfg.reddit_subreddits or cfg.reddit_searches:
        if settings.reddit_client_id and settings.reddit_client_secret:
            auth = RedditAuth(settings.reddit_client_id, settings.reddit_client_secret, REDDIT_USER_AGENT)
            sources += [RedditSource(auth, sub) for sub in cfg.reddit_subreddits]
            sources += [RedditSource(auth, sub, query) for sub, query in cfg.reddit_searches]
        else:
            log.info("Reddit desligado: faltam REDDIT_CLIENT_ID e/ou REDDIT_CLIENT_SECRET")
    return sources


def build_match_source(settings: Settings, session, store: SeenStore) -> MatchSource | None:
    """Cria a fonte de exibições de jogos: FotMob (por omissão, sem chave) ou API-Football (precisa de chave)."""
    cfg = settings.match_stats
    if not cfg.enabled:
        return None
    if cfg.provider == "fotmob":
        return FotmobMatchSource(
            FotmobClient(session, cfg.fotmob_interval_seconds), store.meta,
            [TrackedLeague(league_id, name) for league_id, name in cfg.fotmob_leagues],
            build_standout_rules(settings),
            check_after_minutes=cfg.check_after_minutes, max_attempts=cfg.max_attempts,
            max_matches_per_run=cfg.max_matches_per_run,
        )
    if not settings.api_football_key:
        log.info("Estatísticas de jogos desligadas: falta API_FOOTBALL_KEY")
        return None
    budget = RequestBudget(store.meta, cfg.daily_request_limit, datetime.now(UTC).date())
    return MatchStatsSource(
        ApiFootballClient(settings.api_football_key, session, budget, cfg.min_request_interval_seconds),
        store.meta,
        [TrackedCompetition(name, country) for name, country in cfg.competitions],
        PerformanceRules(cfg.min_minutes, cfg.min_rating, cfg.min_leads),
        check_after_minutes=cfg.check_after_minutes, max_attempts=cfg.max_attempts,
    )


def build_talent_source(settings: Settings, session, store: SeenStore,
                        lookup: PlayerLookup) -> TalentListSource | None:
    """Cria a fonte das listas de talentos sub-23 (um post por dia), se estiver ligada.

    Os dados vêm do Transfermarkt (por omissão) ou do índice de plantéis do FotMob (source: fotmob).
    """
    cfg = settings.talents
    if not cfg.enabled or (cfg.source == "fotmob" and not cfg.leagues):
        return None
    talent_settings = TalentSettings(
        source=cfg.source, leagues=cfg.leagues, post_hour_utc=cfg.post_hour_utc, max_age=settings.max_age,
        min_players=cfg.min_players, max_players=cfg.max_players, min_market_value=cfg.min_market_value,
        repeat_after_days=cfg.repeat_after_days, squads_per_run=cfg.squads_per_run, refresh_days=cfg.refresh_days,
        ranking_pages=cfg.ranking_pages, max_subject_checks=cfg.max_subject_checks, subjects=cfg.subjects,
    )
    provider: TalentProvider
    if cfg.source == "fotmob":
        provider = FotmobTalentIndex(FotmobClient(session, settings.match_stats.fotmob_interval_seconds),
                                     store.meta, talent_settings)
    else:
        provider = TransfermarktTalents(TransfermarktClient(session), store.meta, talent_settings)
    return TalentListSource(provider, store.meta, talent_settings, lookup)


def build_stat_leader_source(settings: Settings, session, store: SeenStore) -> StatLeaderSource | None:
    """Cria a fonte dos líderes de estatísticas das ligas (FotMob), se estiver ligada."""
    cfg = settings.stat_leaders
    if not cfg.enabled or not cfg.leagues:
        return None
    leader_settings = StatLeaderSettings(
        leagues=cfg.leagues, max_age=settings.lead_max_age, excluded_stats=cfg.excluded_stats,
        headline_stats=cfg.headline_stats, refresh_hours=cfg.refresh_hours, leagues_per_run=cfg.leagues_per_run,
        squads_per_run=cfg.squads_per_run, age_cache_days=cfg.age_cache_days,
        min_minutes_rate_stats=cfg.min_minutes_rate_stats, players_per_run=cfg.players_per_run,
        league_names=tuple(dict(settings.match_stats.fotmob_leagues + cfg.league_names).items()),
    )
    client = FotmobClient(session, settings.match_stats.fotmob_interval_seconds)
    return StatLeaderSource(client, store.meta, leader_settings)


def season_league_names(settings: Settings) -> dict[int, str]:
    """Nome de cada liga nos posts com os números da época (id → nome)."""
    return dict(settings.match_stats.fotmob_leagues + settings.stat_leaders.league_names)


def build_season_stats_source(settings: Settings, session, store: SeenStore) -> SeasonStatsSource | None:
    """Cria a fonte dos números da época sub-23 (FotMob), se estiver ligada."""
    cfg = settings.season_stats
    if not cfg.enabled or not cfg.leagues:
        return None
    return SeasonStatsSource(
        FotmobClient(session, settings.match_stats.fotmob_interval_seconds), store.meta,
        SeasonStatsSettings(leagues=cfg.leagues, league_names=tuple(season_league_names(settings).items()),
                            max_age=settings.max_age, **dict(cfg.options)),
    )


def main(argv: list[str] | None = None) -> int:
    """Executa o monitor uma vez.

    Returns:
        Código de saída (0 = sucesso).
    """
    parser = argparse.ArgumentParser(description="Monitor de jogadores sub-23 → Telegram")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="mostra na consola, não envia nem grava estado")
    parser.add_argument("--preview-dir", default="preview", help="pasta das imagens no modo --dry-run")
    parser.add_argument("--test-telegram", action="store_true", help="envia uma mensagem de teste e sai")
    parser.add_argument("--performance", metavar="JOGADOR",
                        help="envia o copy do último jogo deste jogador (nome ou id do FotMob) e sai")
    parser.add_argument("--button", choices=(VERSION, REJECT),
                        help="trata um botão de uma história já enviada (outra versão / não interessa) e sai")
    parser.add_argument("--post", metavar="ID", default="", help="id da história do botão (state/posts.json)")
    parser.add_argument("--previous-copy", metavar="TEXTO", default="",
                        help="copy já enviado: a nova versão tem de ser diferente (com --button ou um comando)")
    parser.add_argument("--season", metavar="JOGADOR",
                        help="envia os números da época deste jogador (nome ou id do FotMob) e sai")
    parser.add_argument("--last-games", metavar="JOGADOR",
                        help="envia os últimos jogos deste jogador na liga (nome ou id do FotMob) e sai")
    parser.add_argument("--games", type=int, choices=GAME_COUNTS, default=max(GAME_COUNTS),
                        help="número de jogos do --last-games")
    parser.add_argument("--setup-topics", action="store_true", help="cria os tópicos do chat do Telegram e sai")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    settings = load_settings(args.config)
    if args.setup_topics:
        setup_topics(settings)
        return 0
    if args.test_telegram:
        if not settings.telegram_token or not settings.telegram_chat_id:
            raise SystemExit("Faltam TELEGRAM_BOT_TOKEN e/ou TELEGRAM_CHAT_ID")
        ok = TelegramNotifier(settings.telegram_token, settings.telegram_chat_id, build_session()).send_text(
            "✅ U23 Scout ligado. As notificações vão chegar aqui."
        )
        return 0 if ok else 1
    if args.performance is not None:
        command = build_performance_command(settings, args.dry_run, Path(args.preview_dir))
        return 0 if command.run(args.performance, previous=args.previous_copy) else 1
    if args.button:
        command = build_button_command(settings, args.dry_run, args.post, Path(args.preview_dir))
        return 0 if command.run(args.button, args.post, args.previous_copy) else 1
    if args.season is not None:
        command = build_season_command(settings, args.dry_run, Path(args.preview_dir))
        return 0 if command.run(args.season, previous=args.previous_copy) else 1
    if args.last_games is not None:
        command = build_last_games_command(settings, args.dry_run, args.games, Path(args.preview_dir))
        return 0 if command.run(args.last_games, previous=args.previous_copy) else 1
    try:
        pipeline = build_pipeline(settings, args.dry_run, Path(args.preview_dir))
        with build_health_monitor(settings, pipeline, args.dry_run):
            pipeline.run()
    except LLMError as exc:
        log.error("Erro no LLM: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
