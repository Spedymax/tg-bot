"""Telegram menus for players, the archive group and configured bot admins."""
import logging

from aiogram.types import (BotCommand, BotCommandScopeChat, BotCommandScopeChatMember,
                           BotCommandScopeDefault, BotCommandScopeAllPrivateChats)

from config.settings import Settings
from services.ai_budget import enabled
from services import jarvis_personality as social, jarvis_promises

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
    "tools": "Справочник администратора · группа и личка",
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
PROMPT = {
    "prompt": "Показать AI Identity",
    "setprompt": "Заменить AI Identity (адм)",
    "promptlog": "История версий Identity",
    "promptshow": "Показать версию по номеру",
    "rollback": "Откатиться на версию (адм)",
    "grant": "Дать админ-доступ (адм)",
    "revoke": "Отозвать админ-доступ",
    "admins": "Список админов промпта",
}
TOOLS = {
    "budget": "Бюджет ИИ и прогноз",
    "features": "Включённые функции Джарвиса",
    "jarvis_debug": "Модели и затраты за 30 дней",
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
    "diary": "Дневник · 0 — вечером, 1–7 — дни назад, archive — архив",
    "dream": "Сон по мотивам прошлой недели",
    "goal": "Цель месяца, прогресс и прошлый итог",
}


# Keep each command in at least one native menu. The handlers still accept
# explicit commands in their original scopes, including non-main groups.
PRIVATE_SHORTCUTS = {k for k in ADMIN if k.startswith(("mem_", "memory_"))} | {"vow_emoji", "vow_off"}
GROUP_SHORTCUTS = {k for k in OPERATIONS if k.startswith("pudge_") and k != "pudge_help"}
GROUP_SHORTCUTS.update({"analitika", "sho_tam_novogo", "court_stop", "deliver_verdict"})


def menu(archive, chat=None, *, private=False, admin=False, prompt_admin=False):
    items = {"start": PUBLIC["start"]}
    if not private and jarvis_promises.available(chat):
        items["promises"] = "Открытые договорённости и ссылки на сообщения"
        items["registry"] = "Реестр пиздежа · добавить или оспорить обещание"
    if enabled("LIFE") and (private or chat == Settings.CHAT_IDS["main"]):
        items["mission"] = "Секретное задание · join или skip" if private else "Секретки для троих · вечером итоги и голоса"
    if social.group() and (private or chat == social.group()):
        from services import jarvis_style, jarvis_ratings
        items["jarvis_me"] = "Настройки общения с Джарвисом · on, off, reset"
        if jarvis_style.active(social.group()):
            if not private and jarvis_ratings.active(chat):
                items["rate"] = "Оценить ответ Джарвиса · ответом на сообщение"
            items["jarvis_me"] += " · style — словарь · style test — голосование в личке"
    if chat is not None and chat == social.group() and enabled("LIFE"):
        items.update(LIFE)
        if social.opinions_active(chat):
            items["opinions"] = "Мнения Джарвиса · history — почему передумал"
        if enabled("PLAYER"):
            items.update({
                "jarvis_player": "Игровой профиль Джарвиса",
                "jarvis_wallet": "Жетоны, покупки и планы Джарвиса",
                "jarvis_pet": "Пиксель · питомец Джарвиса",
            })
    if not private:
        # Consent can be withdrawn after the pilot moves or games are disabled.
        items["unquote"] = "Убрать свою цитату · все свои с подтверждением"
    if chat is not None and chat == archive and any(enabled(k) for k in ("WHO", "FLASHBACKS", "LORE")):
        items["quote"] = "Разрешить свою фразу для игр и архива · ответом"
        if enabled("FLASHBACKS"):
            items["onthisday"] = "В этот день год назад · оригинал из чата"
        if enabled("WHO"):
            items["who"] = "Кто написал эту цитату?"
        if enabled("LORE"):
            items.update(LORE)
    if admin:
        items["tools"] = ADMIN["tools"]
    if private and prompt_admin:
        items.update(PROMPT)
    if private and admin:
        items.update(TOOLS)
        if social.active(social.group()):
            items["jarvis_state"] = "Настроение и отношения Джарвиса"
        if enabled("HUMOR") and social.active(social.group()):
            items["humor"] = "Юмор · growth — сравнение · review — разбор владельца"
    items.update(PUBLIC)
    items.update(GAMES)
    items.update({"court_test": "Пробное заседание"} if private else {"court": "Открыть заседание суда"})
    if admin:
        items.update(ADMIN)
        items.update(OPERATIONS)
    skip = GROUP_SHORTCUTS if private else PRIVATE_SHORTCUTS
    return [BotCommand(command=k, description=v) for k, v in items.items() if k not in skip]


