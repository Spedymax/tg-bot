"""Feed Telegram-shaped updates through both routers without network access."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, MagicMock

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
    from handlers import jarvis_sprint
    monkeypatch.setattr(jarvis_sprint, "sleep", AsyncMock())
    for name in ("WHO", "FLASHBACKS", "LORE"):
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
    h.bot = bot
    h._bot_username = "jarvis_bot"
    dp.message.outer_middleware(h.sprint.turns.observer(NS(id=bot.id, username=h._bot_username)))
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
    sql.side_effect = [[("Отличный план!",)], ROWS, [(32, "Снова открываем клуб любителей картошки?")], [(PILOT,)], [(11,)]]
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


@pytest.mark.asyncio
async def test_finish_dispatch(dispatch):
    feed, sql, _ = dispatch
    rows = [(11, 1, "Лена", "Я случайно купила целый завод", None),
            (12, 1, "Лена", "Мы завтра откроем свой ларёк", None)]
    sql.side_effect = [[], rows, [(PILOT,)], [], rows, [(PILOT,)], [(11,)]]
    assert "/quote" in (await feed(incoming(1, 1, "/finish")))[0].text
    assert len(await feed(incoming(2, 1, "/finish"))) == 1
    poll = (await feed(incoming(3, 1, "/finish")))[-1]
    assert isinstance(poll, SendPoll) and poll.protect_content and poll.open_period == 45
    assert sql.await_args_list[-2].args == (CLAIM, (PILOT, "who", 60))
    assert all(r[3] in sql.await_args.args[1] for r in rows)


@pytest.mark.asyncio
async def test_legend_dispatch(dispatch):
    feed, sql, _ = dispatch
    src = incoming(11, 1, "Мы завтра откроем свой ларёк")
    await feed(incoming(2, 2, "/legend Ларёк", reply=src))
    await feed(incoming(3, 1, "/origin -11"))
    await feed(incoming(4, 1, "/lore", chat=-123))
    sql.assert_not_awaited()
    sql.side_effect = [[(11,)], [(11, "<Ларёк>")], [(11, "Ларёк")], []]
    await feed(incoming(5, 1, "/legend Ларёк", reply=src))
    assert sql.await_args.args[1] == ("Ларёк", PILOT, 11, 1, src["text"])
    listing = (await feed(incoming(6, 1, "/lore")))[-1]
    assert "&lt;Ларёк&gt;" in listing.text and listing.protect_content
    origin = (await feed(incoming(7, 1, "/origin 11")))[-1]
    assert origin.reply_parameters.message_id == 11
    assert origin.reply_parameters.allow_sending_without_reply is False
    assert "недоступен" in (await feed(incoming(8, 1, "/origin 11")))[-1].text


@pytest.mark.asyncio
async def test_dictionary_and_iceberg(dispatch):
    feed, sql, _ = dispatch
    src = incoming(11, 1, "Мы завтра откроем свой ларёк")
    await feed(incoming(2, 2, "/define бизнес", reply=src))
    sql.assert_not_awaited()
    sql.side_effect = [[(11,)], [(11, "Ларёк", "<бизнес>")],
                       [(11, "Ларёк", 0), (9, "Маяк", 1), (6, "Чайник", 2)], []]
    await feed(incoming(3, 1, "/define бизнес", reply=src))
    assert sql.await_args.args[1] == ("бизнес", PILOT, 11, 1, src["text"])
    listing = (await feed(incoming(4, 1, "/dict Лар")))[-1]
    assert sql.await_args.args[1] == (PILOT, "Лар")
    assert listing.parse_mode is None and listing.protect_content and "<бизнес>" in listing.text
    result = (await feed(incoming(5, 1, "/iceberg")))[-1]
    assert result.text.index("Ларёк") < result.text.index("Маяк") < result.text.index("Чайник")
    assert "90 дней" in result.text and result.protect_content
    assert "/define" in (await feed(incoming(6, 1, "/dict")))[-1].text


@pytest.mark.asyncio
async def test_callback_by_title(dispatch, monkeypatch):
    from services.quote_games import callback
    monkeypatch.setenv("JARVIS_CALLBACKS", "1")
    feed, sql, h = dispatch
    row = (11, 1, "Лена", "Я случайно купила целый завод", None, "Великая приватизация")
    line = "Ну что, ВЕЛИКАЯ приватизация опять началась?"
    assert callback(line, [row, row]) is None
    assert callback("великая приватизациями", [row]) is None
    sql.side_effect = [[(line,)], [row], [(33, line)], [(PILOT,)], [(11,)]]
    result = (await feed(incoming(33, 2, line)))[0]
    assert result.reply_parameters.message_id == 11
    assert not result.reply_parameters.allow_sending_without_reply
    assert row[3] not in result.text
    assert sql.await_args_list[-2].args == (CLAIM, (PILOT, "flash", 86400))
    h._maybe_react.assert_not_called()


@pytest.mark.asyncio
async def test_onthisday_only_replies_to_same_chat_original(dispatch):
    feed, sql, h = dispatch
    sql.return_value = [(11, 1, "fingerprint")]
    assert not await feed(incoming(50, 2, "/onthisday", Settings.CHAT_IDS["main"]))
    sql.assert_not_awaited()
    sent = await feed(incoming(51, 2, "/onthisday"))
    assert len(sent) == 1 and isinstance(sent[0], SendMessage)
    assert sent[0].chat_id == PILOT and sent[0].protect_content
    assert sent[0].reply_parameters.message_id == 11
    assert sent[0].reply_parameters.allow_sending_without_reply is False
    assert "fingerprint" not in sent[0].text
    h._maybe_react.assert_not_called()


def tagged(mid, actor, prefix, username, suffix, reply=None):
    data = incoming(mid, actor, prefix + username + suffix, reply=reply)
    data["entities"] = [dict(type="mention", offset=len(prefix.encode("utf-16-le")) // 2,
                             length=len(username))]
    return data


@pytest.mark.asyncio
async def test_direct_question_during_pending_flashback(dispatch, monkeypatch):
    from handlers import jarvis_sprint, moltbot_handlers as molt
    feed, sql, h = dispatch
    entered, finish = asyncio.Event(), asyncio.Event()

    async def wait(seconds):
        assert seconds == 8
        entered.set()
        await finish.wait()

    monkeypatch.setattr(jarvis_sprint, "sleep", wait)
    monkeypatch.setattr(molt.ChatActionSender, "typing", MagicMock())
    monkeypatch.setattr(molt.llm_trace, "link_reply", AsyncMock())
    h.db = AsyncMock()
    h._active_danetka = {}
    h._photo_context = {}
    h._record_text_feedback = AsyncMock()
    h._build_reply_context = AsyncMock(return_value="")
    h._augment_with_links = AsyncMock(side_effect=lambda m, text: text)
    h._build_thread_first_history = AsyncMock(return_value=[])
    h._ask_moltbot_routed = AsyncMock(return_value="Отвечаю по делу")
    h._store_bot_reply = AsyncMock()
    sql.side_effect = [[(ROWS[0][3],)], ROWS]
    pending = asyncio.create_task(feed(incoming(60, 1, ROWS[0][3])))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        direct = tagged(61, 2, "😈 ", "@Jarvis_Bot", " без шуток, поможешь?")
        sent = await asyncio.wait_for(feed(direct), 2)
        assert len(sent) == 1 and sent[0].reply_parameters.message_id == 61
        assert h._ask_moltbot_routed.await_args.kwargs["actor_id"] == 2
        assert h._ask_moltbot_routed.await_args.args[1] == "😈  без шуток, поможешь?"
        parent = incoming(62, h.bot.id, "Отвечаю по делу")
        parent["from"]["is_bot"] = True
        sent = await feed(tagged(63, 3, "А ", "@friend", " как помочь?", parent))
        assert len(sent) == 2 and sent[1].reply_parameters.message_id == 63
        assert h._ask_moltbot_routed.await_args.kwargs["actor_id"] == 3
        assert "@friend" in h._ask_moltbot_routed.await_args.args[1]
        assert h._store_user_message.await_count == 3
    finally:
        finish.set()
        await pending
    assert not h.sprint.turns.answering(PILOT)
    assert h._ask_moltbot_routed.await_count == 2
    assert sql.await_count == 2
    h._maybe_react.assert_not_called()


@pytest.mark.asyncio
async def test_turns_do_not_block_other_chats_and_release_on_failure():
    from aiogram.types import Message
    from services.jarvis_timing import Turns
    turns = Turns()
    observe = turns.observer(NS(id=100, username="jarvis_bot"))
    direct = Message.model_validate(tagged(51, 2, "😈 ", "@jarvis_bot", " помоги"))
    command = Message.model_validate(incoming(52, 3, "/events"))

    async def failing_handler(event, data):
        assert turns.answering(PILOT)
        assert not turns.current(PILOT, 50)
        assert turns.current(PILOT - 1, 50)
        await observe(AsyncMock(), command, {})
        assert not turns.current(PILOT, 52)
        raise TimeoutError

    with pytest.raises(TimeoutError):
        await observe(failing_handler, direct, {})
    assert not turns.answering(PILOT)
    await observe(AsyncMock(), Message.model_validate(incoming(53, 1, "Новый разговор")), {})
    assert turns.current(PILOT, 53)
    assert not turns.current(PILOT, 50)
