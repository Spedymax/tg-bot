"""On-demand story pages, no proactive messages or paid calls."""
from datetime import datetime

from aiogram import F, Router
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from services.jarvis_case import case_for
from aiogram.filters import Command, StateFilter

from handlers.jarvis_sprint import emoji_only
from services.ai_budget import enabled
from services import jarvis_life as life, jarvis_personality as social


class LifeHandlers:
    def __init__(self, db, director=None):
        self.director = director
        self.sql = db.execute_query_strict
        self.router = Router()
        self.router.message.register(self.show, StateFilter(None), Command("diary", "dream", "goal", "job", "case"))
        self.router.callback_query.register(self.guess, F.data.startswith("jcase:"))

    async def guess(self, call):
        today = datetime.now(life.KYIV).date()
        if (not enabled("LIFE") or not call.message or call.message.chat.id != social.group()
                or call.data not in {f"jcase:{today}:{i}" for i in range(3)}):
            return await call.answer("Это дело уже закрыто. Новое — /case.")
        if emoji_only(call.message.chat.id):
            return await call.answer("🤐⏳")
        return await call.answer(case_for(today).verdict(int(call.data[-1])), show_alert=True)

    async def investigation(self, m):
        if self.director and not await self.director.allow(m.chat.id):
            return await m.answer("Сначала закончим текущую игру.")
        case = case_for(datetime.now(life.KYIV).date())
        buttons = [[InlineKeyboardButton(text=name, callback_data=f"jcase:{case.day}:{i}")]
                   for i, name in enumerate(case.names)]
        return await m.answer(case.render(), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
                              protect_content=True, parse_mode=None)

    async def show(self, m):
        if (not enabled("LIFE") or m.chat.id != social.group()
                or m.chat.type not in ("group", "supergroup") or m.chat.is_forum
                or not m.from_user or m.from_user.is_bot or m.sender_chat):
            return
        if emoji_only(m.chat.id):
            return await m.answer("🤐⏳")
        parts = m.text.split()
        cmd = parts[0].split("@")[0]
        if cmd == "/case":
            return await self.investigation(m)
        if cmd == "/diary" and len(parts) > 1 and (len(parts) != 2 or parts[1] not in tuple("1234567")):
            return await m.answer("/diary — вчерашняя страница. /diary 1–7 — сколько дней назад.")
        state = await life.read(self.sql, m.chat.id)
        if cmd == "/diary":
            text = state.diary(int(parts[1]) if len(parts) == 2 else 1)
        elif cmd == "/dream":
            text = state.dream()
        elif cmd == "/goal":
            text = state.goal()
        else:
            role = life.job(state.today)
            text = (f"💼 Игровая профессия недели — {role[0]}. {role[1]}\n"
                    "/diary — вчерашняя запись · /dream — сон недели · /goal — цель месяца")
        return await m.answer(text, parse_mode=None, protect_content=True)
