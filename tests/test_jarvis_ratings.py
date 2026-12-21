import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.jarvis_sprint import JarvisSprint
from services import jarvis_ratings as ratings, jarvis_personality as social, jarvis_style as style
from services.command_menu import menu

CHAT = Settings.CHAT_IDS["main"]


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setattr(Settings, "MAX_ID", 11)
    monkeypatch.setattr(Settings, "ADMIN_IDS", [11, 12])
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    monkeypatch.delenv("JARVIS_RATINGS", raising=False)


async def setup(db):
    sql = db.execute_query_strict
    for statement in social.SCHEMA + style.SCHEMA:
        await sql(statement)
    await sql("""CREATE TABLE messages(user_id bigint,chat_id bigint,name text,
               message_id bigint,reply_to_message_id bigint,timestamp timestamp DEFAULT localtimestamp)""")
    await sql("CREATE TABLE llm_traces(chat_id bigint,reply_message_id bigint,kind text,prompt_version int)")
    for uid in (11, 12, 13):
        await sql(style.JOIN, (CHAT, uid, CHAT, uid))
    await sql("INSERT INTO messages VALUES(11,%s,'A',1,NULL),(0,%s,'Jarvis',2,1)", (CHAT, CHAT))
    await sql("INSERT INTO jarvis_style_samples VALUES(%s,11,1,now())", (CHAT,))
    await sql("INSERT INTO llm_traces VALUES (%s,2,'persona',32),(%s,2,'persona',32)", (CHAT, CHAT))
    return sql


@pytest.mark.asyncio
async def test_revise_concurrent_and_remove(local_db):
    sql = await setup(local_db)
    await asyncio.gather(*(ratings.rate(sql, CHAT, 12, "jrate:2:hit") for _ in range(3)))
    first, = await sql(ratings.READ, (CHAT,))
    assert first[:4] == (32,2,"hit",1)
    await ratings.rate(sql, CHAT, 12, "jrate:2:long")
    await ratings.rate(sql, CHAT, 13, "jrate:2:long")
    rows = await sql(ratings.READ, (CHAT,))
    assert len(rows) == 1 and rows[0][:4] == (32,2,"long",2)
    assert "разных ответах" not in ratings.report(rows, CHAT)
    assert "Затянул ×1" in ratings.summary(rows, 32)
    assert "Затянул" not in ratings.summary(rows, 33)
    await ratings.rate(sql, CHAT, 12, "jrate:2:clear")
    assert (await sql(ratings.READ,(CHAT,)))[0][3] == 1
    await sql(style.LEAVE, (CHAT,13))
    assert not await sql(ratings.READ, (CHAT,))
    await ratings.rate(sql, CHAT, 12, "jrate:2:fact")
    await sql(style.LEAVE, (CHAT,11))
    assert not await sql("SELECT * FROM jarvis_reply_ratings")


@pytest.mark.asyncio
async def test_recheck_at_click(local_db):
    sql = await setup(local_db)
    for chat, user, data in [(CHAT-1,12,"jrate:2:hit"), (CHAT,99,"jrate:2:hit"),
                             (CHAT,12,"jrate:1:hit"), (CHAT,12,"jrate:2:unknown")]:
        await ratings.rate(sql, chat, user, data)
    assert not await sql(ratings.READ, (CHAT,))
    assert await sql(ratings.ONE, (CHAT,12,2))
    await sql("UPDATE llm_traces SET kind='reaction'")
    await ratings.rate(sql, CHAT, 12, "jrate:2:hit")
    assert not await sql("SELECT * FROM jarvis_reply_ratings")
    await sql("UPDATE llm_traces SET kind='persona'")
    await sql("INSERT INTO jarvis_social_prefs VALUES(%s,11,true)", (CHAT,))
    assert not await sql(ratings.ONE, (CHAT,12,2))
    await sql("DELETE FROM jarvis_social_prefs")
    await sql("UPDATE jarvis_style_samples SET sent=now()-interval '31 days'")
    assert not await sql(ratings.ONE, (CHAT,12,2))


