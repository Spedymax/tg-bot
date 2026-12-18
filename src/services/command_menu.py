"""Telegram menus for players, the archive group and configured bot admins."""
import logging

from aiogram.types import (BotCommand, BotCommandScopeChat, BotCommandScopeChatMember,
                           BotCommandScopeDefault, BotCommandScopeAllPrivateChats)

from config.settings import Settings
from services.ai_budget import enabled
from services import jarvis_personality as social

log = logging.getLogger(__name__)

PUBLIC = {
    "start": "Профиль / начать игру",
    "pisunchik": "Прокачать писунчик",
    "leaderboard": "Таблица лидеров",
    "shop": "Магазин предметов",
    "items": "Мой инвентарь",
    "kazik": "Казино",
    "roll": "Бросить кубик",
    "trivia": "Запустить викторину",
    "pet": "Мой питомец",
    "danetka": "Загадать данетку",
    "sdayus": "Сдаться в данетке",
    "anekdot": "Случайный анекдот",
    "wordle": "Статус Wordle дня",
    "dungeon": "Данж дня: 10 комнат и мини-пуджик",
    "event": "Поставить ивент/напоминание",
    "events": "Список ивентов",
    "event_del": "Удалить ивент по номеру",
    "context_reset": "Сбросить краткосрочный контекст чата",
    "reasoning": "Глубина раздумий: minimal/low/medium/high (сброс на minimal через 3ч тишины)",
}

ADMIN = {
    "wordle_test": "Тестовая ссылка в личку (адм)",
    "vow": "Обет бота: /vow_emoji [дни] [текст] — всё в чат только эмодзи, /vow_off",
    "memory": "Показать память чата (адм)",
    "memory_refresh": "Пересобрать память чата (адм)",
    "memory_clear": "Стереть память: rolling | lore | all (адм)",
    "memory_pin": "Закрепить легенду: текст или к<номер> (адм)",
    "memory_unpin": "Открепить легенду по номеру (адм)",
    "trace": "Как собран последний ответ Джарвиса (адм)",
    "ai_stats": "Сводка AI за N дней: /ai_stats 3 (адм)",
    "mem": "Память v2: /mem, /mem Юра, /mem all (адм)",
    "mem_show": "Память v2: источники записи — /mem_show id (адм)",
    "mem_forget": "Память v2: забыть запись — /mem_forget id (адм)",
    "mem_fix": "Память v2: исправить — /mem_fix id текст (адм)",
    "mem_run": "Память v2: разобрать новые сообщения сейчас (адм)",
    "mem_lore": "Кандидаты в легенды с упоминаниями (адм)",
    "mem_pin": "Закрепить кандидата в легенды — /mem_pin id (адм)",
    "sho_tam_novogo": "Что нового в чате (адм)",
    "analitika": "Аналитика за неделю (адм)",
}

