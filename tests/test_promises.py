import json
from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from config.settings import Settings
from handlers.jarvis_sprint import JarvisSprint
from services import memory_v2 as mv, jarvis_promises as promises
from services.command_menu import menu

CHAT = Settings.CHAT_IDS["main"]
UID = next(iter(mv.MEMBERS))


@pytest.mark.asyncio
async def test_promises_scoped_and_paginated(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_V2", "inject")
    handler = JarvisSprint(AsyncMock())
    handler.sql.return_value = [(i, UID, "<test>", i+100, datetime.now(timezone.utc))
                                for i in range(7)]
    m = NS(text="/promises@bot 2", chat=NS(type="private", id=UID),
           from_user=NS(is_bot=False), sender_chat=None, answer=AsyncMock())
    await handler.promises(m)
    m.chat = NS(type="supergroup", id=CHAT-1)
    await handler.promises(m)
    m.chat.id = CHAT
    monkeypatch.setenv("JARVIS_MEMORY_V2", "shadow")
    await handler.promises(m)
    handler.sql.assert_not_called()
    assert "promises" not in {c.command for c in menu(CHAT, CHAT)}
    monkeypatch.setenv("JARVIS_MEMORY_V2", "inject")
    assert "promises" in {c.command for c in menu(CHAT, CHAT)}
    assert "promises" not in {c.command for c in menu(CHAT, private=True)}
    await handler.promises(m)
    assert handler.sql.await_args.args[1] == (CHAT, 7, 6)
    body = m.answer.await_args.args[0]
    assert body.count("&lt;test&gt;") == 6 and "/promises 3" in body
    m.text = "/promises -3"
    await handler.promises(m)
    handler.sql.assert_awaited_once()


@pytest.mark.asyncio
async def test_promises_restart_and_replay(local_db, monkeypatch, tmp_path):
    sql = local_db.execute_query_strict
    await sql("""CREATE TABLE messages(id bigint PRIMARY KEY, message_id bigint,
               chat_id bigint, user_id bigint, message_text text, timestamp timestamptz DEFAULT now())""")
    await mv.MemoryStore(local_db).ensure_schema()
    await sql("INSERT INTO memory_extract_state(chat_id) VALUES (%s)", (CHAT,))

    async def run(src, text=None, move=None, outcome=None):
        store = mv.MemoryStore(local_db)
        await sql("INSERT INTO messages(id,message_id,chat_id,user_id,message_text) "
                  "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                  (src, src+100, CHAT, UID, text or "готово"))
        batch = {src: dict(user_id=UID, name="Макс", is_bot=False)}
        memories = [dict(kind="open_loop", subject="Макс", source_message_ids=[src],
                         text=text, supersedes=move)] if text else []
        closes = [dict(id=outcome[0], outcome=outcome[1], source_message_id=src)] if outcome else []
        await store.commit_batch(CHAT, dict(memories=memories, closes=closes), batch,
                                 await store.active_items(CHAT), await store.past_loops(CHAT),
                                 datetime.now(timezone.utc), "test", Counter())
        return await promises.render(sql, CHAT, 1)

    text = "Макс пришлёт расписание в пятницу"
    later = "Макс пришлёт расписание в субботу"
    view = await run(1, text)
    assert text in view and f"t.me/c/{str(CHAT)[4:]}/101" in view
    assert text in await run(2, later, 1, (1, "cancelled"))
    view = await run(3, later, 1)
    assert later in view and text not in view and "/103" in view
    assert later not in await run(4, outcome=(2, "done"))
    assert later not in await run(3, later, 1)
    assert later not in await run(5, later)
    assert "кино" in await run(6, "Макс выберет кино")
    assert "кино" not in await run(7, outcome=(3, "cancelled"))
    assert not await mv.MemoryStore(local_db).active_items(CHAT)
    assert await sql("SELECT detail->>'outcome', detail->>'source_message_id' FROM memory_audit "
                     "WHERE action='close' ORDER BY id") == [("done", "4"), ("cancelled", "7")]
    from handlers import moltbot_handlers as molt
    monkeypatch.setattr(molt, "CHAT_SUMMARY_PATH", str(tmp_path / "summary.md"))
    monkeypatch.setattr(molt, "CHAT_LORE_PATH", str(tmp_path / "lore.md"))
    monkeypatch.setattr(molt.llm_trace, "persist_in_background", Mock())
    monkeypatch.setenv("JARVIS_BUDGET_GUARD", "0")
    await sql("ALTER TABLE messages ADD COLUMN name text DEFAULT 'Макс'")
    local_db.execute_query = sql
    bot = object.__new__(molt.MoltbotHandlers)
    bot.db = local_db
    summary = "Макс уже прислал расписание. Поход в кино в итоге отменили."
    bot._summarize_llm = AsyncMock(return_value=summary)
    assert (await bot._update_summary(CHAT))[0]
    assert (tmp_path / "summary.md").read_text() == summary
    bot = object.__new__(molt.MoltbotHandlers)
    bot.db = local_db
    assert not await bot._get_memory_store().retrieve(
        CHAT, "расписание кино", UID, set(), datetime.now(timezone.utc))
    assert "пиццу" in await run(8, "Макс привезёт пиццу")
    for change in ("sensitive=true", "expires_at=now()", "chat_id=1"):
        async with local_db.connection() as conn:
            await conn.execute("UPDATE memory_items SET " + change + " WHERE status='active'")
            assert not await (await conn.execute(promises.OPEN, (CHAT, 7, 0))).fetchall()
            await conn.rollback()
    await sql("DELETE FROM messages WHERE id=8")
    assert "пиццу" not in await promises.render(sql, CHAT, 1)
    await sql("INSERT INTO messages(id,message_id,chat_id,user_id,message_text,timestamp) "
              "VALUES (9,109,%s,%s,'Пиццу привёз',now()-interval '7 hours')", (CHAT, UID))
    output = dict(memories=[], closes=[dict(id=4, outcome="done", source_message_id=9)])
    bot._openrouter_post = AsyncMock(return_value={"choices": [{"message": {"content": json.dumps(output)}}]})
    assert (await bot._extract_memory(CHAT))["close"] == 1
    assert not await mv.MemoryStore(local_db).active_items(CHAT)
    assert (await bot._extract_memory(CHAT))["messages"] == 0
    bot._openrouter_post.assert_awaited_once()