@pytest.mark.asyncio
async def test_handlers_and_menu(local_db, monkeypatch):
    await setup(local_db)
    h = JarvisSprint(local_db)
    group = NS(type="supergroup", id=CHAT)
    m = NS(chat=group, from_user=NS(id=12,is_bot=False), sender_chat=None, forward_origin=None,
           via_bot=None, reply_to_message=NS(chat=group,message_id=2), answer=AsyncMock())
    await h.rating_card(m)
    markup = m.answer.await_args.kwargs["reply_markup"]
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert len(buttons) == 8 and all(len(b.callback_data) <= 64 for b in buttons)
    call = NS(message=m, from_user=m.from_user, data=buttons[0].callback_data, answer=AsyncMock())
    await h.rating_vote(call)
    assert "Зашло" in call.answer.await_args.args[0]
    m.chat, m.text = NS(type="private",id=12), "/humor review"
    await h.admin(m)
    assert "владельцу" in m.answer.await_args.args[0]
    m.chat.id = m.from_user.id = 11
    await h.admin(m)
    assert "V32 · #2" in m.answer.await_args.args[0] and m.answer.await_args.kwargs["protect_content"]
    assert "rate" in {c.command for c in menu(CHAT,CHAT)}
    assert "rate" not in {c.command for c in menu(CHAT,CHAT-1)}
    monkeypatch.setenv("JARVIS_RATINGS","0")
    assert "rate" not in {c.command for c in menu(CHAT,CHAT)}


def test_pagination_and_version_boundaries():
    rows = [(32, mid, "repeat", 1, None) for mid in range(7)] + [(31, 99, "fact", 2, None)]
    first = ratings.report(rows, CHAT)
    assert first.count("https://t.me/c/") == 6 and "/humor review 2" in first
    assert "Повтор ×7" in first and "Сверить утверждение" not in first
    assert "V31 · #99" in ratings.report(rows, CHAT, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["personal", "cringe"])
async def test_trial_requires_distinct_people_and_replies(local_db, monkeypatch, reason):
    from services import jarvis_trials as trial, jarvis_growth as growth
    monkeypatch.setenv("JARVIS_VOICE", "inject")
    monkeypatch.setenv("JARVIS_VOICE_MOVES", "tech")
    monkeypatch.delenv("JARVIS_VOICE_VARIANT", raising=False)
    sql = await setup(local_db)
    await sql("CREATE TABLE prompt_versions(id integer, created_at timestamptz DEFAULT now())")
    await sql("INSERT INTO prompt_versions(id) VALUES(32)")
    for statement in trial.SCHEMA:
        await sql(statement)
    await sql("INSERT INTO messages VALUES(0,%s,'Jarvis',3,1)", (CHAT,))
    await sql("INSERT INTO llm_traces VALUES (%s,3,'persona',31)", (CHAT,))
    review = growth.Review(10, 2, 1, 0, 0, 2, prompt_version=32)

    async def refresh():
        await trial.refresh(sql, CHAT, review, rated=True)
        return await sql(trial.LATEST, (CHAT,))

    for uid in (12, 13):
        await ratings.rate(sql, CHAT, uid, f"jrate:2:{reason}")
    assert not await refresh()
    await ratings.rate(sql, CHAT, 13, f"jrate:3:{reason}")
    assert not await refresh()  # V31 doesn't count towards V32
    await sql("UPDATE llm_traces SET prompt_version=32 WHERE reply_message_id=3")
    await ratings.rate(sql, CHAT, 12, "jrate:2:clear")
    assert not await refresh()  # only one voter
    await ratings.rate(sql, CHAT, 12, "jrate:2:repeat")
    assert not await refresh()
    await ratings.rate(sql, CHAT, 12, f"jrate:2:{reason}")
    row, = await refresh()
    assert row[6] == "scene-v1" and row[1] == "pending"
    assert (await refresh())[0][0] == row[0]
    assert await sql(trial.MEMBER, (CHAT,12)) == [("",)]
    yes = trial.card(row)[1][0][1]
    assert not await trial.decide(sql, CHAT, 12, yes)
    assert await trial.decide(sql, CHAT, 11, yes)
    assert await sql(trial.MEMBER, (CHAT,12)) == [("scene-v1",)]
    await ratings.rate(sql, CHAT, 12, "jrate:2:clear")
    await ratings.rate(sql, CHAT, 13, "jrate:2:clear")
    assert await sql(trial.MEMBER, (CHAT,12)) == [("",)]
    await ratings.rate(sql, CHAT, 12, f"jrate:2:{reason}")
    assert (await refresh())[0][1] == "withdrawn"
    assert await sql("SELECT rating_targets FROM jarvis_voice_trials") == [(None,)]
