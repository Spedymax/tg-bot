#!/usr/bin/env python3
"""
Telegram Bot — aiogram v3 async entry point
"""
import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import ErrorEvent
from redis.asyncio import Redis

from config.settings import Settings
from utils.json_logger import JSONFormatter
from utils.helpers import load_game_data
from middleware.logging_middleware import LoggingMiddleware
from database.db_manager import DatabaseManager
from database.player_service import PlayerService
from services.game_service import GameService
from services.quiz_scheduler import QuizScheduler
from services.ollama_wake_manager import OllamaWakeManager
from services.health_monitor import HealthMonitor

from handlers.game_handlers import GameHandlers
from handlers.admin_handlers import AdminHandlers
from handlers.shop_handlers import ShopHandlers
from handlers.entertainment_handlers import EntertainmentHandlers
from handlers.trivia_handlers import TriviaHandlers
from handlers.miniapp_handlers import MiniAppHandlers
from handlers.health_alert_handlers import HealthAlertHandlers
from handlers.moltbot_handlers import MoltbotHandlers
from handlers.personality_handlers import PersonalityHandlers
from handlers.pet_handlers import PetHandlers
from handlers.court_handlers import CourtHandlers
from handlers.weekly_highlight_handlers import WeeklyHighlightHandlers
from handlers.daily_prophecy_handlers import DailyProphecyHandlers
from handlers.wordle_handlers import WordleHandlers
from handlers.boss_handlers import BossHandlers, BossRiddleMiddleware
from handlers.dungeon_handlers import DungeonHandlers

json_handler = RotatingFileHandler('bot.log', maxBytes=10 * 1024 * 1024, backupCount=3)
json_handler.setFormatter(JSONFormatter())

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        json_handler,
        logging.StreamHandler(),
    ]
)
logger = logging.getLogger(__name__)


