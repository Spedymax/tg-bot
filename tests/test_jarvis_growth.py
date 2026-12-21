from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.jarvis_sprint import JarvisSprint
from services import jarvis_growth as growth, jarvis_voice as voice

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def samples():
    rows = []
    for i in range(6):
        t = NOW + timedelta(hours=i*6)
        mid = 10*i + 1
        rows.extend([(1+i%2, t, mid, None, "катка на чайнике 😈"),
                     (0, t+timedelta(seconds=5), mid+1, mid, "длинный ответ с восемью словами про очень старый чайник")])
    return rows[::-1]


def test_proposal_needs_evidence(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_VARIANT", raising=False)
    rows = samples()
    review = growth.replay(rows, {"tech"})
    assert review.enough and review.long == review.changed == 6
    assert "Предлагаю" in review.report() and "чайник" not in review.report()
    assert not growth.replay([r for r in rows if r[0] != 2], {"tech"}).enough
    assert not growth.replay(rows, set()).changed
    assert "Мало данных" in growth.replay([], {"tech"}).report()
    assert not voice.compact_enabled()


def test_no_echoes_stale_replies_or_stopped_scenes():
    rows = [(0, NOW+timedelta(minutes=11), 9, 8, "слишком поздно"),
            (1, NOW, 8, None, "катка 😈"),
            (0, NOW, 7, 5, "дубль"), (0, NOW, 6, 5, "ответ"),
            (1, NOW, 5, None, "катка 😈"),
            (0, NOW, 4, 3, "ответ"), (2, NOW, 3, None, "катка 😈"),
            (1, NOW, 2, None, "стоп")]
    assert growth.replay(rows, {"tech"}).changed == 1


@pytest.mark.asyncio
async def test_growth_private_admin(monkeypatch):
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(Settings.CHAT_IDS["main"]))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")
    monkeypatch.setenv("JARVIS_VOICE", "shadow")
    handler = JarvisSprint(AsyncMock())
    handler.sql.return_value = []
    msg = NS(chat=NS(type="group"), from_user=NS(id=1), text="/humor growth", answer=AsyncMock())
    await handler.admin(msg)
    msg.chat.type = "private"
    msg.from_user.id = 2
    await handler.admin(msg)
    handler.sql.assert_not_called()
    msg.from_user.id = 1
    await handler.admin(msg)
    assert "Мало данных" in msg.answer.await_args.args[0]
    assert msg.answer.await_args.kwargs["protect_content"]


@pytest.mark.asyncio
async def test_ballot_resume_duplicate_and_exit(local_db):
    from services import jarvis_style as style, jarvis_ballot as ballot
    from handlers.personality_handlers import PersonalityHandlers
    sql = local_db.execute_query_strict
    for statement in style.SCHEMA:
        await sql(statement)
    assert not await ballot.open_card(sql, -11, 42)
    await sql("INSERT INTO jarvis_style_members(chat_id,user_id) VALUES(-11,42),(-11,43)")
    row, = await ballot.open_card(sql, -11, 42)
    assert row[1].count("1") == row[1].count("2") == 3
    assert await ballot.open_card(sql, -11, 42) == [row]
    for i in range(6):
        card = PersonalityHandlers.ballot(row)
        key = card["reply_markup"].inline_keyboard[0][0].callback_data
        assert len(key) <= 64
        assert not await ballot.cast(sql, -11, 43, key)
        row, = await ballot.cast(sql, -11, 42, key)
        assert not await ballot.cast(sql, -11, 42, key)
    assert ballot.card(row)[1] is None
    finished = await sql(ballot.RESULTS, (-11, ballot.EDITION, 6))
    assert "хотя бы две" in ballot.report(finished)
    assert "Короткий — 3" in ballot.report(finished + [("111222", "000000")])
    await sql(style.LEAVE, (-11,42))
    assert not await sql(ballot.RESULTS, (-11, ballot.EDITION, 6))


@pytest.mark.asyncio
async def test_quality_sql_and_retraction(local_db, monkeypatch):
    from services import jarvis_style as style, jarvis_personality as social
    sql = local_db.execute_query_strict
    for statement in social.SCHEMA + style.SCHEMA:
        await sql(statement)
    await sql("""CREATE TABLE messages(id bigserial,user_id bigint,chat_id bigint,name text,
               message_id bigint,reply_to_message_id bigint,message_text text,timestamp timestamp)""")
    await sql("CREATE TABLE prompt_versions(id integer, created_at timestamptz)")
    await sql("INSERT INTO prompt_versions VALUES(31,now()-interval '1 day')")
    await sql("""CREATE TABLE llm_traces(chat_id bigint,reply_message_id bigint,kind text,cost_usd float,
              prompt_version int DEFAULT 31)""")
    await sql("""INSERT INTO jarvis_style_members(chat_id,user_id,since)
                 SELECT -11,i,now()-interval '1 day' FROM generate_series(1,2) i""")
    await sql("""INSERT INTO messages(user_id,chat_id,name,message_id,reply_to_message_id,message_text,timestamp)
               VALUES (1,-11,'a',1,NULL,'катка 😈',localtimestamp-interval '4 min'),
                      (0,-11,'Jarvis',2,1,'пинг съел роутер',localtimestamp-interval '3 min'),
                      (2,-11,'b',3,2,'пинг съел провода',localtimestamp-interval '2 min')""")
    await sql("""INSERT INTO jarvis_style_samples SELECT chat_id,user_id,message_id,timestamp
                 FROM messages WHERE user_id>0""")
    await sql("INSERT INTO llm_traces VALUES (-11,2,'persona',0.001),(-11,2,'persona',0.002)")
    await sql("""INSERT INTO jarvis_social_events VALUES
               (-11,1,2,2,0,'reply','liked',now()),(-11,1,2,2,0,'reaction','laugh',now()),
               (-11,2,2,2,0,'reaction','laugh',now()),(-11,3,2,2,0,'reply','stop',now())""")
    monkeypatch.setenv("JARVIS_VOICE_MOVES", "tech")
    report = await growth.overview(sql,-11)
    assert "поддержали минимум двое 1" in report and "стоп 0" in report
    assert "возможных продолжений 1" in report and "$0.00300 за 1/1" in report
    assert "роутер" not in report
    await sql("UPDATE jarvis_social_events SET signal='stop' WHERE actor=2")
    report = await growth.overview(sql,-11)
    assert "поддержали минимум двое 0" in report and "стоп 1" in report
    await sql(style.LEAVE, (-11,2))
    report = await growth.overview(sql,-11)
    assert "стоп 0" in report and "возможных продолжений 0" in report
    await sql("DELETE FROM jarvis_social_events")
    assert "без оценки 1" in await growth.overview(sql,-11)
    await sql("INSERT INTO prompt_versions VALUES(32,now())")
    review, stats, _ = await growth.evaluate(sql, -11)
    assert review.prompt_version == 32 and not review.changed and not review.samples
    assert "V32 · пока нет ответов" in stats and "V31 · ответов 1" in stats
    await sql("INSERT INTO llm_traces VALUES (-11,2,'persona',0.001,32)")
    assert "V31 · пока нет ответов" in await growth.overview(sql,-11)
