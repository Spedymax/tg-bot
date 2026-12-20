"""On-demand story pages, no proactive messages or paid calls."""
import logging
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from services.jarvis_case import case_for
from services import jarvis_goals
from services.jarvis_player import Player, PETS
from aiogram.filters import Command, StateFilter

from handlers.jarvis_sprint import emoji_only, quote_chat
from services.ai_budget import enabled
from services import jarvis_journal as journal, jarvis_life as life, jarvis_personality as social, jarvis_opinions


log = logging.getLogger(__name__)


class LifeHandlers:
    def __init__(self, db, director=None, boss=None, bot_id=None):
        self.autonomy = None
        self.director = director
        self.sql = db.execute_query_strict
        self.router = Router()
        self.router.message.register(self.show, StateFilter(None), Command("diary", "dream", "goal", "job", "case"))
        self.router.callback_query.register(self.guess, F.data.startswith("jcase:"))
        self.player = Player(self.sql) if enabled("PLAYER") else None
        self.economy = None
        if self.player and (enabled("ECONOMY") or enabled("RAIDS")):
            from services.jarvis_economy import Economy
            self.economy = Economy(db, boss, bot_id)
        if self.player:
            self.router.message.register(self.show, StateFilter(None),
                                         Command("jarvis_player", "jarvis_wallet", "jarvis_pet", "opinions"))
            self.router.callback_query.register(self.care, F.data.startswith("jcare:"))

    async def setup(self):
        await self.sql(journal.SCHEMA)
        if chat := social.group():
            now = datetime.now(life.KYIV)
            await journal.save(self.sql, chat, now.date() - timedelta(days=1))
            if now.hour >= 18:
                await journal.save(self.sql, chat, now.date())
        if self.player:
            await self.player.setup()
            if self.economy:
                await self.economy.setup()

    async def archive_evening(self):
        if enabled("LIFE") and (chat := social.group()):
            await journal.evening(self.sql, chat)

    async def story(self, chat, now, kind, arg="0"):
        quotes = chat == quote_chat()
        if kind == "dream":
            return await journal.dream(self.sql, chat, now, quotes)
        return await journal.diary(self.sql, chat, now, arg, quotes)

    async def care(self, call):
        today = datetime.now(life.KYIV).date()
        if (not self.player or not call.message or call.message.chat.id != social.group()
                or call.data != f"jcare:{today}" or call.from_user.is_bot):
            return await call.answer("Открой свежую карточку /jarvis_pet.")
        if emoji_only(call.message.chat.id):
            return await call.answer("🤐⏳")
        reply = await self.player.care(call.message.chat.id, today)
        return await call.answer(reply, show_alert=True)

    async def profile(self, m, cmd):
        today = datetime.now(life.KYIV).date()
        chat = m.chat.id
        markup = None
        if cmd == "/jarvis_wallet":
            text = await self.player.wallet(chat)
        else:
            state = await self.player.profile(chat)
            if cmd == "/jarvis_player":
                text = state.card(today)
            else:
                text = state.pet() + f"\nЖетонов у Джарвиса — {state.balance}."
                if state.xp >= PETS.xp_thresholds["max_xp"]:
                    text += "\nПиксель достиг максимального уровня."
                elif state.last_care == today:
                    text += "\nНа сегодня хватит. Возвращайся завтра!"
                elif not state.balance:
                    text += "\nЗаработайте жетон в /case."
                else:
                    text += "\nОдна тренировка в день на всю группу. Плачу из своего кошелька."
                    label = "Согреть яйцо" if state.xp < PETS.xp_thresholds["egg_to_baby"] else "Тренировать"
                    button = InlineKeyboardButton(text=f"{label} · −1 жетон · +10 XP", callback_data=f"jcare:{today}")
                    markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
        if self.economy and cmd == "/jarvis_wallet":
            text += "\n\n" + await self.economy.history(chat)
        elif self.economy and cmd == "/jarvis_player":
            text += "\n\n" + await self.economy.summary(chat)
        return await m.answer(text, reply_markup=markup, parse_mode=None, protect_content=True)

    async def guess(self, call):
        today = datetime.now(life.KYIV).date()
        if (not enabled("LIFE") or not call.message or call.message.chat.id != social.group()
                or call.data not in {f"jcase:{today}:{i}" for i in range(3)}):
            return await call.answer("Это дело уже закрыто. Новое — /case.")
        if emoji_only(call.message.chat.id):
            return await call.answer("🤐⏳")
        case = case_for(today)
        guess = int(call.data[-1])
        text = case.verdict(guess)
        if self.player and guess == case.answer and not call.from_user.is_bot:
            try:
                if self.economy:
                    text += "\n" + await self.economy.solve(call.message.chat.id, today)
                elif await self.player.earn(call.message.chat.id, today):
                    text += "\n+1 жетон Джарвису! /jarvis_pet"
                else:
                    text += "\nЖетон за сегодня уже получен."
            except Exception:
                log.exception("Jarvis case reward unavailable")
                text += "\nПроверь /jarvis_wallet и попробуй ещё раз."
        return await call.answer(text, show_alert=True)

    async def investigation(self, m):
        if self.director and not await self.director.allow(m.chat.id):
            return await m.answer("Сначала закончим текущую игру.")
        day = datetime.now(life.KYIV).date()
        if self.autonomy:
            await self.autonomy.remember(m.chat.id, "case", day)
        sent = await m.answer(**self.case_payload(day))
        await life.remember_card(self.sql, m.chat.id, sent)
        return sent

    @staticmethod
    def case_payload(day):
        case = case_for(day)
        buttons = [[InlineKeyboardButton(text=name, callback_data=f"jcase:{case.day}:{i}")]
                   for i, name in enumerate(case.names)]
        return dict(text=case.render(), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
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
        if cmd == "/opinions":
            if not self.player or not social.opinions_active(m.chat.id):
                return
            if parts[1:] not in ([], ["history"]):
                return await m.answer("/opinions — мои взгляды. /opinions history — почему передумал.")
            try:
                views = await jarvis_opinions.read(self.sql, m.chat.id)
            except Exception:
                log.exception("Game opinions unavailable")
                return await m.answer("Не вижу игровой журнал. Попробуй позже.")
            return await m.answer(jarvis_opinions.render(views, full=len(parts) == 2),
                                  parse_mode=None, protect_content=True)
        if self.player and cmd.startswith("/jarvis_"):
            return await self.profile(m, cmd)
        if cmd == "/case":
            return await self.investigation(m)
        now = datetime.now(life.KYIV)
        arg = " ".join(parts[1:]) or "1"
        if cmd in ("/diary", "/dream"):
            try:
                text = await self.story(m.chat.id, now, cmd[1:], arg)
            except Exception:
                log.exception("Jarvis journal unavailable")
                return await m.answer("Не могу открыть журнал. Попробуй чуть позже.")
            if cmd == "/diary" and not text.startswith("📓"):
                return await m.answer(text, parse_mode=None, protect_content=True)
        elif cmd == "/goal":
            text = await jarvis_goals.read(self.sql, m.chat.id, now)
        else:
            role = life.job(now.date())
            text = (f"💼 Игровая профессия недели — {role[0]}. {role[1]}\n"
                    "/diary — вчерашняя запись · /dream — сон недели · /goal — цель месяца")
        sent = await m.answer(text, parse_mode=None, protect_content=True)
        if self.autonomy and (cmd != "/diary" or arg in ("0", now.date().isoformat())):
            await self.autonomy.remember(m.chat.id, cmd[1:], now.date())
        await life.remember_card(self.sql, m.chat.id, sent)
        return sent
