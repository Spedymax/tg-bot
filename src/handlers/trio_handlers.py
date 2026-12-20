"""Private assignment and group-only evidence, reveal and votes."""
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config.settings import Settings
from services import jarvis_promises, jarvis_trio as trio
from services.ai_budget import enabled
from services.jarvis_life import KYIV


def keyboard(buttons):
    if buttons:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"{name} {label}", callback_data=f"{prefix}:{value}")
             for value, label in enumerate(("❌", "✅"))] for name, prefix in buttons])


class TrioHandlers:
    def __init__(self, sql):
        self.sql = sql
        self.chat = Settings.CHAT_IDS["main"]
        self.router = Router()
        self.router.message.register(self.play, Command("mission", "registry"))
        self.router.callback_query.register(self.vote, F.data.startswith("jvote:"))

    async def setup(self):
        if enabled("LIFE") or jarvis_promises.available(self.chat):
            for statement in trio.SCHEMA:
                await self.sql(statement)

    def group(self, m):
        return m.chat.type == "supergroup" and m.chat.id == self.chat and not m.chat.is_forum

    async def play(self, m):
        if not m.from_user or m.from_user.is_bot or m.sender_chat or m.from_user.id not in trio.MEMBERS:
            return
        uid = m.from_user.id
        cmd, *args = m.text.lower().split()
        now = datetime.now(KYIV)
        if cmd.split("@")[0] == "/registry":
            if self.group(m) and jarvis_promises.available(self.chat):
                text = await trio.registry(self.sql, self.chat, uid, args, now.date())
                await m.answer(text, parse_mode="HTML", disable_web_page_preview=True, protect_content=True)
        elif enabled("LIFE"):
            if m.chat.type == "private" and m.chat.id == uid:
                text = ("Набор закрыт до полуночи по Киеву. Итоги — /mission в группе."
                        if now.hour >= 18 else await trio.secret(self.sql, self.chat, uid, args, now))
                await m.answer(text, protect_content=True)
            elif self.group(m):
                text, buttons = await trio.reveal(self.sql, self.chat, now)
                await m.answer(text, reply_markup=keyboard(buttons), protect_content=True)

    async def vote(self, call):
        now = datetime.now(KYIV)
        parts = call.data.split(":")
        if (not enabled("LIFE") or not call.message or not self.group(call.message)
                or call.from_user.is_bot or len(parts) != 4 or parts[1] != str(now.date())
                or now.hour < 18 or parts[3] not in ("0", "1") or parts[2] not in map(str, trio.MEMBERS)):
            return await call.answer("Голосование закрыто.")
        if not await trio.vote(self.sql, self.chat, now.date(), int(parts[2]), call.from_user.id, parts[3] == "1"):
            return await call.answer("Голосовать можно только за друзей из тройки.")
        await call.answer("Голос принят.")
        text, buttons = await trio.reveal(self.sql, self.chat, now)
        try:
            await call.message.edit_text(text, reply_markup=keyboard(buttons))
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                raise
