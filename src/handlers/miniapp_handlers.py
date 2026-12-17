"""Launch the authenticated casino. WebApp messages cannot set balances."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from config.settings import Settings
from services.slot_account import LIMIT, READ, status


class MiniAppHandlers:
    def __init__(self, bot, player_service, game_service):
        self.bot = bot
        self.players = player_service
        self.router = Router()
        self.router.message.register(self.casino, Command("casino_app", "casino_status"))

    async def casino(self, message):
        if not message.from_user or message.sender_chat or message.from_user.is_bot:
            return
        launch = message.text.split("@")[0].split()[0] == "/casino_app"
        if launch and message.chat.type != "private":
            return await message.reply("Открой /casino_app в личке с ботом.")
        rows = await self.players.db.execute_query_strict(READ, (message.from_user.id,))
        if not rows:
            return await message.reply("Сначала зарегистрируйся через /start.")
        data = status(rows[0])
        markup = None
        if launch:
            button = InlineKeyboardButton(text="🎰 Открыть казино", web_app=WebAppInfo(url=Settings.CASINO_WEB_APP_URL))
            markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
        await message.reply(f"🎰 Казино · {data['coins']} игровых BTC\n"
                            f"Осталось вращений — {data['spins_left']} из {LIMIT}. Сброс в 00:00 UTC.",
                            reply_markup=markup)
