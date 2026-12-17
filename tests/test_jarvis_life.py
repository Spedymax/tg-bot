from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.life_handlers import LifeHandlers
from services import jarvis_life as life
from services import jarvis_personality as social


def test_arc():
    monday = date(2027, 1, 4)
    for week in range(5):
        day = monday + timedelta(weeks=week)
        pages = life.Life(day + timedelta(days=7), {})
        assert len({pages.diary(i).splitlines()[2] for i in range(1, 8)}) == 7
        assert life.job(day)[4] in pages.dream()
        assert life.job(day) != life.job(pages.today)
        assert life.job(day)[3] in pages.diary(1)
        assert life.job(day)[1] in pages.diary(7)


def test_progress():
    start = date(2027, 1, 1)
    days = {start + timedelta(days=i): (200, 3) for i in range(-10, 12)}
    assert "1 дн." in life.Life(start, days).goal()
    assert "Половина" in life.Life(start + timedelta(days=5), days).goal()
    assert "Сделано" in life.Life(start + timedelta(days=11), days).goal()
    assert "0 дн." in life.Life(date(2027, 2, 1), days).goal()
    assert life.Life(start, days).dream() == life.Life(start + timedelta(days=2), days).dream()


@pytest.mark.asyncio
async def test_midnight():
    sql = AsyncMock(return_value=[(date(2026, 12, 31), 10, 2)])
    now = datetime(2026, 12, 31, 22, 1, tzinfo=timezone.utc)
    state = await life.read(sql, -1, now)
    assert state.today == date(2027, 1, 1)
    assert "10" in state.diary(1) and "0 дн." in state.goal()
    assert sql.await_args.args[1] == (-1, date(2026, 12, 1), date(2027, 1, 2))


@pytest.mark.asyncio
async def test_limits(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    monkeypatch.delenv("JARVIS_LIFE", raising=False)
    m = SimpleNamespace(text="/diary", chat=SimpleNamespace(type="supergroup", id=-11, is_forum=False),
                        from_user=SimpleNamespace(is_bot=False), sender_chat=None, answer=AsyncMock())
    h = LifeHandlers(AsyncMock())
    h.sql.return_value = []
    await h.show(m)
    monkeypatch.setenv("JARVIS_LIFE", "1")
    m.chat.id = -12
    await h.show(m)
    m.answer.assert_not_awaited()
    m.chat.id = -11
    m.text = "/diary 8"
    await h.show(m)
    h.sql.assert_not_awaited()
    for command in ("/diary 1", "/dream", "/goal", "/job"):
        m.text = command
        await h.show(m)
        assert m.answer.await_args.kwargs["protect_content"]
    state = social.derive([], 1, datetime.now(timezone.utc))
    assert "профессия недели" in state.hint("кем ты работаешь?")
    assert not state.hint("мне плохо, кем работаешь?")
    assert not state.hint("как дела?")


def test_missions():
    days = {date(2027, 1, 1): (10, 0), date(2027, 2, 1): (1, 0), date(2027, 2, 2): (2, 0)}
    report = life.Life(date(2027, 2, 3), days).goal()
    assert "1 дн." in report and "1/12" in report and "вернуть" in report


def test_case_solvable():
    from services.jarvis_case import case_for
    for i in range(90):
        day = date(2027, 1, 1) + timedelta(days=i)
        puzzle = case_for(day)
        assert puzzle == case_for(day)
        assert [x for x in range(3) if len(puzzle.truthful(x)) == puzzle.truth_count] == [puzzle.answer]
        assert all(len(puzzle.verdict(x)) <= 200 for x in range(3))


@pytest.mark.asyncio
async def test_game_buttons(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    monkeypatch.setenv("JARVIS_LIFE", "1")
    m = SimpleNamespace(text="/case", chat=SimpleNamespace(type="supergroup", id=-11, is_forum=False),
                        from_user=SimpleNamespace(is_bot=False), sender_chat=None, answer=AsyncMock())
    h = LifeHandlers(AsyncMock(), AsyncMock())
    h.director.allow.side_effect = [False, True]
    await h.show(m)
    assert "текущую игру" in m.answer.await_args.args[0]
    await h.show(m)
    rows = m.answer.await_args.kwargs["reply_markup"].inline_keyboard
    assert len(rows) == 3
    for row in rows:
        call = SimpleNamespace(message=m, data=row[0].callback_data, answer=AsyncMock())
        await h.guess(call)
        assert call.answer.await_args.kwargs["show_alert"]
    call.data = "jcase:2020-01-01:2"
    await h.guess(call)
    assert "закрыто" in call.answer.await_args.args[0]
    h.sql.assert_not_called()
