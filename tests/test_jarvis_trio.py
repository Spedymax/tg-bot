import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers import trio_handlers as handlers
from services import jarvis_trio as trio, memory_v2
from services.command_menu import menu
from services.jarvis_life import KYIV

CHAT = Settings.CHAT_IDS["main"]
A, B, C = trio.MEMBERS
NOW = datetime(2026, 12, 21, 17, tzinfo=KYIV)
LATE = NOW.replace(hour=18)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("JARVIS_LIFE", "1")
    monkeypatch.setenv("JARVIS_MEMORY_V2", "inject")


@pytest.mark.asyncio
async def test_register(local_db):
    sql = local_db.execute_query_strict
    await handlers.TrioHandlers(sql).setup()
    await sql("""CREATE TABLE messages(id bigint PRIMARY KEY, message_id bigint,
               chat_id bigint, user_id bigint, message_text text, timestamp timestamptz DEFAULT now())""")
    await memory_v2.MemoryStore(local_db).ensure_schema()
    await sql("INSERT INTO messages VALUES(5,88,%s,%s,'слово даю')", (CHAT,A))
    await sql("""INSERT INTO memory_items(chat_id,subject_user_id,kind,text,source_message_ids,
        source_author_ids,confidence,created_by) VALUES(%s,%s,'open_loop','Принесу <пиццу>',
        ARRAY[5],ARRAY[%s],1,'test')""", (CHAT,A,A))

    async def play(uid, cmd=""):
        return await trio.registry(sql, CHAT, uid, cmd.split(), NOW.date())

    assert "Нужно" in await play(B, "add 1")
    assert "Записал" in await play(A, "add 1")
    assert "Уже" in await play(A, "add 1")
    assert "Проверь" in await play(A, "dispute 1")
    assert "Обновил" in await play(B, "dispute 1")
    assert "Проверь" in await play(C, "done 1")
    assert "Нужна" in await play(A, "due 1 1990-01-01")
    await play(A, "due 1 2027-01-03")
    card = await play(C)
    assert "оспорено" in card and "03.01.2027" in card and "/88" in card and "&lt;пиццу&gt;" in card
    await play(A, "done 1")
    await play(B, "dispute 1")
    await play(B, "hide 1")
    assert "дело закрыто" in await play(A)
    await sql("UPDATE memory_items SET sensitive=true")
    assert "/88" not in await play(A)
    await sql("UPDATE memory_items SET sensitive=false")
    await sql("DELETE FROM messages")
    assert "/88" not in await play(A)
    await play(A, "hide 1")
    assert not await sql("SELECT * FROM jarvis_registry")
    assert await sql("SELECT status FROM memory_items") == [("active",)]


@pytest.mark.asyncio
async def test_secrets_and_votes(local_db):
    sql = local_db.execute_query_strict
    await handlers.TrioHandlers(sql).setup()

    async def join(uid):
        return await trio.secret(sql, CHAT, uid, ["join"], NOW)

    first, _, _, replay = await asyncio.gather(join(A), join(B), join(C), join(A))
    assert first == replay == await join(A)
    early, keys = await trio.reveal(sql, CHAT, NOW)
    assert not keys and not any(task in early for task in trio.TASKS)
    await trio.secret(sql, CHAT, B, ["skip"], NOW)
    assert not (await trio.reveal(sql, CHAT, LATE))[1]
    assert not await trio.vote(sql, CHAT, LATE.date(), A, C, True)
    await join(B)
    text, keys = await trio.reveal(sql, CHAT, LATE)
    assert len(keys) == 3 and sum(task in text for task in trio.TASKS) == 3
    for uid in (A, 42):
        assert not await trio.vote(sql, CHAT, LATE.date(), A, uid, True)
    for uid, yes in [(B, True), (B, True), (C, False)]:
        assert await trio.vote(sql, CHAT, LATE.date(), A, uid, yes)
    assert "ничья" in (await trio.reveal(sql, CHAT, LATE))[0]
    await trio.vote(sql, CHAT, LATE.date(), A, C, True)
    assert "Агент дня" in (await trio.reveal(sql, CHAT, LATE))[0]
    assert not (await trio.reveal(sql, CHAT, LATE.replace(day=22)))[1]


@pytest.mark.asyncio
async def test_routes(monkeypatch):
    h = handlers.TrioHandlers(AsyncMock(return_value=[]))
    monkeypatch.setattr(handlers, "datetime", NS(now=lambda tz: NOW))
    m = NS(chat=NS(type="supergroup", id=CHAT, is_forum=False), text="/mission join",
           sender_chat=None, from_user=NS(id=A, is_bot=False), answer=AsyncMock())
    await h.play(m)
    assert h.sql.await_args.args[0] == trio.ROSTER
    m.chat = NS(type="private", id=A)
    h.sql.return_value = [("секрет",)]
    await h.play(m)
    assert "секрет" in m.answer.await_args.args[0] and m.answer.await_args.kwargs["protect_content"]
    monkeypatch.setattr(handlers, "datetime", NS(now=lambda tz: LATE))
    await h.play(m)
    assert "закрыт" in m.answer.await_args.args[0]
    m.chat = NS(type="supergroup", id=CHAT, is_forum=False)
    call = NS(message=m, from_user=m.from_user, data=f"jvote:2026-12-20:{B}:1", answer=AsyncMock())
    await h.vote(call)
    assert "закрыто" in call.answer.await_args.args[0]
    assert h.sql.await_count == 2
    assert {"registry","mission"} <= {x.command for x in menu(CHAT,CHAT)}
    assert "mission" in {x.command for x in menu(CHAT,private=True)}
    assert not {"registry","mission"} & {x.command for x in menu(CHAT,CHAT-1)}