async def _main():
    Settings.validate()

    # ── Core services (async database pool + Redis) ──────────────────────────
    db_manager = DatabaseManager()
    await db_manager.init_pool()
    from services import llm_trace
    llm_trace.set_default_db(db_manager)   # every LLM call in any module gets traced to llm_traces
    redis = Redis.from_url(Settings.REDIS_URL)
    player_service = PlayerService(db_manager, redis=redis)
    game_service = GameService(player_service)

    # ── PromptService: DB-backed AI identity with version history ───────────
    from services.prompt_service import init_prompt_service
    prompt_service = init_prompt_service(db_manager)
    await prompt_service.bootstrap()

    # ── aiogram v3 Bot + Dispatcher with Redis FSM storage ───────────────────
    bot = Bot(
        token=Settings.TELEGRAM_BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Every message the bot sends/edits lands in `messages` with its real author
    # (quiz, Wordle, boss…), so Jarvis sees game posts in history and reply chains.
    # Vows (e.g. the emoji-only week) are enforced on the way out; registered first = outermost,
    # so the logger below records what the chat actually saw.
    from middleware.vow_enforcer import VowEnforcer
    from services.vow_service import get_vow_service
    vows = get_vow_service(db_manager, lambda: getattr(moltbot_h, "_gemini_model", None))
    bot.session.middleware(VowEnforcer(vows))
    asyncio.create_task(vows.run_refresh_loop())
    from middleware.outgoing_messages import OutgoingMessageLogger
    bot.session.middleware(OutgoingMessageLogger(db_manager))
    storage = RedisStorage(redis=redis)
    dp = Dispatcher(storage=storage)

    # ── Logging middleware (structured JSON correlation) ────────────────────
    dp.message.middleware(LoggingMiddleware())
    dp.callback_query.middleware(LoggingMiddleware())

    # ── Handler instances (each exposes .router) ─────────────────────────────
    game_h = GameHandlers(bot, player_service, game_service)
    admin_h = AdminHandlers(bot, player_service, game_service)
    shop_h = ShopHandlers(bot, player_service, game_service)
    entertainment_h = EntertainmentHandlers(bot, player_service, game_service)
    trivia_h = TriviaHandlers(bot, player_service, game_service, db_manager)
    miniapp_h = MiniAppHandlers(bot, player_service, game_service)
    health_h = HealthAlertHandlers(bot)
    moltbot_h = MoltbotHandlers(bot, db_manager)
    pet_h = PetHandlers(bot, player_service, game_service)
    court_h = CourtHandlers(bot, db_manager)
    court_h.set_storage(storage)
    # Pre-populate bot_id so court filters work from first message
    me = await bot.get_me()
    court_h._bot_id = me.id
    moltbot_h._bot_username = me.username
    dp.message.outer_middleware(moltbot_h.sprint.turns.observer(me))
    # Re-arm/resolve any court games left waiting on a human before this restart
    asyncio.create_task(court_h.recover_pending_games())
    weekly_highlight_h = WeeklyHighlightHandlers(bot, db_manager)
    daily_prophecy_h = DailyProphecyHandlers(bot, db_manager)
    wordle_h = WordleHandlers(bot, db_manager)
    boss_h = BossHandlers(bot, db_manager)
    dungeon_h = DungeonHandlers(bot, db_manager)
    # Observe riddle answers before router/FSM selection, but always pass the same
    # message onward so court, shop, prompt, Moltbot and logging still see it once.
    dp.message.outer_middleware(BossRiddleMiddleware(boss_h))

    # ── Load shop data (JSON assets) ──────────────────────────────────────────
    shop_h.load_shop_data(load_game_data('shop.json'), load_game_data('statuetki.json'))

    # ── Cross-handler wiring ──────────────────────────────────────────────────
    quiz_scheduler = QuizScheduler(bot, db_manager, trivia_h.trivia_service)
    from handlers.jarvis_sprint import CLAIM, quote_chat
    from services.ai_budget import enabled
    from services.entertainment_director import EntertainmentDirector
    if enabled("DIRECTOR") and quote_chat():
        def next_posts():
            if quote_chat() == quiz_scheduler.target_chat_id:
                yield from quiz_scheduler.next_posts()
                if wordle_h._scheduler:
                    yield from (job.next_run_time for job in wordle_h._scheduler.get_jobs())

        director = EntertainmentDirector(quote_chat(), db_manager.execute_query_strict, CLAIM,
                                         next_posts, court_h.court_service, boss_h.svc)
        moltbot_h.sprint.director = quiz_scheduler.director = trivia_h.director = director
    admin_h.set_quiz_scheduler(quiz_scheduler)
    trivia_h.set_quiz_scheduler(quiz_scheduler)

    # ── Register routers ─────────────────────────────────────────────────────
    # State-based handlers (court, shop) are inherently priority-correct via FSM.
    # StateFilter(None) catch-alls in moltbot/admin sit at the bottom naturally.
    dp.include_router(court_h.router)
    dp.include_router(shop_h.router)
    # prompt_router BEFORE moltbot: its «ок»-approve handler must win over moltbot's
    # handle_reply_to_bot — Max's «ок» is a reply to the loop digest, i.e. a reply to the bot.
    from handlers.prompt_handlers import prompt_router
    dp.include_router(prompt_router)
    dp.include_router(boss_h.router)
    # Pet setup messages must reach their FSM before generic replies/admin logging.
    dp.include_router(pet_h.router)
    await moltbot_h.personality.setup()
    dp.include_router(PersonalityHandlers(moltbot_h.personality).router)
    await moltbot_h.sprint.setup()
    dp.include_router(moltbot_h.sprint.router)
    from handlers.trio_handlers import TrioHandlers
    trio_h = TrioHandlers(db_manager.execute_query_strict)
    await trio_h.setup()
    dp.include_router(trio_h.router)
    autonomy = None
    if enabled("LIFE"):
        from handlers.life_handlers import LifeHandlers
        life_h = LifeHandlers(db_manager, moltbot_h.sprint.director, boss_h.svc, me.id)
        await life_h.setup()
        dp.include_router(life_h.router)
        if enabled("AUTONOMY"):
            from handlers.jarvis_sprint import emoji_only
            from services.jarvis_autonomy import Autonomy
            from services.jarvis_personality import group
            chat = Settings.CHAT_IDS["main"]
            try:
                suitable_group = not (await bot.get_chat(chat)).is_forum
            except Exception:
                logger.warning("Cannot verify chat for autonomy, skipping background life", exc_info=True)
                suitable_group = False
            if life_h.director and group() == quote_chat() == chat and suitable_group:
                def busy(chat_id):
                    return (emoji_only(chat_id) or moltbot_h.sprint.turns.answering(chat_id)
                            or chat_id in moltbot_h._active_danetka
                            or (boss_h.svc.riddle_active and boss_h.svc.event_chat_id == chat_id))

                autonomy = Autonomy(bot, life_h, chat, busy)
                await autonomy.setup()
                life_h.autonomy = daily_prophecy_h.autonomy = moltbot_h.sprint.autonomy = autonomy
            else:
                logger.warning("Jarvis autonomy needs DIRECTOR and a shared non-forum main group")
    dp.include_router(moltbot_h.router)
    # wordle_h BEFORE game_h/admin_h: its CommandStart(deep_link=True) handler must see
    # "/start wordle" before their unconditional Command('start') handlers swallow it.
    dp.include_router(wordle_h.router)
    dp.include_router(dungeon_h.router)
    dp.include_router(game_h.router)
    dp.include_router(admin_h.router)
    dp.include_router(entertainment_h.router)
    dp.include_router(trivia_h.router)
    dp.include_router(miniapp_h.router)
    dp.include_router(health_h.router)
    dp.include_router(weekly_highlight_h.router)
    dp.include_router(daily_prophecy_h.router)

    # ── Global error handler ──────────────────────────────────────────────────
    @dp.error()
    async def on_error(event: ErrorEvent):
        logger.error(f"Unhandled exception in update: {event.exception}", exc_info=True)

    # ── Background services ───────────────────────────────────────────────────
    quiz_scheduler.start(bot)
    OllamaWakeManager().start(bot)

    # ── Health monitor ──────────────────────────────────────────────────────
    health_monitor = HealthMonitor(bot, db_manager, player_service)
    health_monitor.start()

    # ── Proactive MoltBot scheduler ───────────────────────────────────────────
    moltbot_h.start_proactive_scheduler(Settings.CHAT_IDS['main'])
    moltbot_h.start_weekly_analytics_scheduler(Settings.CHAT_IDS['main'])
    from services import jarvis_weekly
    await jarvis_weekly.install(moltbot_h._analytics_scheduler, db_manager, bot, moltbot_h._openrouter_post)
    weekly_highlight_h.start_scheduler(Settings.CHAT_IDS['main'])
    daily_prophecy_h.start_scheduler(Settings.CHAT_IDS['main'])
    if enabled("LIFE"):
        daily_prophecy_h._scheduler.add_job(life_h.archive_evening, 'cron', hour=21, minute=0,
                                             id='jarvis-diary', coalesce=True, max_instances=1)
    if autonomy:
        daily_prophecy_h._scheduler.add_job(autonomy.tick, 'interval', minutes=10,
                                             id='jarvis-life', coalesce=True, max_instances=1)
    wordle_h.start_scheduler(Settings.CHAT_IDS['main'])
    # Populate the synchronous riddle/persona flags before polling starts; otherwise
    # the first 30 seconds after a restart could miss a valid riddle answer.
    await boss_h.svc.refresh_caches(boss_h.content)
    boss_h.start_scheduler()

    # ── Register Telegram command menu ───────────────────────────────────────
    from services.command_menu import register_commands
    try:
        prompt_admins = {row["user_id"] for row in await prompt_service.list_admins()}
    except Exception:
        logging.warning("Could not load prompt menu permissions", exc_info=True)
        prompt_admins = set()
    await register_commands(bot, quote_chat(), prompt_admins)

    try:
        await bot.send_message(Settings.ADMIN_IDS[0], 'Bot restarted (aiogram v3)!')
    except Exception as error:
        logger.warning("Could not send startup notification: %s", error)
    logger.info("Starting polling...")

    try:
        await dp.start_polling(bot)
    finally:
        await redis.aclose()
        await db_manager.close_all_connections()
        logger.info("Shutdown complete")


async def main():
    try:
        await _main()
    except Exception:
        # ponytail: psycopg pool workers ignore cancellation, so a crash during
        # startup leaves asyncio.run() hanging in _cancel_all_tasks forever. The PID
        # stays alive, the dashboard monitor counts it as running and never restarts
        # it (bot was dead 4h on 2026-08-26 after an openssl/postgres upgrade).
        # Log the traceback (it is lost otherwise), flush, then hard-exit so
        # monitor_loop picks us up within 5s.
        logger.exception("Fatal error in main(), exiting for restart")
        logging.shutdown()
        os._exit(1)


if __name__ == "__main__":
    asyncio.run(main())
