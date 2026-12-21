import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.jarvis_sprint import JarvisSprint
from services import jarvis_style as style, jarvis_trials as trial, jarvis_growth as growth

CHAT = Settings.CHAT_IDS["main"]
READY = growth.Review(50, 2, 3, 8, 6, 3, prompt_version=32)
EMPTY = growth.Review(0, 0, 0, 0, 0, 0, prompt_version=32)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setattr(Settings, "MAX_ID", 42)
    monkeypatch.setattr(Settings, "ADMIN_IDS", [42, 43])
    for key, value in dict(PERSONALITY_CHAT_ID=str(CHAT), PERSONALITY="inject", HUMOR="1",
                           STYLE="shadow", VOICE="inject", VOICE_MOVES="tech").items():
        monkeypatch.setenv("JARVIS_" + key, value)
    monkeypatch.delenv("JARVIS_VOICE_VARIANT", raising=False)


async def setup(db):
    sql = db.execute_query_strict
    await sql("CREATE TABLE prompt_versions(id integer, created_at timestamptz DEFAULT now())")
    await sql("INSERT INTO prompt_versions(id) VALUES(32)")
    for statement in style.SCHEMA + trial.SCHEMA:
        await sql(statement)
    for uid in (42,43):
        await sql("INSERT INTO jarvis_style_members(chat_id,user_id) VALUES(%s,%s)", (CHAT,uid))
    return sql


@pytest.mark.asyncio
async def test_review_race_rollback_and_cooldown(local_db):
    sql = await setup(local_db)
    await trial.refresh(sql, CHAT, EMPTY)
    assert not await sql(trial.LATEST, (CHAT,))
    await asyncio.gather(*(trial.refresh(sql, CHAT, READY) for _ in range(3)))
    assert await sql("SELECT count(*) FROM jarvis_voice_trials") == [(1,)]
    row, = await sql(trial.LATEST, (CHAT,))
    yes, no = trial.card(row)[1]
    assert not await trial.decide(sql, CHAT, 43, yes[1])
    assert not await trial.decide(sql, CHAT-1, 42, yes[1])
    assert await sql(trial.MEMBER, (CHAT,42)) == [(False,)]
    assert sum(await asyncio.gather(*(trial.decide(sql, CHAT, 42, yes[1]) for _ in range(3)))) == 1
    assert not await trial.decide(sql, CHAT, 42, no[1])
    assert await sql(trial.MEMBER, (CHAT,43)) == [(True,)]
    assert not await sql(trial.MEMBER, (CHAT,44))
    row, = await sql(trial.LATEST, (CHAT,))
    undo = trial.card(row)[1][0][1]
    assert await trial.decide(sql, CHAT, 42, undo)
    assert not await trial.decide(sql, CHAT, 42, undo)
    await trial.refresh(sql, CHAT, READY)
    assert await sql(trial.MEMBER, (CHAT,42)) == [(False,)]
    assert (await sql(trial.LATEST, (CHAT,)))[0][1] == "reverted"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["left", "elapsed", "decline", "withdraw"])
async def test_end_conditions(local_db, reason):
    sql = await setup(local_db)
    await trial.refresh(sql, CHAT, READY)
    row, = await sql(trial.LATEST, (CHAT,))
    yes, no = trial.card(row)[1]
    if reason == "decline":
        assert await trial.decide(sql, CHAT, 42, no[1])
    elif reason == "withdraw":
        await trial.refresh(sql, CHAT, EMPTY)
    else:
        assert await trial.decide(sql, CHAT, 42, yes[1])
        if reason == "left":
            await sql(style.LEAVE, (CHAT,43))
            await sql("INSERT INTO jarvis_style_members(chat_id,user_id) VALUES(%s,43)", (CHAT,))
        else:
            await sql("UPDATE jarvis_voice_trials SET decided=now()-interval '169 hours'")
    assert await sql(trial.MEMBER, (CHAT,42)) == [(False,)]
    assert not await trial.decide(sql, CHAT, 42, yes[1])
    await trial.refresh(sql, CHAT, READY)
    row, = await sql(trial.LATEST, (CHAT,))
    assert not trial.card(row)[1]


