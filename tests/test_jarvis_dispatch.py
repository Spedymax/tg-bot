"""Feed Telegram-shaped updates through both routers without network access."""
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.methods import SendMessage, SendPoll
from aiogram.types import Update

from config.settings import Settings
from handlers.jarvis_sprint import ADD, CLAIM, POOL, JarvisSprint
from handlers.moltbot_handlers import MoltbotHandlers

PILOT = -1001234567890
ROWS = [(11, 1, "Лена", "Открываем клуб любителей картошки"),
        (12, 2, "Петя", "Починю чайник в воскресенье")]


def incoming(mid, uid, text, chat=PILOT, reply=None):
    data = {"message_id": mid, "date": 1700000000, "text": text,
            "chat": {"id": chat, "type": "supergroup"},
            "from": {"id": uid, "is_bot": False, "first_name": f"Игрок {uid}"}}
    if reply:
        data["reply_to_message"] = reply
    return data


@pytest.fixture
def dispatch(monkeypatch):
    for name in ("WHO", "FLASHBACKS"):
        monkeypatch.setenv(f"JARVIS_{name}", "1")
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", str(PILOT))
    db = AsyncMock()
    bot = Bot("100000:offline")
    bot.session = AsyncMock()
    h = object.__new__(MoltbotHandlers)
    h.router = Router()
    h.sprint = JarvisSprint(db)
    h._store_user_message = AsyncMock()
    h._maybe_update_summary = Mock()
    h._maybe_extract_memory = Mock()
    h._maybe_react = AsyncMock()
    h._register()
    dp = Dispatcher()
    dp.include_router(h.sprint.router)
    dp.include_router(h.router)

    async def feed(data, event="message"):
        update = Update.model_validate({"update_id": data["message_id"], event: data})
        await dp.feed_update(bot, update)
        return [call.args[1] for call in bot.session.await_args_list]

    return feed, db.execute_query_strict, h


@pytest.mark.asyncio
async def test_pilot_game_and_consent(dispatch):
    feed, sql, h = dispatch
    sql.side_effect = [[(11,)], [(12,)], ROWS, [(PILOT,)], [(11,)], ROWS, [], [(11,)]]
    assert not await feed(incoming(1, 1, "/who", Settings.CHAT_IDS["main"]))
    sql.assert_not_awaited()
    for mid, uid, _, phrase in ROWS:
        await feed(incoming(mid+10, uid, "/quote", reply=incoming(mid, uid, phrase)))
        assert sql.await_args.args == (ADD, (PILOT, mid, uid, phrase))
    sent = await feed(incoming(24, 1, "/who"))
    poll = sent[-1]
    assert isinstance(poll, SendPoll) and poll.chat_id == PILOT
    assert poll.type == "quiz" and poll.is_anonymous and poll.protect_content
    assert poll.open_period == 45 and len(poll.options) == 2
    assert sql.await_args_list[-2].args == (CLAIM, (PILOT, "who", 60))
    assert len(await feed(incoming(25, 2, "/who"))) == 3
    await feed(incoming(11, 1, "Исправленная фраза"), "edited_message")
    assert sql.await_args.args[1] == (PILOT, 11, 1)
    h._store_user_message.assert_not_called()


@pytest.mark.asyncio
async def test_original_reply_replaces_reaction(dispatch):
    feed, sql, h = dispatch
    sql.side_effect = [[("Отличный план!",)], ROWS, [(PILOT,)], [(11,)]]
    sent = await feed(incoming(32, 2, "Снова открываем клуб любителей картошки?"))
    assert sql.await_args_list[1].args == (POOL, (PILOT, 7, 7))
    assert len(sent) == 1 and isinstance(sent[0], SendMessage)
    assert sent[0].reply_parameters.message_id == 11
    assert sent[0].reply_parameters.allow_sending_without_reply is False
    h._maybe_react.assert_not_called()


@pytest.mark.asyncio
async def test_invalid_pilot_disables_game(dispatch, monkeypatch):
    feed, sql, _ = dispatch
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", "bad-id")
    for chat in (PILOT, Settings.CHAT_IDS["main"]):
        assert not await feed(incoming(101, 1, "/who", chat))
    sql.assert_not_awaited()
