from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from scripts.validate_jarvis_report import valid
from services.entertainment_director import EntertainmentDirector
from services.quiz_scheduler import QuizScheduler


@pytest.mark.asyncio
async def test_game_priority():
    sql, court, boss = AsyncMock(), AsyncMock(), AsyncMock()
    court.get_active_game.return_value = None
    boss.get_open_lobby.return_value = None
    posts = [datetime.now(timezone.utc) + timedelta(seconds=40)]
    director = EntertainmentDirector(-1, sql, "claim", lambda: posts, court, boss)
    assert await director.allow(-2)
    assert not await director.allow(-1)
    sql.assert_not_awaited()
    sql.return_value = [(-1,)]
    assert await director.allow(-1, scheduled=True)
    sql.assert_awaited_once_with("claim", (-1, "who", 60))
    posts.clear()
    court.get_active_game.return_value = {"id": 1}
    assert not await director.allow(-1)
    court.get_active_game.return_value = None
    boss.get_open_lobby.return_value = {"chat_id": -1}
    assert not await director.allow(-1)
    boss.get_open_lobby.return_value = {"chat_id": -2}
    assert not await director.allow(-1, reserve=False)
    sql.return_value = []
    assert await director.allow(-1, reserve=False)
    assert not await director.allow(-1)


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_delayed_quiz(available):
    service = AsyncMock()
    service.get_unused_question_for_chat.return_value = (3, {"question": "?"})
    scheduler = QuizScheduler(AsyncMock(), AsyncMock(), service)
    scheduler.director = AsyncMock()
    scheduler.director.allow.side_effect = [False, available]
    scheduler._send_quiz_message = AsyncMock()
    with patch("services.quiz_scheduler.asyncio.sleep", new_callable=AsyncMock) as sleep:
        assert await scheduler.send_quiz_to_chat(-1, scheduled=True) is available
        sleep.assert_awaited_once_with(65)
    assert scheduler._send_quiz_message.await_count == int(available)
    assert service.record_question_sent_to_chat.await_count == int(available)


@pytest.mark.parametrize("fix,ok", [("none", True), ("Помни контекст", True),
                                    ("REPLACE: строка\nWITH:", True), ("WITH: текст", False),
                                    ("---\n# 2026-01-01\nтекст", False), ("", False),
                                    ("=== FIX ===\nстрока", False)])
def test_proposals(fix, ok):
    assert valid("=== LOG ===\nлог\n=== DIGEST ===\nпривет\n=== FIX ===\n" + fix) is ok
