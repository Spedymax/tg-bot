from unittest.mock import AsyncMock

import pytest

from services.jarvis_humor import review
from services.jarvis_personality import PersonalityService
from services.quote_games import continuation

LINE = "Суд постановил немедленно отправить секретный текст"
BAD = [(1, 10, "cool", LINE), (2, 11, "stop", LINE)]
GOOD = [(t, a, "laugh", LINE) for t in (1, 2) for a in (10, 11)]


def test_repeated_jokes():
    assert not review([]).hint()
    assert not review(BAD[:1] * 2).hint()
    result = review(BAD)
    assert result.rest == ("шуточный вердикт",)
    assert result.repeats == 2
    assert "секретный" not in result.hint() + result.report()
    assert review(GOOD[:1] * 4).shared == 0
    assert not review(GOOD[:2]).favorite
    assert review(GOOD).favorite == "шуточный вердикт"
    assert not review(GOOD + BAD).favorite


def test_quiz():
    a = (1, 1, "A", "Мы вчера купили первый завод", None)
    b = (2, 1, "A", "Я сегодня починил новый ларёк", 5)
    assert not continuation([a, a])
    assert not continuation([a, (*b[:3], "Мы вчера купили новый ларёк", None)])
    assert not continuation([a, (*b[:3], "Я сегодня починил Первый завод!", None)])
    start, options, index, rows = continuation([a, b])
    assert start + " " + options[index] == a[3] and rows[index] == a


@pytest.mark.asyncio
async def test_inject(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    db = AsyncMock()
    service = PersonalityService(db)
    db.execute_query_strict.side_effect = [[], [], GOOD, [(1,)], [], [], RuntimeError(), [], []]
    state = await service.state(-11, 8)
    assert "вердикт" in state.hint("ну как дела")
    assert not state.hint("мне плохо")
    assert "вердикт" not in state.hint("стоп")
    assert await service.state(-11, 8) is None
    assert not (await service.state(-11, 8)).humor
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert not (await service.state(-11, 8)).humor
    assert db.execute_query_strict.await_count == 9
