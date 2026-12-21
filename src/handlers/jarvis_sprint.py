"""Opt-in quote pool shared by /who and rare, same-chat flashbacks."""
from asyncio import sleep, to_thread
import html
import logging
import os
import random
import secrets
from time import monotonic

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from services import jarvis_ratings, quote_games, jarvis_humor, jarvis_personality, jarvis_timing, jarvis_style, jarvis_voice
from aiogram.filters import Command, StateFilter
from aiogram.methods import SendPoll
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters

from config.settings import Settings
from services.vow_service import get_vow_service, EMOJI_ONLY
from datetime import datetime, timezone
from services.ai_budget import AIBudgetService, enabled, read_key, BudgetBlocked
from services.social_decision import SocialDecisionService as Social
from services.jarvis_personality import mode as personality_mode

log = logging.getLogger(__name__)
FLAGS = ("AUTONOMY", "ECONOMY", "RAIDS", "LIFE", "PLAYER", "CALLBACKS", "DIRECTOR", "HUMOR", "LORE", "WHO", "FLASHBACKS", "SOCIAL_GATE", "BUDGET_GUARD", "KEY_GUARD", "ALLOW_GEMINI_MEDIA")

# Store references, never a second copy of the message. An edited DB row loses consent.
SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_quotes (
    chat_id bigint NOT NULL, message_id bigint NOT NULL, user_id bigint NOT NULL,
    fingerprint text NOT NULL, PRIMARY KEY(chat_id, message_id))"""
# Bind confirmation to the exact set shown, including edits and re-approvals.
QUOTE_SET = """SELECT count(*), md5(string_agg(message_id::text || ':' || xmin::text,
    ',' ORDER BY message_id)) FROM jarvis_quotes WHERE chat_id=%s AND user_id=%s"""
REMOVE_SET = f"""WITH snapshot(n,digest) AS ({QUOTE_SET})
    DELETE FROM jarvis_quotes WHERE chat_id=%s AND user_id=%s
    AND (SELECT digest FROM snapshot)=%s RETURNING message_id"""
ROTATION = """ALTER TABLE jarvis_quotes
    ADD COLUMN IF NOT EXISTS last_quiz timestamptz,
    ADD COLUMN IF NOT EXISTS last_flash timestamptz"""
COOLDOWNS = """CREATE TABLE IF NOT EXISTS jarvis_intervals (
    chat_id bigint NOT NULL, kind text NOT NULL, until_at timestamptz NOT NULL,
    PRIMARY KEY(chat_id, kind))"""
CLAIM = """INSERT INTO jarvis_intervals VALUES (%s,%s,now()+%s*interval '1 second')
    ON CONFLICT(chat_id,kind) DO UPDATE SET until_at=excluded.until_at
    WHERE jarvis_intervals.until_at<=now() RETURNING chat_id"""
ADD = """INSERT INTO jarvis_quotes (chat_id,message_id,user_id,fingerprint) SELECT chat_id,message_id,user_id,md5(message_text)
    FROM messages WHERE chat_id=%s AND message_id=%s AND user_id=%s AND message_text=%s
    ON CONFLICT(chat_id,message_id) DO UPDATE SET fingerprint=excluded.fingerprint
    WHERE jarvis_quotes.user_id=excluded.user_id RETURNING message_id"""
POOL_QUERY = """SELECT m.message_id,m.user_id,m.name,m.message_text,q.last_quiz{extra}
    FROM jarvis_quotes q JOIN messages m USING(chat_id,message_id,user_id)
    WHERE q.chat_id=%s AND md5(m.message_text)=q.fingerprint
    AND m.timestamp <= now() - %s * interval '1 day'
    AND (q.last_flash IS NULL
         OR q.last_flash < now() - interval '30 days' OR %s = 0)
    ORDER BY q.last_quiz ASC NULLS FIRST, m.timestamp DESC LIMIT 300"""
POOL = POOL_QUERY.format(extra="")
LEGENDS = POOL_QUERY.format(extra=",q.legend")


def missing_original(exc):
    error = str(exc).lower()
    return ("reply" in error or "replied" in error) and (
        "not found" in error or "invalid" in error or "deleted" in error or "not available" in error)


def emoji_only(chat_id):
    service = get_vow_service()
    vow = service.active(chat_id) if service else None
    return bool(vow and vow["kind"] == EMOJI_ONLY)


def quote_chat():
    """A pilot group replaces the main group, never shares its pool."""
    raw = os.getenv("JARVIS_QUOTE_CHAT_ID")
    if raw is None:
        return Settings.CHAT_IDS["main"]
    try:
        chat_id = int(raw)
    except ValueError:
        return None
    return chat_id if chat_id < 0 else None


def eligible(message):
    return (message.chat.type in ("group", "supergroup")
            and message.chat.id == quote_chat()
            and not getattr(message.chat, "is_forum", False)
            and message.from_user and not message.from_user.is_bot
            and not message.sender_chat)


def quiz(rows):
    authors = {r[1]: " ".join((r[2] or "").split())[:80] for r in rows}
    unique = {}
    for uid, name in authors.items():
        if name:
            unique.setdefault(name.casefold(), uid)
    if len(unique) < 2:
        return None
    owners = {}
    for _, uid, _, text, *_ in rows:
        owners.setdefault(text.casefold(), set()).add(uid)
    candidates = [r for r in rows if r[1] in unique.values() and len(owners[r[3].casefold()]) == 1]
    if not candidates:
        return None
    # Pick a random unused line first, then rotate oldest first across restarts.
    unused = [r for r in candidates if len(r) < 5 or r[4] is None]
    target = random.choice(unused) if unused else min(candidates, key=lambda row: row[4])
    others = [u for u in unique.values() if u != target[1]]
    ids = [target[1], *random.sample(others, min(3, len(others)))]
    random.shuffle(ids)
    return target, [authors[u] for u in ids], ids.index(target[1])


class JarvisSprint:
    def __init__(self, db):
        self.sql = db.execute_query_strict
        self.autonomy = None
        self.turns = jarvis_timing.Turns()
        self.director = None
        self.budget = AIBudgetService(db)
        self.router = Router()
        self.router.callback_query.register(self.trial, F.data.startswith("jtrial:"))
        self.router.message.register(self.rating_card, Command("rate"))
        self.router.callback_query.register(self.rating_vote, F.data.startswith("jrate:"))
        self.router.message.register(self.promises, Command("promises"))
        self.router.message.register(self.tools, Command("tools"))
        self.router.message.register(self.admin, Command("humor", "budget", "features", "jarvis_debug"))
        self.withdrawals = {}
        self.router.callback_query.register(self.withdraw, F.data.startswith("junq:"))
        self.router.message.register(self.quote, Command("quote", "unquote"))
        if enabled("LORE"):
            self.router.message.register(self.archive, StateFilter(None),
                                         Command("finish", "legend", "lore", "origin", "define", "dict", "iceberg"))
        self.router.message.register(self.onthisday, StateFilter(None), Command("onthisday"))
        self.router.message.register(self.who, StateFilter(None), Command("who"))
        if enabled("WHO") or enabled("FLASHBACKS") or enabled("LORE"):
            self.router.edited_message.register(self.revoke_edit)

    async def revoke_edit(self, m):
        if not eligible(m):
            return
        await self.sql(
            "DELETE FROM jarvis_quotes WHERE chat_id=%s AND message_id=%s AND user_id=%s",
            (m.chat.id, m.message_id, m.from_user.id))

    async def setup(self):
        if enabled("DIRECTOR"):
            await self.sql(COOLDOWNS)
        if enabled("WHO") or enabled("FLASHBACKS") or enabled("LORE"):
            await self.sql(SCHEMA)
            await self.sql(ROTATION)
            if enabled("FLASHBACKS"):
                await self.sql(quote_games.ANNIVERSARY_SCHEMA)
            if not enabled("DIRECTOR"):
                await self.sql(COOLDOWNS)
            if enabled("LORE"):
                await self.sql(quote_games.TITLE)
                await self.sql(quote_games.DEFINITION)

    async def rating_card(self, m):
        if (m.chat.type != "supergroup" or not m.from_user or m.from_user.is_bot or m.sender_chat
                or m.forward_origin or m.via_bot or not jarvis_ratings.active(m.chat.id)):
            return
        if emoji_only(m.chat.id):
            return await m.answer("🤐")
        source = m.reply_to_message
        if not source or source.chat.id != m.chat.id:
            return await m.answer("Ответь /rate на сообщение Джарвиса.")
        mid = source.message_id
        if not await self.sql(jarvis_ratings.ONE, (m.chat.id, m.from_user.id, mid)):
            return await m.answer("Оценка доступна участникам стиля для ответов на учтённые реплики за 30 дней.")
        buttons = [InlineKeyboardButton(text=label, callback_data=f"jrate:{mid}:{key}")
                   for key, label in (*jarvis_ratings.LABELS.items(), ("clear", "↩ Снять оценку"))]
        markup = InlineKeyboardMarkup(inline_keyboard=[buttons[i:i+2] for i in range(0, len(buttons), 2)])
        await m.answer("Как ответил Джарвис? У каждого один голос, можно поменять. "
                       "Владелец увидит причины без имён.",
                       reply_parameters=ReplyParameters(message_id=mid), reply_markup=markup, protect_content=True)

    async def rating_vote(self, call):
        if (not call.message or call.message.chat.type != "supergroup" or call.from_user.is_bot
                or not jarvis_ratings.active(call.message.chat.id)):
            return await call.answer("Оценки недоступны.")
        text = await jarvis_ratings.rate(self.sql, call.message.chat.id, call.from_user.id, call.data)
        await call.answer(text)

    async def promises(self, m):
        from services import jarvis_promises
        if (m.chat.type != "supergroup" or not m.from_user or m.from_user.is_bot
                or m.sender_chat or not jarvis_promises.available(m.chat.id)):
            return
        parts = m.text.split(maxsplit=1)
        arg = parts[1] if len(parts) == 2 else "1"
        if not (arg.isascii() and arg.isdigit() and len(arg) <= 5 and int(arg) > 0):
            return await m.answer("Укажи номер страницы, например /promises 2.")
        try:
            text = await jarvis_promises.render(self.sql, m.chat.id, int(arg))
        except Exception:
            log.exception("Promise list unavailable")
            return await m.answer("Сейчас не могу проверить договорённости. Попробуй позже.")
        await m.answer(text, parse_mode="HTML", disable_web_page_preview=True)

    async def tools(self, m):
        from services.command_menu import admin_guide
        if (not m.from_user or m.from_user.is_bot or m.sender_chat
                or m.from_user.id not in Settings.ADMIN_IDS):
            return
        await m.answer(admin_guide(m.chat.type == "private"), parse_mode="HTML")

    @staticmethod
    def trial_buttons(buttons):
        if buttons:
            return InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=label, callback_data=data) for label, data in buttons]])

    async def trial(self, call):
        from services import jarvis_trials
        user = call.from_user
        chat = jarvis_personality.group()
        if (not call.message or not chat or call.message.chat.type != "private" or user.is_bot
                or call.message.chat.id != user.id or user.id != Settings.MAX_ID
                or user.id not in Settings.ADMIN_IDS):
            return await call.answer("Решение доступно владельцу в личке.")
        if not await jarvis_trials.decide(self.sql, chat, user.id, call.data):
            return await call.answer("Карточка устарела. Открой /humor growth.")
        await call.answer("Решение сохранено.")
        latest = await self.sql(jarvis_trials.LATEST, (chat,))
        text, buttons = jarvis_trials.card(latest[0])
        await call.message.edit_text(text+"\n\nОтчёт — /humor growth", reply_markup=self.trial_buttons(buttons))

    async def admin(self, m):
        if m.chat.type != "private" or not m.from_user or m.from_user.id not in Settings.ADMIN_IDS:
            return
        flags = "\n".join(f"{key} — {'вкл' if enabled(key) else 'выкл'}" for key in FLAGS)
        flags += f"\nPERSONALITY — {personality_mode()}"
        flags += f"\nVOICE — {jarvis_voice.mode(jarvis_personality.group())}"
        if m.text.startswith("/humor"):
            chat = jarvis_personality.group()
            if not enabled("HUMOR") or not jarvis_personality.active(chat):
                return await m.answer("Анализ юмора выключен.")
            args = m.text.split()[1:]
            if args[:1] == ["review"]:
                if m.from_user.id != Settings.MAX_ID or m.chat.id != Settings.MAX_ID:
                    return await m.answer("Разбор доступен только владельцу.")
                if not jarvis_ratings.active(chat):
                    return await m.answer("Оценки отключены.")
                raw = args[1] if len(args) == 2 else "1"
                if len(args) > 2 or not (raw.isascii() and raw.isdigit() and len(raw)<=5 and int(raw)>0):
                    return await m.answer("Пример — /humor review 2.")
                rows = await self.sql(jarvis_ratings.READ, (chat,))
                return await m.answer(jarvis_ratings.report(rows, chat, int(raw)), parse_mode="HTML",
                                      protect_content=True, disable_web_page_preview=True)
            if args == ["growth"]:
                if jarvis_voice.mode(chat) == "off":
                    return await m.answer("Для сравнения нужен активный режим стиля и голоса.")
                from services import jarvis_growth
                if m.from_user.id == Settings.MAX_ID and m.chat.id == Settings.MAX_ID:
                    report, buttons = await jarvis_growth.dashboard(self.sql, chat)
                    return await m.answer(report, protect_content=True, reply_markup=self.trial_buttons(buttons))
                return await m.answer(await jarvis_growth.overview(self.sql, chat), protect_content=True)
            result = await jarvis_humor.read(self.sql, chat)
            report = result.report()
            try:
                replies = await self.sql(jarvis_humor.BREAKDOWN, (chat,))
                report += "\n\n" + jarvis_humor.breakdown(replies) + "\n"
            except Exception:
                log.warning("Humor breakdown unavailable", exc_info=True)
                report += "\nРазбивка по приёмам временно недоступна."
            if jarvis_style.active(chat):
                try:
                    context = await self.sql(jarvis_humor.CONTEXT, (chat,))
                    report += "\n" + jarvis_humor.context_report(context)
                except Exception:
                    log.warning("Humor context unavailable")
                    report += "\nНаблюдения за продолжениями временно недоступны."
            if jarvis_voice.mode(chat) != "off":
                try:
                    rows = await self.sql(jarvis_voice.WINDOW, (chat,))
                    counts = await to_thread(jarvis_voice.adoption, rows)
                    report += "\n" + jarvis_voice.report(counts)
                except Exception:
                    log.warning("Voice adoption unavailable")
                    report += "\nСравнение выражений временно недоступно."
            return await m.answer(report)
        if m.text.startswith("/jarvis_debug"):
            rows = await self.sql(
                """SELECT final_model, COUNT(*), ROUND(SUM(cost_usd)::numeric, 4)
                   FROM llm_traces WHERE kind='persona' AND chat_id=%s
                     AND created_at >= NOW()-INTERVAL '30 days'
                   GROUP BY final_model ORDER BY MAX(created_at) DESC LIMIT 6""",
                (Settings.CHAT_IDS["main"],))
            models = "\n".join(f"{html.escape(name or 'без модели')} · {count} · ${cost or 0}"
                               for name, count, cost in rows)
            return await m.answer("Основная группа · персона за 30 дней\n" +
                                  (models or "Нет трассировок") + "\n" + flags)
        if m.text.startswith("/features"):
            if self.autonomy:
                try:
                    flags += "\n" + await self.autonomy.usage()
                except Exception:
                    log.warning("Initiative diagnostics unavailable", exc_info=True)
                    flags += "\nИстория инициатив временно недоступна."
            elif enabled("AUTONOMY"):
                flags += "\nФоновая жизнь не запущена. Проверь LIFE, DIRECTOR и группу."
            return await m.answer(flags)
        try:
            now = datetime.now(timezone.utc)
            report = await self.budget.report(now)
        except Exception:
            log.exception("Budget report unavailable")
            return await m.answer("Нет данных бюджета. Проверь журнал и JARVIS_MONTHLY_USD.")
        try:
            routed, details = await self.budget.breakdown(now)
        except Exception:
            log.warning("Budget breakdown unavailable", exc_info=True)
            routed, details = None, "Разбивка по задачам недоступна."
        try:
            usage = await read_key()
            key = usage.render()
            if routed is not None:
                key += (f"\nКлюч минус OR в журнале ${usage.monthly-routed:+.2f}. "
                        "Разница не атрибутирована. Суммы не складывать.")
        except BudgetBlocked:
            key = "Расход по ключу OpenRouter недоступен."
        if not enabled("KEY_GUARD"):
            key += "\nБлокировка по расходу ключа выключена."
        if not enabled("KEY_GUARD") or enabled("ALLOW_GEMINI_MEDIA"):
            key += "\nПрямые вызовы Gemini для медиа не входят в расход ключа."
        await m.answer("\n".join((report.render(), details, key, flags)))

    async def confirm_withdrawal(self, m):
        key = (m.chat.id, m.from_user.id)
        count, digest = (await self.sql(QUOTE_SET, key))[0]
        if not count:
            return await m.answer("У тебя нет разрешённых цитат в этом чате.")
        now = monotonic()
        self.withdrawals = {k: v for k, v in self.withdrawals.items() if v[0] > now}
        token = secrets.token_hex(10)
        self.withdrawals[key] = (now + 300, token, digest)
        buttons = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Убрать все мои", callback_data="junq:yes:" + token),
            InlineKeyboardButton(text="Отмена", callback_data="junq:no:" + token),
        ]])
        await m.answer(f"Твоих цитат в этом чате — {count}. Убрать их вместе с легендами "
                       "и определениями из будущих игр и флешбэков? История чата останется. "
                       "Кнопки действуют 5 минут.", reply_markup=buttons)

    async def withdraw(self, callback):
        parts = callback.data.split(":")
        if (not callback.message or len(parts) != 3 or parts[1] not in ("yes", "no")):
            return await callback.answer("Запрос недоступен.")
        key = (callback.message.chat.id, callback.from_user.id)
        pending = self.withdrawals.get(key)
        if not pending or pending[1] != parts[2] or pending[0] <= monotonic():
            return await callback.answer("Это чужой или устаревший запрос. Используй /unquote.")
        # Consume before the first await so concurrent button clicks can't race.
        del self.withdrawals[key]
        text = "Отменено. Все цитаты сохранены."
        if parts[1] == "yes":
            try:
                removed = await self.sql(REMOVE_SET, key + key + (pending[2],))
            except Exception:
                log.warning("Quote withdrawal result unknown", exc_info=True)
                return await callback.answer("Не удалось проверить результат. Повтори /unquote.", show_alert=True)
            text = (f"Убрано из будущих игр и флешбэков — {len(removed)}." if removed else
                    "Список изменился. Ничего не удалено. Проверь /unquote ещё раз.")
        await callback.answer(text, show_alert=True)
        try:
            await callback.message.edit_text(text)
        except TelegramBadRequest:
            log.info("Withdrawal prompt is no longer editable")

    async def quote(self, m):
        if not m.from_user or m.from_user.is_bot or m.sender_chat or m.chat.type not in ("group", "supergroup"):
            return
        src = m.reply_to_message
        if m.text.startswith("/unquote"):
            # Allow the original author to withdraw even after a pilot ends.
            if m.chat.id != quote_chat() or not (enabled("WHO") or enabled("FLASHBACKS") or enabled("LORE")):
                tables = await self.sql("SELECT to_regclass('jarvis_quotes')")
                if not tables or not tables[0][0]:
                    return await m.answer("Нет доступного архива цитат. Попробуй позже.")
            if not src:
                return await self.confirm_withdrawal(m)
            if not src.from_user or src.from_user.id != m.from_user.id:
                return await m.answer("Убрать можно только свои цитаты.")
            removed = await self.sql(
                """DELETE FROM jarvis_quotes WHERE chat_id=%s AND user_id=%s
                   AND message_id=%s RETURNING message_id""",
                (m.chat.id, m.from_user.id, src.message_id))
            return await m.answer(f"Убрано из будущих игр и флешбэков: {len(removed)}.")
        if not eligible(m) or not (enabled("WHO") or enabled("FLASHBACKS") or enabled("LORE")):
            return
        if (not src or not src.from_user or src.from_user.id != m.from_user.id
                or src.chat.id != m.chat.id or src.forward_origin or src.sender_chat
                or not 12 <= len(src.text or "") <= 125 or Social.quiet(src.text)
                or src.has_protected_content):
            return await m.answer("Ответь /quote на свою обычную фразу (12–125 знаков) для игр и флешбэков.")
        added = await self.sql(ADD, (m.chat.id, src.message_id, m.from_user.id, src.text))
        if not added and enabled("FLASHBACKS"):
            day = src.date.astimezone(quote_games.KYIV).date()
            if day.year == m.date.astimezone(quote_games.KYIV).year - 1:
                archived = await self.sql(quote_games.ARCHIVE_ONLY, (
                    m.chat.id, src.message_id, m.from_user.id, src.text, day, m.chat.id, src.message_id))
                if archived:
                    return await m.answer("Сохранил ссылку только для /onthisday. "
                                          "Убрать — /unquote ответом на оригинал.")
        diary_note = (" Тема может попасть в дневник и сон без цитирования."
                      if enabled("LIFE") and enabled("FLASHBACKS") and m.chat.id == jarvis_personality.group() else "")
        await m.answer("В игре и флешбэках!" + diary_note + " Убрать — /unquote ответом на оригинал."
                       if added else "Не нашёл исходную фразу в истории.")

    async def onthisday(self, m):
        if not enabled("FLASHBACKS") or not eligible(m):
            return
        chat = m.chat.id
        if emoji_only(chat):
            return await m.answer("🤐⏳")
        day = quote_games.anniversary(m.date)
        if day is None:
            return await m.answer("Год назад 29 февраля не было. У календаря выходной 🗓")
        params = quote_games.anniversary_params(chat, day)
        rows = await self.sql(quote_games.ON_THIS_DAY, params)
        unavailable = False
        for row in rows:
            mid, uid, _ = row
            if jarvis_personality.active(chat) and personality_mode() == "inject":
                if await self.sql(jarvis_personality.PAUSE, (chat, uid)):
                    continue
            # Recheck the permission and fingerprint after any intervening awaits.
            if row not in await self.sql(quote_games.ON_THIS_DAY, params):
                continue
            try:
                return await m.answer(
                    f"📼 {day:%d.%m.%Y} · Ровно год назад. Кто помнит, чем это закончилось?",
                    reply_parameters=ReplyParameters(message_id=mid, allow_sending_without_reply=False),
                    protect_content=True)
            except TelegramBadRequest as exc:
                if not missing_original(exc):
                    raise
                unavailable = True
        if unavailable:
            return await m.answer("За этот день остались ссылки, но оригиналы в Telegram недоступны.")
        await m.answer(f"За {day:%d.%m.%Y} нет доступных цитат. Найди свою фразу за тот день "
                       "и ответь на неё /quote, затем повтори /onthisday.")

    async def who(self, m):
        if not enabled("WHO") or not eligible(m):
            return
        if emoji_only(m.chat.id):
            return await m.answer("🤐⏳")
        game = quiz(await self.sql(POOL, (m.chat.id, 0, 0)))
        if not game:
            return await m.answer("Нужны разные фразы двух авторов с разными именами. Каждый может ответить /quote на свою фразу для игр и флешбэков.")
        target, options, index = game
        await self.poll(m, f"Кто это написал? «{target[3]}»", options, index, [target])

    async def archive(self, m):
        if not enabled("LORE") or not eligible(m):
            return
        if emoji_only(m.chat.id):
            return await m.answer("🤐⏳")
        parts = m.text.split(maxsplit=1)
        cmd = parts[0].split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""
        chat = m.chat.id
        if cmd == "/finish":
            game = quote_games.continuation(await self.sql(POOL, (chat, 0, 0)))
            if not game:
                return await m.answer("Нужны две разные фразы от 5 слов с разными концовками. "
                                      "Ответь /quote на каждую свою фразу, можно играть одному.")
            start, options, index, rows = game
            return await self.poll(m, f"Чем закончилось? «{start} …»", options, index, rows)
        if cmd in ("/iceberg", "/dict"):
            if cmd == "/iceberg":
                text = quote_games.iceberg(await self.sql(quote_games.ICEBERG, (chat,)))
            else:
                text = quote_games.dictionary(await self.sql(quote_games.DICTIONARY, (chat, arg)))
            return await m.answer(text, parse_mode=None, protect_content=True)
        if cmd in ("/legend", "/define"):
            defining = cmd == "/define"
            src = m.reply_to_message
            if (not src or src.chat.id != chat or not src.from_user or src.from_user.id != m.from_user.id
                    or src.sender_chat or src.forward_origin or src.has_protected_content or not src.text
                    or not 2 <= len(arg) <= (125 if defining else 48) or not arg.isprintable() or Social.quiet(arg)):
                if defining:
                    return await m.answer("Ответь /define Значение на оригинал своей легенды из /lore (2–125 знаков).")
                return await m.answer("Ответь /legend Название на свою фразу из /quote. "
                                      "Название попадёт в /lore, /origin покажет оригинал.")
            params = (arg, chat, src.message_id, m.from_user.id, src.text)
            if defining:
                saved = await self.sql(quote_games.DEFINE, params)
                return await m.answer("Значение в /dict. Убрать вместе с цитатой — /unquote ответом на оригинал."
                                      if saved else "Сначала добавь свою фразу через /quote и /legend Название.")
            saved = await self.sql(quote_games.NAME, params)
            return await m.answer("Легенда в /lore! Добавить в /dict — /define Значение. Убрать вместе с цитатой — /unquote ответом на оригинал."
                                  if saved else "Сначала ответь /quote на свою фразу.")
        if cmd == "/origin" and not (arg.isascii() and arg.isdigit() and len(arg) <= 10):
            return await m.answer("Укажи номер из /lore, например /origin 42.")
        mid = int(arg) if cmd == "/origin" else None
        rows = await self.sql(quote_games.INDEX, (chat, mid, mid))
        if mid is None:
            titles = "\n".join(f"{key} · {html.escape(title)}" for key, title in rows)
            return await m.answer("📜 Легенды чата\n" + (titles or "Пока пусто.") +
                                  "\n/origin номер — оригинал. Добавить — /quote, затем /legend Название "
                                  "ответом на ту же свою фразу. /iceberg — по возрасту, /dict — словарь.", parse_mode="HTML", protect_content=True)
        if rows:
            try:
                return await m.answer("Вот тот самый момент 👆", reply_parameters=ReplyParameters(
                    message_id=mid, allow_sending_without_reply=False))
            except TelegramBadRequest as exc:
                if not missing_original(exc):
                    raise
        await m.answer("Оригинал недоступен.")

    async def poll(self, m, question, options, index, rows):
        if self.director:
            if not await self.director.allow(m.chat.id):
                return await m.answer("Сейчас очередь другой игры. Попробуй чуть позже.")
        elif not await self.sql(CLAIM, (m.chat.id, "who", 60)):
            return
        if not await quote_games.validate(self.sql, m.chat.id, rows, index if len(rows) > 1 else 0):
            return
        correct = ({"correct_option_ids": [index]} if "correct_option_ids" in SendPoll.model_fields
                   else {"correct_option_id": index})
        await m.answer_poll(question=question, options=options,
                            type="quiz", is_anonymous=True, open_period=45,
                            protect_content=True, **correct)

    async def flashback(self, m):
        if not enabled("FLASHBACKS") or not eligible(m) or m.reply_to_message or jarvis_timing.hold_reason([m.text]):
            return False
        if not self.turns.current(m.chat.id, m.message_id) or emoji_only(m.chat.id):
            return False
        recent = await self.sql(
            "SELECT message_text FROM messages WHERE chat_id=%s ORDER BY timestamp DESC LIMIT 5",
            (m.chat.id,))
        if recent and jarvis_timing.hold_reason([row[0] for row in recent]):
            return False
        callbacks = enabled("LORE") and enabled("CALLBACKS")
        rows = await self.sql(LEGENDS if callbacks else POOL, (m.chat.id, 7, 7))
        legend = quote_games.callback(m.text, rows) if callbacks else None
        target = legend or Social.match(m.text, rows)
        if not target or Social.quiet(target[3]):
            return False
        if self.director and not await self.director.allow(m.chat.id, reserve=False):
            return False
        # Wait only for a matching flashback, never for a direct request.
        await sleep(jarvis_timing.FLASH_WAIT)
        if not self.turns.current(m.chat.id, m.message_id) or emoji_only(m.chat.id):
            return False
        if jarvis_personality.active(m.chat.id) and personality_mode() == "inject":
            if await self.sql(jarvis_personality.PAUSE, (m.chat.id, target[1])):
                if self.autonomy:
                    await self.autonomy.skip("author")
                return False
        cooldown = (CLAIM, (m.chat.id, "flash", 86400))
        if self.autonomy:
            reservation = await self.autonomy.permit(m.chat.id, "flash", cooldown=cooldown, trigger=m.message_id)
            if not reservation:
                return False
        else:
            if not await jarvis_timing.still_current(self.sql, m.chat.id, m.message_id):
                return False
            if not await self.sql(*cooldown):
                return False
        claimed = await self.sql(
            "UPDATE jarvis_quotes SET last_flash=now() WHERE chat_id=%s AND message_id=%s "
            "AND fingerprint=md5(%s) AND (SELECT message_id FROM messages WHERE chat_id=%s "
            "ORDER BY timestamp DESC,id DESC LIMIT 1)=%s RETURNING message_id",
            (m.chat.id, target[0], target[3], m.chat.id, m.message_id))
        if not claimed or not self.turns.current(m.chat.id, m.message_id):
            if self.autonomy:
                await self.autonomy.finish(reservation, "cancelled")
                await self.autonomy.skip("quote")
            return False
        line = random.choice((
            "Продлеваем на второй сезон? 🍿",
            "А ведь пилотная серия была документальной.",
            "Я надеялся, что авторы закрыли эту сюжетную линию. Зря.",
        )) if legend else "Кажется, я уже видел эту серию 👀"
        request = m.answer(line, reply_parameters=ReplyParameters(
            message_id=target[0], allow_sending_without_reply=False))
        if self.autonomy:
            await self.autonomy.deliver(reservation, request)
        else:
            await request
        return True