GAMES = {
    "new": "Что нового в боте",
    "cancel": "Отменить текущее действие",
    "vor": "Использовать вора",
    "smazka": "Использовать смазку",
    "krystalnie_ballzzz": "Использовать кристальные яйца",
    "masturbator": "Использовать мастурбатор",
    "zelie_pisunchika": "Использовать зелье",
    "pisunchik_potion_small": "Малое зелье",
    "pisunchik_potion_medium": "Среднее зелье",
    "pisunchik_potion_large": "Большое зелье",
    "statuetki": "Коллекция статуэток",
    "statuetki_shop": "Магазин статуэток",
    "characteristics": "Мои характеристики",
    "upgrade_char": "Улучшить характеристику",
    "current_stocks": "Курсы акций",
    "my_stocks": "Мой портфель",
    "buy_stocks": "Купить акции",
    "sell_stocks": "Продать акции",
    "casino_app": "Открыть казино в личке с ботом",
    "casino_status": "Статус казино",
    "correct_answers": "Правильные ответы викторины",
    "furrypics": "Случайная картинка",
    "piratik": "Пиратская песня",
    "otsos": "Выбрать соперника",
    "peremoga": "Праздновать перемогу · 5 сообщений",
    "zrada": "Объявить зраду · 5 сообщений",
    "prosipaisya": "Разбудить Бодю · 4 упоминания",
    "court_stop": "Прервать заседание",
    "deliver_verdict": "Повторить вынесение приговора",
}
OPERATIONS = {
    "admin": "Панель администратора",
    "metrics": "Метрики бота",
    "givechar": "Выдать характеристику",
    "stocks_update": "Обновить курсы акций",
    "regen_questions": "Пополнить запас вопросов",
    "vow_emoji": "Включить обет эмодзи",
    "vow_off": "Снять обет",
    "pudge_status": "Состояние рейда",
    "pudge_stop": "Остановить рейд",
    "pudge_hit": "Нанести урон боссу",
    "pudge_finish": "Завершить рейд",
    "pudge_day": "Сменить день рейда",
    "pudge_summary": "Сводка рейда",
    "pudge_help": "Команды рейда",
}
TOOLS = {
    "prompt": "Показать AI Identity",
    "setprompt": "Заменить AI Identity (адм)",
    "promptlog": "История версий Identity",
    "promptshow": "Показать версию по номеру",
    "rollback": "Откатиться на версию (адм)",
    "grant": "Дать админ-доступ (адм)",
    "revoke": "Отозвать админ-доступ",
    "admins": "Список админов промпта",
    "budget": "Бюджет ИИ и прогноз",
    "features": "Включённые функции Джарвиса",
    "jarvis_debug": "Модели и затраты за 30 дней",
    "jarvis_state": "Настроение и отношения Джарвиса",
    "pudge_start": "Создать рейд",
    "pudge_intro_test": "Проверить вступление рейда",
    "pudge_merchant_test": "Проверить торговца",
    "pudge_regen_test": "Проверить восстановление",
}
LORE = {
    "finish": "Угадай продолжение цитаты",
    "lore": "Легенды чата",
    "legend": "Назвать свою цитату · ответом с названием",
    "origin": "Найти оригинал легенды по номеру",
    "iceberg": "Айсберг легенд чата",
    "dict": "Словарь чата · можно указать слово",
    "define": "Добавить значение ответом на свою легенду",
}
LIFE = {
    "case": "Дело дня · вычислить виновника по показаниям",
    "job": "Профессия Джарвиса на этой неделе",
    "diary": "Дневник Джарвиса · от 1 до 7 дней назад",
    "dream": "Сон Джарвиса за неделю",
    "goal": "Цель месяца и прогресс",
}


def menu(archive, chat=None, *, private=False, admin=False):
    items = {"start": PUBLIC["start"]}
    if private or (chat is not None and chat == social.group()):
        from services import jarvis_style
        items["jarvis_me"] = "Настройки общения с Джарвисом · on, off, reset"
        if jarvis_style.active(social.group()):
            items["jarvis_me"] += " · style — словарь чата"
    if chat is not None and chat == social.group() and enabled("LIFE"):
        items.update(LIFE)
        if enabled("PLAYER"):
            items.update({
                "jarvis_player": "Игровой профиль Джарвиса",
                "jarvis_wallet": "Баланс и история жетонов Джарвиса",
                "jarvis_pet": "Пиксель · питомец Джарвиса",
            })
    if chat is not None and chat == archive and any(enabled(k) for k in ("WHO", "FLASHBACKS", "LORE")):
        items["quote"] = "Разрешить свою фразу для игр · ответом"
        items["unquote"] = "Убрать свою цитату · все свои с подтверждением"
        if enabled("WHO"):
            items["who"] = "Кто написал эту цитату?"
        if enabled("LORE"):
            items.update(LORE)
    if private and admin:
        items.update(TOOLS)
        if enabled("HUMOR") and social.active(social.group()):
            items["humor"] = "Какие шутки зашли за неделю"
    items.update(PUBLIC)
    items.update(GAMES)
    items.update({"court_test": "Пробное заседание"} if private else {"court": "Открыть заседание суда"})
    if admin:
        items.update(ADMIN)
        items.update(OPERATIONS)
    return [BotCommand(command=k, description=v) for k, v in items.items()]


def menus(archive):
    yield BotCommandScopeDefault(), menu(archive)
    yield BotCommandScopeAllPrivateChats(), menu(archive, private=True)
    chats = set(Settings.CHAT_IDS.values()) | {archive, social.group()}
    for chat in sorted(c for c in chats if c and c < 0):
        yield BotCommandScopeChat(chat_id=chat), menu(archive, chat)
        for uid in Settings.ADMIN_IDS:
            yield BotCommandScopeChatMember(chat_id=chat, user_id=uid), menu(archive, chat, admin=True)
    for uid in Settings.ADMIN_IDS:
        yield BotCommandScopeChat(chat_id=uid), menu(archive, private=True, admin=True)


async def register_commands(bot, archive):
    for scope, commands in menus(archive):
        try:
            await bot.set_my_commands(commands, scope=scope)
        except Exception as error:
            log.warning("Could not register %s menu (%d commands): %s", scope.type, len(commands), error)
    log.info("Bot commands registered")
