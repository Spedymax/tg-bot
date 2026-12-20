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
    handler.sql.side_effect = [GOOD, [], [(1, LINE, 7, "ахаха", False)], GOOD, [], RuntimeError(), GOOD, RuntimeError()]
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
    assert handler.sql.await_count == 8
    assert "Разбивка по приёмам временно недоступна" in message.answer.await_args.args[0]
    assert "без ответа" not in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_personal_stop_does_not_promote_or_pause_jokes_for_others():
    from services.jarvis_humor import read
    sql = AsyncMock(return_value=GOOD + [(1, 12, "stop", LINE)])
    assert (await read(sql, -1)).stopped
    other = await read(sql, -1, 13)
    assert not other.stopped and not other.favorite and not other.hint()
    assert other.shared == 1


def test_breakdown_matches_four_styles_without_disclosing_chat():
    from services.jarvis_humor import breakdown
    rows = [(1, 1, "Я же бот. Помнишь секретный текст?", 9, "liked", 1),
            (1, 1, "Я же бот. Помнишь секретный текст?", 9, "laugh", 1),
            (2, 2, "Срочные новости", 8, "laugh", 2),
            (2, 2, "Срочные новости", 9, "laugh", 2),
            (2, 2, "Срочные новости", 7, "cool", 2),
            (3, 3, LINE, None, None, None),
            (4, 4, "секретный текст", 8, "liked", 4),
            (4, 4, "секретный текст", 9, "laugh", 4)]
    report = breakdown(rows)
    assert "секретный" not in report and "за неделю — 4" in report
    for style in ("самоирония про ИИ", "отсылка к прошлому"):
        assert style + " — 1 / 1 / 0 / 0" in report
    assert "псевдоновости — 1 / 1 / 0 / 1" in report
    assert "шуточный вердикт — 1 / 0 / 0 / 0" in report
    assert "без метки — 1 / 1 / 1 / 0" in report
    assert "второго минуса" not in report


@pytest.mark.asyncio
async def test_two_distinct_misses_replay_and_withdrawal(local_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace as NS
    from handlers.moltbot_handlers import MoltbotHandlers
    from services import jarvis_humor as humor, jarvis_personality as social

    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    sql = local_db.execute_query_strict
    for statement in social.SCHEMA:
        await sql(statement)
    await sql("""CREATE TABLE messages (id bigserial, chat_id bigint, message_id bigint,
               user_id bigint, name text, message_text text, timestamp timestamp)""")
    await sql("CREATE TABLE llm_traces(chat_id bigint, reply_message_id bigint, kind text)")
    start = datetime.now(timezone.utc) - timedelta(hours=2)
    for i, line in enumerate((LINE, "Вердикт пельменю", "всё готово", "ладно", "спасибо",
                              "в другой раз", "Вердикт суда"), 1):
        await sql("INSERT INTO messages(chat_id,message_id,user_id,name,message_text,timestamp) "
                  "VALUES (-11,%s,0,'Jarvis',%s,%s)", (i, line, (start+timedelta(minutes=i)).replace(tzinfo=None)))
        await sql("INSERT INTO llm_traces VALUES (-11,%s,%s)", (i, "persona" if i < 7 else "reaction"))
    h = object.__new__(MoltbotHandlers)
    h.personality = PersonalityService(local_db)
    h._trace_for_message = AsyncMock(return_value=(True, None))
    h._store_feedback = AsyncMock()
    h._record_human_reaction = AsyncMock()

    async def react(mid, actor, when, emoji):
        old = [] if emoji else [NS(type="emoji", emoji="👎")]
        new = [NS(type="emoji", emoji=emoji)] if emoji else []
        await h._record_reaction_feedback(NS(chat=NS(id=-11), user=NS(id=actor, is_bot=False),
            message_id=mid, date=start+timedelta(minutes=when), old_reaction=old, new_reaction=new))

    await react(1, 10, 1, "👎")
    await react(1, 10, 1, "👎")
    await react(1, 11, 2, "👎")
    result = await humor.read(sql, -11)
    assert result.replies == 1 and not result.rest
    await react(2, 12, 3.5, "👎")
    result = await humor.read(sql, -11, 10)
    assert result.rest == ("шуточный вердикт",)
    assert "вердикт" in result.hint()
    report = humor.breakdown(await sql(humor.BREAKDOWN, (-11,)))
    assert "шуточный вердикт — 2 / 2 / 0 / 2" in report
    assert "До второго минуса — 2 из 3, после — 0 из 3" in report
    await react(2, 12, 7, None)
    await react(2, 12, 3.5, "👎")  # late duplicate cannot restore the removed vote
    assert not (await humor.read(sql, -11, 10)).hint()
    report = humor.breakdown(await sql(humor.BREAKDOWN, (-11,)))
    assert "шуточный вердикт — 2 / 1 / 0 / 1" in report and "второго минуса" not in report
    assert not await sql(humor.BREAKDOWN, (-12,))
