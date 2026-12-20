import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from handlers import jarvis_sprint
from handlers.life_handlers import LifeHandlers
from services import jarvis_journal as journal, jarvis_life as life
from services import jarvis_player, jarvis_economy
from services.jarvis_autonomy import Autonomy

CHAT = -100222
SUNDAY = datetime(2026, 12, 20, 20, tzinfo=life.KYIV)
MONDAY = SUNDAY + timedelta(days=1)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for key in ("LIFE", "PLAYER", "ECONOMY", "RAIDS", "FLASHBACKS"):
        monkeypatch.setenv("JARVIS_" + key, "1")
    monkeypatch.setenv("JARVIS_PERSONALITY", "off")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", str(CHAT))


@pytest.mark.asyncio
async def test_archive_replay_removal_and_week_boundary(local_db):
    sql = local_db.execute_query_strict
    await sql(journal.SCHEMA)
    await sql(jarvis_sprint.SCHEMA)
    await sql("""CREATE TABLE messages(chat_id bigint,message_id bigint,user_id bigint,
               message_text text,timestamp timestamp,PRIMARY KEY(chat_id,message_id))""")
    await sql("""CREATE TABLE llm_traces(chat_id bigint,kind text,created_at timestamptz,
               reply_message_id bigint,search_calls int)""")
    await jarvis_player.Player(sql).setup()
    await sql(jarvis_economy.SCHEMA)
    day = SUNDAY.date()
    await sql("INSERT INTO jarvis_players VALUES (%s,1,0,%s,%s)", (CHAT,day,day))
    await sql("INSERT INTO jarvis_wallet(chat_id,day,delta) VALUES (%s,%s,1),(%s,%s,-1)",
              (CHAT,day,CHAT,day))
    await sql("INSERT INTO jarvis_shifts(chat_id,day,pay,damage,raid_id) VALUES (%s,%s,5,12,1)", (CHAT,day))
    for cid, mid, stamp in ((CHAT, 1, SUNDAY), (CHAT, 1, SUNDAY), (CHAT, None, SUNDAY),
                            (CHAT-1, 2, SUNDAY), (CHAT, 3, MONDAY)):
        await sql("INSERT INTO llm_traces VALUES (%s,'persona',%s,%s,2)", (cid,stamp,mid))
    for cid, mid, text, hour in ((CHAT, 1, "секретная пицца", 21),
                                 (CHAT, 2, "сервер", 22), (CHAT-1, 1, "самолёт", 21)):
        stamp = SUNDAY.astimezone(timezone.utc).replace(hour=hour, tzinfo=None)
        await sql("INSERT INTO messages VALUES (%s,%s,22,%s,%s)", (cid,mid,text,stamp))
        await sql(jarvis_sprint.ADD, (cid, mid, 22, text))

    async def page():
        return await journal.diary(sql, CHAT, MONDAY, "1", True)

    async def dream():
        return await journal.dream(sql, CHAT, MONDAY, True)

    a, b = await asyncio.gather(page(), page())
    assert a == b and len(a.splitlines()) == 3 and "Выдумка" in a
    assert "Ответов — 1, поисков — 2" in a and "12 урона" in a and "три вилки" in a
    assert "секретная" not in a and "сервер" not in a
    assert await sql(journal.INDEX, (CHAT,)) == [(day, life.job(day)[0])]
    assert not await sql(journal.INDEX, (CHAT-1,))
    assert await journal.diary(sql, CHAT, MONDAY+timedelta(days=20), day.isoformat(), True) == a
    assert day.isoformat() in await journal.diary(sql, CHAT, MONDAY, "archive", True)
    assert "три вилки" not in await journal.diary(sql, CHAT, MONDAY, "1", False)
    sleep = await dream()
    assert "пельменей" in sleep and "босс" in sleep and "выдумка" in sleep
    assert sleep == await journal.dream(sql, CHAT, MONDAY+timedelta(days=6), True)
    await sql("UPDATE messages SET message_text='дота' WHERE message_id=1 AND chat_id=%s", (CHAT,))
    assert "пельменей" not in await dream() and "три вилки" not in await page()
    await sql(jarvis_sprint.ADD, (CHAT, 1, 22, "дота"))
    assert "лобби" in await dream()
    await sql("DELETE FROM jarvis_quotes WHERE chat_id=%s", (CHAT,))
    await sql("DELETE FROM jarvis_shifts")
    await sql("DELETE FROM llm_traces")
    updated = await page()
    assert "урона" not in updated and "Ответов — 1" not in updated
    assert "Пиксель" in updated and "лобби" not in await dream()
    assert len(await sql(journal.INDEX, (CHAT,))) == 1


@pytest.mark.asyncio
async def test_morning_and_invalid_dates_do_not_create_pages():
    sql = AsyncMock()
    for arg in ("0", "2026-12-20", "2026-12-21", "2026-02-31", "8", "1 2"):
        result = await journal.diary(sql, CHAT, SUNDAY.replace(hour=17), arg, False)
        assert not result.startswith("📓")
    sql.assert_not_called()


@pytest.mark.asyncio
async def test_quiet_archive_and_autonomy_share_same_page():
    h = LifeHandlers(AsyncMock())
    h.sql.return_value = []
    await h.archive_evening()
    h.sql.assert_awaited_once()
    assert h.sql.await_args.args[0] == journal.SAVE
    h.player = h.economy = None
    h.story = AsyncMock(return_value="📓 сегодня")
    auto = Autonomy(AsyncMock(), h, CHAT, lambda chat: False)
    assert await auto.choose(SUNDAY, {}, None) == ("diary", "📓 сегодня")
    h.story.assert_awaited_once_with(CHAT, SUNDAY, "diary")
    assert await auto.choose(SUNDAY, {"diary": SUNDAY.date().isoformat()}, None) is None
    auto.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_manual_archive_does_not_consume_todays_edition(monkeypatch):
    from handlers import life_handlers

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return SUNDAY

    monkeypatch.setattr(life_handlers, "datetime", Clock)
    h = LifeHandlers(AsyncMock())
    h.autonomy = AsyncMock()
    h.story = AsyncMock(side_effect=["📓 вчера", "📚 последние", "📓 сегодня", "🌙 сон"])
    m = NS(chat=NS(id=CHAT, type="supergroup", is_forum=False), sender_chat=None,
           from_user=NS(is_bot=False), answer=AsyncMock(return_value=None))
    for m.text in ("/diary", "/diary archive"):
        await h.show(m)
    h.autonomy.remember.assert_not_called()
    m.text = "/diary 0"
    await h.show(m)
    h.autonomy.remember.assert_awaited_once_with(CHAT, "diary", SUNDAY.date())
    m.text = "/dream"
    await h.show(m)
    h.autonomy.remember.assert_awaited_with(CHAT, "dream", SUNDAY.date())


@pytest.mark.asyncio
async def test_stopped_author_and_disabled_quotes(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_PLAYER", "0")
    sql = AsyncMock(side_effect=[[("meal", 22)], [(1,)]])
    dates = (SUNDAY.date(), MONDAY.date())
    assert await journal.events(sql, CHAT, *dates, True) == ([], [])
    assert sql.await_args.args[1] == (CHAT, 22)
    monkeypatch.setenv("JARVIS_FLASHBACKS", "0")
    assert await journal.events(sql, CHAT, *dates, True) == ([], [])
    assert sql.await_count == 2
