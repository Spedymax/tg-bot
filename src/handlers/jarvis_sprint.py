"""Opt-in quote pool shared by /who and rare, same-chat flashbacks."""
import html
import logging
import os
import random

from aiogram import Router
from aiogram.filters import Command, StateFilter
from aiogram.methods import SendPoll
from aiogram.types import ReplyParameters

from config.settings import Settings
from services.vow_service import get_vow_service, EMOJI_ONLY
from services.ai_budget import AIBudgetService, enabled, read_key, BudgetBlocked
from services.social_decision import SocialDecisionService as Social
from services.jarvis_personality import mode as personality_mode

log = logging.getLogger(__name__)
FLAGS = ("WHO", "FLASHBACKS", "SOCIAL_GATE", "BUDGET_GUARD", "KEY_GUARD", "ALLOW_GEMINI_MEDIA")

# Store references, never a second copy of the message. An edited DB row loses consent.
SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_quotes (
    chat_id bigint NOT NULL, message_id bigint NOT NULL, user_id bigint NOT NULL,
    fingerprint text NOT NULL, PRIMARY KEY(chat_id, message_id))"""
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
POOL = """SELECT m.message_id,m.user_id,m.name,m.message_text,q.last_quiz
    FROM jarvis_quotes q JOIN messages m USING(chat_id,message_id,user_id)
    WHERE q.chat_id=%s AND md5(m.message_text)=q.fingerprint
    AND m.timestamp <= now() - %s * interval '1 day'
    AND (q.last_flash IS NULL
         OR q.last_flash < now() - interval '30 days' OR %s = 0)
    ORDER BY q.last_quiz ASC NULLS FIRST, m.timestamp DESC LIMIT 300"""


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
        self.budget = AIBudgetService(db)
        self.router = Router()
        self.router.message.register(self.admin, Command("budget", "features", "jarvis_debug"))
        self.router.message.register(self.quote, Command("quote", "unquote"))
        self.router.message.register(self.who, StateFilter(None), Command("who"))
        if enabled("WHO") or enabled("FLASHBACKS"):
            self.router.edited_message.register(self.revoke_edit)

    async def revoke_edit(self, m):
        if not eligible(m):
            return
        await self.sql(
            "DELETE FROM jarvis_quotes WHERE chat_id=%s AND message_id=%s AND user_id=%s",
            (m.chat.id, m.message_id, m.from_user.id))

    async def setup(self):
        if enabled("WHO") or enabled("FLASHBACKS"):
            await self.sql(SCHEMA)
            await self.sql(ROTATION)
            await self.sql(COOLDOWNS)

    async def admin(self, m):
        if m.chat.type != "private" or not m.from_user or m.from_user.id not in Settings.ADMIN_IDS:
            return
        flags = "\n".join(f"{key} — {'вкл' if enabled(key) else 'выкл'}" for key in FLAGS)
        flags += f"\nPERSONALITY — {personality_mode()}"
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
            return await m.answer(flags)
        try:
            report = await self.budget.report()
        except Exception:
            log.exception("Budget report unavailable")
            return await m.answer("Нет данных бюджета. Проверь журнал и JARVIS_MONTHLY_USD.")
        try:
            usage = await read_key()
            key = (usage.render() + f"\nКлюч минус журнал: ${usage.monthly-report.spent:+.2f}."
                   + " Суммы могут пересекаться, складывать их нельзя.")
        except BudgetBlocked:
            key = "Расход по ключу OpenRouter недоступен."
        if enabled("KEY_GUARD") and enabled("ALLOW_GEMINI_MEDIA"):
            key += "\nGemini для медиа оплачивается отдельно от OpenRouter."
        await m.answer(report.render() + "\n" + key + "\n" + flags)

    async def quote(self, m):
        if not m.from_user or m.from_user.is_bot or m.sender_chat or m.chat.type not in ("group", "supergroup"):
            return
        src = m.reply_to_message
        if m.text.startswith("/unquote"):
            # Allow the original author to withdraw even after a pilot ends.
            if m.chat.id != quote_chat() or not (enabled("WHO") or enabled("FLASHBACKS")):
                tables = await self.sql("SELECT to_regclass('jarvis_quotes')")
                if not tables or not tables[0][0]:
                    return
            if src and (not src.from_user or src.from_user.id != m.from_user.id):
                return await m.answer("Убрать можно только свои цитаты.")
            removed = await self.sql(
                """DELETE FROM jarvis_quotes WHERE chat_id=%s AND user_id=%s
                   AND (%s::bigint IS NULL OR message_id=%s) RETURNING message_id""",
                (m.chat.id, m.from_user.id, src.message_id if src else None,
                 src.message_id if src else None))
            return await m.answer(f"Убрано из будущих игр и флешбэков: {len(removed)}.")
        if not eligible(m) or not (enabled("WHO") or enabled("FLASHBACKS")):
            return
        if (not src or not src.from_user or src.from_user.id != m.from_user.id
                or src.chat.id != m.chat.id or src.forward_origin or src.sender_chat
                or not 12 <= len(src.text or "") <= 125 or Social.quiet(src.text)
                or src.has_protected_content):
            return await m.answer("Ответь /quote на свою обычную фразу (12–125 знаков) для игр и флешбэков.")
        added = await self.sql(ADD, (m.chat.id, src.message_id, m.from_user.id, src.text))
        await m.answer("В игре и флешбэках! Убрать — /unquote ответом на оригинал."
                       if added else "Не нашёл исходную фразу в истории.")

    async def who(self, m):
        if not enabled("WHO") or not eligible(m):
            return
        if emoji_only(m.chat.id):
            return await m.answer("🤐⏳")
        game = quiz(await self.sql(POOL, (m.chat.id, 0, 0)))
        if not game:
            return await m.answer("Нужны разные фразы двух авторов с разными именами. Каждый может ответить /quote на свою фразу для игр и флешбэков.")
        if not await self.sql(CLAIM, (m.chat.id, "who", 60)):
            return
        target, options, index = game
        claimed = await self.sql(
            "UPDATE jarvis_quotes SET last_quiz=now() WHERE chat_id=%s AND message_id=%s "
            "AND fingerprint=md5(%s) RETURNING message_id", (m.chat.id, target[0], target[3]))
        if not claimed:
            return
        correct = ({"correct_option_ids": [index]} if "correct_option_ids" in SendPoll.model_fields
                   else {"correct_option_id": index})
        await m.answer_poll(question=f"Кто это написал? «{target[3]}»", options=options,
                            type="quiz", is_anonymous=True, open_period=45,
                            protect_content=True, **correct)

    async def flashback(self, m):
        if not enabled("FLASHBACKS") or not eligible(m) or m.reply_to_message or Social.quiet(m.text):
            return False
        if emoji_only(m.chat.id):
            return False
        recent = await self.sql(
            "SELECT message_text FROM messages WHERE chat_id=%s ORDER BY timestamp DESC LIMIT 5",
            (m.chat.id,))
        if any(Social.quiet(row[0]) for row in recent):
            return False
        target = Social.match(m.text, await self.sql(POOL, (m.chat.id, 7, 7)))
        if not target or not await self.sql(CLAIM, (m.chat.id, "flash", 86400)):
            return False
        claimed = await self.sql(
            "UPDATE jarvis_quotes SET last_flash=now() WHERE chat_id=%s AND message_id=%s "
            "AND fingerprint=md5(%s) RETURNING message_id", (m.chat.id, target[0], target[3]))
        if not claimed:
            return False
        await m.answer("Кажется, я уже видел эту серию 👀",
                       reply_parameters=ReplyParameters(message_id=target[0],
                                                        allow_sending_without_reply=False))
        return True