@pytest.mark.asyncio
async def test_callback_private_owner_only(local_db):
    sql = await setup(local_db)
    await trial.refresh(sql, CHAT, READY)
    handler = JarvisSprint(local_db)
    row, = await sql(trial.LATEST, (CHAT,))
    call = NS(message=NS(chat=NS(type="group", id=CHAT), edit_text=AsyncMock()),
              from_user=NS(id=42, is_bot=False), data=trial.card(row)[1][0][1], answer=AsyncMock())
    await handler.trial(call)
    call.from_user.id = 43
    call.message.chat = NS(type="private", id=43)
    await handler.trial(call)
    call.message.edit_text.assert_not_called()
    call.message.chat.id = call.from_user.id = 42
    await handler.trial(call)
    button = call.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.callback_data.endswith(":undo")


@pytest.mark.asyncio
async def test_marked_windows_only(local_db):
    from services import jarvis_personality as social
    sql = await setup(local_db)
    for statement in social.SCHEMA:
        await sql(statement)
    await sql("""CREATE TABLE messages(id bigserial,user_id bigint,chat_id bigint,name text,
               message_id bigint,reply_to_message_id bigint)""")
    await sql("""CREATE TABLE llm_traces(chat_id bigint,reply_message_id bigint,kind text,
              cost_usd float, created_at timestamptz, data jsonb, prompt_version int DEFAULT 32)""")
    await trial.refresh(sql, CHAT, READY)
    row, = await sql(trial.LATEST, (CHAT,))
    assert await trial.decide(sql, CHAT, 42, trial.card(row)[1][0][1])
    await sql("UPDATE jarvis_voice_trials SET decided=now()-interval '2 hours'")
    for mid, hours, variant in [(10,3,"base"), (20,1,"compact-v1"), (30,1,"base"), (40,5,"base"), (50,1,"")]:
        await sql("INSERT INTO messages(user_id,chat_id,name,message_id,reply_to_message_id) VALUES(0,%s,'Jarvis',%s,%s)",
                  (CHAT,mid,mid-1))
        await sql("INSERT INTO jarvis_style_samples VALUES(%s,42,%s,now())", (CHAT,mid-1))
        await sql("""INSERT INTO llm_traces VALUES(%s,%s,'persona',0.001,now()-%s*interval '1 hour',
                   jsonb_build_object('voice_variant',%s::text))""", (CHAT,mid,hours,variant))
    report = await trial.comparison(sql, CHAT, row[0])
    assert "До · ответов 1" in report and "Проба · ответов 1" in report
    await sql(style.LEAVE, (CHAT,42))
    assert "Пока нет" in await trial.comparison(sql, CHAT, row[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [True, False])
async def test_new_identity_invalidates_trials(local_db, started):
    from dataclasses import replace
    sql = await setup(local_db)
    await trial.refresh(sql, CHAT, READY)
    old, = await sql(trial.LATEST, (CHAT,))
    yes = trial.card(old)[1][0][1]
    if started:
        assert await trial.decide(sql, CHAT, 42, yes)
    await sql("INSERT INTO prompt_versions(id) VALUES(33)")
    assert not await trial.decide(sql, CHAT, 42, yes)
    assert await sql(trial.MEMBER, (CHAT,42)) == [(False,)]
    await trial.refresh(sql, CHAT, READY)
    assert (await sql(trial.LATEST, (CHAT,)))[0][1] == "withdrawn"
    await trial.refresh(sql, CHAT, replace(READY, prompt_version=33))
    new, = await sql(trial.LATEST, (CHAT,))
    assert new[0] != old[0] and new[1] == "pending" and "V33" in new[2]
