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


def test_explicit_votes_and_stop_priority():
    from services.jarvis_personality import text_signal
    assert text_signal("хорошая шутка") == "liked"
    assert text_signal("не зашло ахаха") == "cool"
    assert text_signal("не смешно ахах") == "stop"
    assert text_signal("спасибо") == "warm"
    signals = [(1, 10, "liked", LINE), (1, 10, "laugh", LINE)]
    assert review(signals).shared == 0
    assert review(signals + [(1, 11, "laugh", LINE)]).shared == 1
    stopped = review(GOOD + [(1, 12, "stop", LINE)])
    assert stopped.stopped and stopped.shared == 1 and not stopped.favorite
    assert "вердикт" in stopped.rest[0]
    assert "секретный" not in stopped.report() + stopped.hint()


def test_repetition_is_not_a_downvote():
    recent = [(i, None, "recent", LINE) for i in range(3)]
    result = review(recent)
    assert result.replies == result.repeats == 0
    assert not result.rest and result.vary and "вердикт" in result.hint()
    assert not review(recent[:2]).hint()
    assert not review(recent[:2] + [(4, None, "recent", "другая тема")]).hint()


def test_adjacent_laugh_and_continuation_are_not_votes():
    from services.jarvis_humor import context_report
    rows = [(1, LINE, 7, "ахахаха", False),
            (1, LINE, 8, "суд постановил забрать картошку", True),
            (1, LINE, 7, "суд постановил забрать кабачки", True),
            (2, LINE, 7, LINE, True),
            (3, LINE, 7, "суд постановил ахахаха", True),
            (4, LINE, 7, "ахахаха", True),
            (5, LINE, 7, "не зашло ахахаха", False),
            (6, LINE, 0, "ахаха", False)]
    result = context_report(rows)
    assert "продолжений — 1" in result and "без ответа — 1" in result
    assert "картошку" not in result and "секретный" not in result


@pytest.mark.asyncio
async def test_context_is_optional_private_and_aggregate(monkeypatch):
    from types import SimpleNamespace
    from config.settings import Settings
    from handlers.jarvis_sprint import JarvisSprint
    from services import jarvis_humor

    chat = Settings.CHAT_IDS["main"]
    monkeypatch.setattr(Settings, "ADMIN_IDS", [7])
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(chat))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")
    handler = JarvisSprint(AsyncMock())
    message = SimpleNamespace(text="/humor", chat=SimpleNamespace(type="supergroup"),
                              from_user=SimpleNamespace(id=7), answer=AsyncMock())
    handler.sql.side_effect = [GOOD, [(1, LINE, 7, "ахаха", False)], GOOD, RuntimeError(), GOOD]
    await handler.admin(message)
    handler.sql.assert_not_awaited()
    message.chat.type = "private"
    await handler.admin(message)
    handler.sql.assert_awaited_with(jarvis_humor.CONTEXT, (chat,))
    text = message.answer.await_args.args[0]
    assert "без ответа — 1" in text and "секретный" not in text
    await handler.admin(message)
    assert "временно недоступны" in message.answer.await_args.args[0]
    monkeypatch.delenv("JARVIS_STYLE")
    await handler.admin(message)
    assert handler.sql.await_count == 5
    assert "без ответа" not in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_personal_stop_does_not_promote_or_pause_jokes_for_others():
    from services.jarvis_humor import read
    sql = AsyncMock(return_value=GOOD + [(1, 12, "stop", LINE)])
    assert (await read(sql, -1)).stopped
    other = await read(sql, -1, 13)
    assert not other.stopped and not other.favorite and not other.hint()
    assert other.shared == 1
