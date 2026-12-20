from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from services import jarvis_goals as goals, jarvis_personality as social, jarvis_player

CHAT = -10012345
JAN = datetime(2026, 12, 31, 22, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    for key in ("LIFE", "PLAYER"):
        monkeypatch.setenv("JARVIS_" + key, "1")


@pytest.mark.asyncio
async def test_midnight_and_idempotence(local_db):
    sql = local_db.execute_query_strict
    await jarvis_player.Player(sql).setup()
    for chat in (CHAT, CHAT-1):
        await sql("INSERT INTO jarvis_players VALUES (%s,4,3,'2027-01-01','2027-01-01')", (chat,))
        for day in ("2026-12-01", "2026-12-12", "2026-12-31", "2027-01-01"):
            await sql("INSERT INTO jarvis_wallet(chat_id,day,delta) VALUES (%s,%s,1)", (chat, day))
        await sql("INSERT INTO jarvis_wallet(chat_id,day,delta) VALUES (%s,'2027-01-01',-1)", (chat,))
    dec = await goals.read(sql, CHAT, JAN - timedelta(seconds=1))
    assert "3/5" in dec and "Половина" in dec and goals.AGENCY.failure not in dec
    jan = await goals.read(sql, CHAT, JAN)
    assert "1/4" in jan and "3/5" in jan and goals.AGENCY.failure in jan
    assert await goals.read(sql, CHAT, JAN) == jan
    assert await sql("SELECT balance FROM jarvis_players WHERE chat_id=%s", (CHAT,)) == [(3,)]
    assert "Итог" not in await goals.read(sql, CHAT+1, JAN)


def test_best_run_in_leap_month():
    rows = [(date(2028, 2, i), 1) for i in [1, 1, 3, 4, 5, 27, 29]]
    rows.append((date(2028, 1, 31), 1))
    assert "1/3" in goals.render(date(2028, 2, 3), rows)
    assert "Половина" in goals.render(date(2028, 2, 4), rows)
    assert goals.STREAK.success in goals.render(date(2028, 3, 1), rows)


def test_pet_cap_fixed_on_first_day():
    start = date(2027, 1, 1)
    prior = [(start - timedelta(days=i+1), -1) for i in range(goals.PETS.xp_thresholds["max_xp"] // 10 - 4)]
    assert "0/5" in goals.render(start, prior + [(start - timedelta(days=100), -1)])
    rows = prior + [(start + timedelta(days=i), -1) for i in range(4)]
    assert "4/4" in goals.render(date(2027, 1, 4), rows)


@pytest.mark.asyncio
async def test_prompt_and_switches(monkeypatch):
    sql = AsyncMock(return_value=[])
    state = social.derive([], 1, JAN)
    question = "Какая у тебя цель на месяц?"
    for text, chat in [(question, CHAT+1), ("Привет", CHAT), ("Мне плохо, " + question, CHAT)]:
        assert await social.with_goal(state, text, chat, sql) == state
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert await social.with_goal(state, question, CHAT, sql) == state
    sql.assert_not_awaited()
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    updated = await social.with_goal(state, question, CHAT, sql)
    assert "0/" in updated.hint(question)
    sql.side_effect = TimeoutError
    fallback = await social.with_goal(state, question, CHAT, sql)
    assert "/goal" in fallback.hint(question)
    monkeypatch.setenv("JARVIS_PLAYER", "0")
    legacy = AsyncMock(return_value=[])
    assert "12 разных дней" in await goals.read(legacy, CHAT, JAN)
    assert legacy.await_args.args[0] == goals.life.ACTIVITY
