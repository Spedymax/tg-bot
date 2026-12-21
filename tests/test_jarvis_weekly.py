from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from apscheduler.triggers.cron import CronTrigger

from config.settings import Settings
from services import jarvis_weekly as w, jarvis_personality as social


@pytest.mark.asyncio
async def test_schedule():
    scheduler = Mock()
    await w.install(scheduler, AsyncMock(), None, None)
    args = scheduler.add_job.call_args.kwargs
    trigger = CronTrigger(**{k: args[k] for k in ("day_of_week", "hour", "minute", "timezone")})
    run = trigger.get_next_fire_time(None, datetime(2026, 3, 25, tzinfo=timezone.utc))
    assert run.isoformat() == "2026-03-30T13:00:00+02:00"
    a, b = w.period(run)
    assert b.timestamp() - a.timestamp() == 167 * 3600


def test_evidence():
    scenes, counts, _ = w.prepare([(i, "как катка", "пинг съел роутер", None) for i in range(4)],
                                  [(1, None, 1, "laugh"), (1, None, 1, "liked"), (2, None, 2, "stop")])
    assert counts == {"positive": 1, "unknown": 2, "stop": 1}
    assert scenes[0][0] == 2
    assert not w.suggestions('{"issues":[{"kind":"repeat","examples":[1,1,3,44]}]}', scenes, -100123)
    result = w.suggestions('{"issues":[{"kind":"<b>","examples":[1,2]},'
                           '{"kind":"repeat","examples":[1,2]}]}', scenes, -100123)
    assert len(result) == 1 and result[0].count("https://t.me/c/123/") == 2


@pytest.mark.asyncio
async def test_weekly(local_db, monkeypatch):
    chat = Settings.CHAT_IDS["main"]
    monkeypatch.setattr(Settings, "ADMIN_IDS", [Settings.MAX_ID])
    for key, value in dict(STYLE="shadow", PERSONALITY="inject", PERSONALITY_CHAT_ID=str(chat),
                           HUMOR="1", BUDGET_GUARD="1", WEEKLY_REVIEW="1").items():
        monkeypatch.setenv("JARVIS_" + key, value)
    sql = local_db.execute_query_strict
    for statement in social.SCHEMA + w.jarvis_style.SCHEMA + w.jarvis_trials.SCHEMA + (w.SCHEMA,):
        await sql(statement)
    await sql("""CREATE TABLE messages(id bigserial,user_id bigint,chat_id bigint,name text,
               message_id bigint,reply_to_message_id bigint,message_text text,timestamp timestamp)""")
    await sql("CREATE TABLE prompt_versions(id integer, created_at timestamptz)")
    await sql("INSERT INTO prompt_versions VALUES(32,now()-interval '16 days')")
    await sql("""CREATE TABLE llm_traces(chat_id bigint,reply_message_id bigint,kind text,cost_usd float,
              prompt_version int DEFAULT 32)""")
    await sql("INSERT INTO jarvis_style_members(chat_id,user_id,since) VALUES(%s,1,now()-interval '16 days')", (chat,))
    now = datetime.now(w.ZONE)
    start, end = w.period(now)
    post, bot = AsyncMock(), AsyncMock()
    assert (await w.build(local_db, chat, start, end, post))[2] == 0
    for i in (1, 3):
        at = (start + timedelta(days=i)).astimezone(timezone.utc).replace(tzinfo=None)
        await sql("""INSERT INTO messages(user_id,chat_id,name,message_id,reply_to_message_id,message_text,timestamp)
                   VALUES (1,%s,'a',%s,NULL,'как катка',%s),(0,%s,'Jarvis',%s,%s,'пинг съел роутер',%s)""",
                  (chat, i, at, chat, i+1, i, at))
        await sql("INSERT INTO llm_traces VALUES (%s,%s,'persona',0.001)", (chat,i+1))
    await sql("INSERT INTO jarvis_style_samples SELECT chat_id,user_id,message_id,timestamp FROM messages WHERE user_id>0")
    monkeypatch.setattr(w.AIBudgetService, "allow_background", AsyncMock(return_value=False))
    assert "по бюджету" in (await w.build(local_db, chat, start, end, post))[1]
    post.assert_not_awaited()
    monkeypatch.setattr(w.AIBudgetService, "allow_background", AsyncMock(return_value=True))

    async def trace(kind, provider, model, fn, **kw):
        return await fn()
    monkeypatch.setattr(w.llm_trace, "call", trace)
    post.return_value = {"choices": [{"message": {"content": '{"issues":[{"kind":"repeat","examples":[1,2]}]}'}}]}
    await w.send(local_db, bot, post, now)
    await w.send(local_db, bot, post, now)
    post.assert_awaited_once()
    bot.send_message.assert_awaited_once()
    owner, text = bot.send_message.await_args.args
    assert owner == Settings.MAX_ID and "Повтор одной шутки" in text
    assert (await sql("SELECT state FROM jarvis_weekly_reviews"))[0][0] == "sent"