def admin_guide(private):
    sections = [
        ("Память", "memory mem memory_refresh memory_pin memory_unpin memory_clear"),
        ("Записи и источники", "mem_show mem_fix mem_forget mem_run mem_lore mem_pin"),
        ("Обеты", "vow vow_emoji vow_off"),
        ("Диагностика", "trace ai_stats metrics"),
        ("Рейд", "pudge_help pudge_status pudge_stop pudge_hit pudge_finish pudge_day pudge_summary"),
        ("Управление", "admin givechar stocks_update regen_questions wordle_test"),
    ]
    if private:
        sections.append(("Запуск и тесты рейда", "pudge_start pudge_intro_test pudge_merchant_test pudge_regen_test"))
        details = ["features", "budget", "jarvis_debug"]
        if social.active(social.group()):
            details.append("jarvis_state")
            if enabled("HUMOR"):
                details.append("humor")
        sections.append(("Джарвис", " ".join(details)))
    else:
        sections.append(("Обзор чата", "sho_tam_novogo analitika"))
    text = ["<b>Инструменты администратора</b>",
            "В личке память и обеты относятся к основной группе. "
            "Для другой группы введи команду прямо в ней.",
            "В меню группы — управление рейдом, в личке — правка памяти, обеты и запуск рейда."]
    for title, commands in sections:
        # Copyable examples, never one-tap destructive actions.
        text.append(f"<b>{title}</b>\n" + "  ".join(f"<code>/{k}</code>" for k in commands.split()))
    text.append("Примеры\n<code>/mem_show 12</code> — источники записи\n"
                "<code>/mem_fix 12 новый текст</code> — исправление\n"
                "<code>/memory_pin к2</code> — закрепить второго кандидата")
    if not private:
        text.append("Открой /tools в личке для диагностики Джарвиса и тестов рейда.")
    return "\n\n".join(text)


def menus(archive, prompt_admins=()):
    yield BotCommandScopeDefault(), menu(archive)
    yield BotCommandScopeAllPrivateChats(), menu(archive, private=True)
    chats = set(Settings.CHAT_IDS.values()) | {archive, social.group()}
    for chat in sorted(c for c in chats if c and c < 0):
        yield BotCommandScopeChat(chat_id=chat), menu(archive, chat)
        for uid in Settings.ADMIN_IDS:
            yield BotCommandScopeChatMember(chat_id=chat, user_id=uid), menu(archive, chat, admin=True)
    for uid in sorted(set(Settings.ADMIN_IDS) | set(prompt_admins)):
        if uid > 0:
            yield BotCommandScopeChat(chat_id=uid), menu(
                archive, private=True, admin=uid in Settings.ADMIN_IDS, prompt_admin=uid in prompt_admins)


async def refresh_private_menu(bot, uid, prompt_admin):
    if uid <= 0:
        return
    scope = BotCommandScopeChat(chat_id=uid)
    try:
        if uid not in Settings.ADMIN_IDS and not prompt_admin:
            await bot.delete_my_commands(scope=scope)
        else:
            await bot.set_my_commands(menu(None, private=True, admin=uid in Settings.ADMIN_IDS,
                                           prompt_admin=prompt_admin), scope=scope)
    except Exception:
        log.warning("Could not refresh private command menu", exc_info=True)


async def register_commands(bot, archive, prompt_admins=()):
    failed = 0
    for scope, commands in menus(archive, prompt_admins):
        try:
            if len(commands) > 100:
                raise ValueError("Telegram menu exceeds 100 commands")
            await bot.set_my_commands(commands, scope=scope)
        except Exception as error:
            failed += 1
            log.warning("Could not register %s menu (%d commands): %s", scope.type, len(commands), error)
    log.info("Bot menu registration completed, failures=%d", failed)
