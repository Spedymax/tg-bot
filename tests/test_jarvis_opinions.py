from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.life_handlers import LifeHandlers
from handlers.personality_handlers import PersonalityHandlers
from services import jarvis_personality as social, jarvis_opinions as opinions
from services import jarvis_player, jarvis_economy
from services.command_menu import menu

CHAT = -10012345
NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    for key in ("LIFE", "PLAYER", "RAIDS"):
        monkeypatch.setenv("JARVIS_" + key, "1")


@pytest.mark.asyncio
async def test_game_replay_after_restart(local_db):
    sql = local_db.execute_query_strict
    await jarvis_player.Player(sql).setup()
    await sql(jarvis_economy.SCHEMA)
    for chat in [CHAT, CHAT-1]:
        await sql("INSERT INTO jarvis_players VALUES (%s,7,2,current_date,current_date)", (chat,))
    for i in range(7):
        day = NOW.date() + timedelta(days=i)
        await sql("INSERT INTO jarvis_wallet(chat_id,day,delta) VALUES (%s,%s,1)", (CHAT, day))
        if i < 5:
            await sql("INSERT INTO jarvis_wallet(chat_id,day,delta) VALUES (%s,%s,-1)", (CHAT, day))
        if i < 3:
            await sql("INSERT INTO jarvis_shifts(chat_id,day,pay,raid_id,damage) VALUES (%s,%s,0,1,%s)",
                      (CHAT, day, i))
    views = await opinions.read(sql, CHAT)
    assert [v.day for v in views["case"]] == [None, NOW.date()+timedelta(days=2), day]
    assert len(views["raid"]) == 3 and views["raid"][1].day == NOW.date()+timedelta(days=1)
    assert "Малыш" in views["pet"][-1].reason
    assert all(len(trail) == 1 for trail in (await opinions.read(sql, CHAT-1)).values())
    m = NS(text="/opinions@bot history", chat=NS(type="supergroup", id=CHAT, is_forum=False),
           from_user=NS(is_bot=False), sender_chat=None, answer=AsyncMock())
    for _ in range(2):
        await LifeHandlers(local_db).show(m)
        assert m.answer.await_args.args[0] == opinions.render(views, full=True)
    assert "везение" in opinions.render(views, full=True)
    assert "везение" not in opinions.render(views)


@pytest.mark.asyncio
async def test_three_friends_one_position_and_mood_decay():
    rows = [(uid, i, 100+i, 0, signal, NOW) for uid, signal in
            [(1, "duel"), (2, "laugh"), (3, "warm")] for i in (1, 2)]
    sql = AsyncMock(return_value=[(NOW.date(), "pet")])
    text = "Что думаешь о Пикселе?"
    states = [await social.with_opinion(social.derive(rows, uid, NOW), text, CHAT, sql)
              for uid in (1, 2, 3)]
    assert len({s.tone for s in states}) == 3
    assert len({s.opinion for s in states}) == 1
    assert all("10 XP" in s.hint(text) and s.mood == "игривое" for s in states)
    later = social.derive(rows, 1, NOW+timedelta(hours=5))
    assert later.mood == "ровное" and later.tone == states[0].tone
    assert (await social.with_opinion(later, text, CHAT, sql)).opinion == states[0].opinion


@pytest.mark.asyncio
async def test_limits_and_admin(monkeypatch):
    state = social.derive([], 1, NOW)
    sql = AsyncMock(return_value=[])
    for text in ("Сколько будет два плюс два?", "Без шуток, что думаешь о рейде?",
                 "[Как тебе Пиксель?]\nЛадно", "Стоп, как тебе дело дня?"):
        assert await social.with_opinion(state, text, CHAT, sql) == state
    assert await social.with_opinion(None, "как тебе рейд?", CHAT, sql) is None
    sql.assert_not_called()
    monkeypatch.setenv("JARVIS_RAIDS", "0")
    assert await social.with_opinion(state, "как тебе рейд?", CHAT, sql) == state
    assert "opinions" in {i.command for i in menu(CHAT, CHAT)}
    assert "opinions" not in {i.command for i in menu(CHAT, private=True)}
    assert "opinions" not in {i.command for i in menu(CHAT, CHAT-1)}
    service = AsyncMock()
    service.state.return_value = state
    service.db.execute_query_strict = sql
    m = NS(chat=NS(type="private"), from_user=NS(id=Settings.ADMIN_IDS[0]), answer=AsyncMock())
    await PersonalityHandlers(service).report(m)
    assert "Пиксель" in m.answer.await_args.args[0] and "Рейд" not in m.answer.await_args.args[0]
    assert "jarvis_shifts" not in sql.await_args.args[0]
    sql.side_effect = TimeoutError
    assert await social.with_opinion(state, "твоя любимая игра?", CHAT, sql) == state
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert "opinions" not in {i.command for i in menu(CHAT, CHAT)}
