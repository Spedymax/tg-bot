"""Replays with synthetic IDs, no Telegram session or paid calls."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from config.settings import Settings
from handlers import moltbot_handlers as molt
from handlers.personality_handlers import PersonalityHandlers
from services import jarvis_personality as social, memory_v2

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
CHAT = -321


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")


def ev(actor, target, signal, age=0, owner=0):
    return actor, target, 1000+target, owner, signal, NOW-timedelta(hours=age)


@pytest.mark.parametrize("text,expected", [
    ("Ахаха", "laugh"), ("Ору 😂", "laugh"), ("Спасибо, выручил", "warm"),
    ("Ну что, реванш?", "duel"), ("хватит, ахаха", "stop"),
    ("мне плохо, спасибо", None), ("ну ладно", None)])
def test_classification(text, expected):
    assert social.text_signal(text) == expected


def test_per_user_mood_decay_and_dedup():
    events = [ev(1, 21, "laugh"), ev(1, 21, "warm"), ev(1, 22, "laugh"), ev(2, 22, "warm")]
    a, b = [social.derive(events, uid, NOW) for uid in (1, 2)]
    assert a.count == 2 and b.count == 1
    assert a.mood == b.mood == "игривое"
    assert "подхватить" in a.tone and b.tone == "обычно"
    assert social.derive(events, 1, NOW+timedelta(hours=5)).mood == "ровное"
    assert social.derive(events, 1, NOW+timedelta(days=12)).tone == "обычно"
    assert not social.derive(events, 1, NOW+timedelta(days=31)).count
    assert not a.hint("Срочно, помогите")
    assert a.interest not in a.hint("Давай играть")
    assert a.interest in a.hint("Чем увлекаешься?")


def test_one_stop_immediate_and_temporary():
    rows = [ev(1, 5, "stop", 1), ev(1, 5, "laugh"), ev(2, 4, "laugh")]
    assert social.derive(rows, 1, NOW).tone == "пауза"
    assert social.derive(rows, 2, NOW).tone != "пауза"
    assert social.derive(rows, 1, NOW+timedelta(days=1)).tone == "обычно"


def test_reactions_change_only_relevant_eligible_episodes():
    rows = [ev(1, 8, "laugh", owner=3), ev(2, 8, "warm", owner=3),
            ev(1, 9, "warm", owner=3), ev(3, 9, "warm", owner=3)]
    state = social.derive(rows, 1, NOW)
    assert state.moments == {1008} and state.count == 0
    base = dict(kind="episode", text="test", fts=.1, confidence=.8)
    items = [dict(base, id=1), dict(base, id=2, source_message_ids=[1008]),
             dict(base, id=3, source_message_ids=[1008], sensitive=True),
             dict(base, id=4, source_message_ids=[1008], kind="profile_fact"),
             dict(base, id=5, source_message_ids=[1008], fts=0)]
    normal = memory_v2.rank(items, 1, set(), NOW)
    ranked = memory_v2.rank(items, 1, set(), NOW, state.moments)
    assert [r["id"] for r in normal] == [1, 2, 3, 4]
    assert [r["id"] for r in ranked] == [2, 1, 3, 4]
    assert ranked[2:] == normal[2:]


@pytest.mark.asyncio
async def test_removal_of_reaction_is_not_new_positive_feedback():
    h = object.__new__(molt.MoltbotHandlers)
    h.personality = AsyncMock()
    h._store_feedback = AsyncMock()
    await h._record_reaction_feedback(NS(chat=NS(id=CHAT), message_id=25, date=NOW,
        old_reaction=[NS(type="emoji", emoji="🤣")], new_reaction=[], user=NS(id=7, is_bot=False)))
    h.personality.record.assert_awaited_once_with(CHAT, 7, 25, "reaction", "neutral", NOW)
    h._store_feedback.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_or_wrong_group_does_not_store(monkeypatch):
    db = AsyncMock()
    service = social.PersonalityService(db)
    for mode, chat in [("off", CHAT), ("inject", 4), ("inject", CHAT-1), ("typo", CHAT)]:
        monkeypatch.setenv("JARVIS_PERSONALITY", mode)
        await service.record(chat, 1, 3, "reaction", "warm", NOW)
        assert await service.state(chat, 1) is None
    db.execute_query_strict.assert_not_called()


@pytest.mark.asyncio
async def test_per_turn_isolation_and_fallback(monkeypatch):
    h = object.__new__(molt.MoltbotHandlers)
    h.db = AsyncMock()
    h.personality = AsyncMock()
    h._retrieve_memory = AsyncMock(return_value="")
    h._mark_memory_used = AsyncMock()
    h._persona_overlay = Mock(return_value="")
    h._vow_overlay = Mock(return_value="")
    monkeypatch.setattr(molt.llm_trace, "persist_in_background", Mock())
    scenes = [ev(1, 5, "duel"), ev(1, 8, "duel"), ev(2, 4, "stop")]
    h.personality.state.side_effect = lambda chat, uid: social.derive(scenes, uid, NOW)

    async def simulate(sender, text, ctx, history, chat):
        await asyncio.sleep(0)
        first = await h._build_context_snapshot(sender, text, ctx, history, chat)
        second = await h._build_context_snapshot(sender, text, ctx, history, chat)
        assert first.messages[0] == second.messages[0]
        assert "соперничество" not in first.messages[0]["content"]
        assert first.messages[-1]["content"] == "Тёзка: играем?"
        return first.messages[-2]["content"]

    h._ask_moltbot_routed_untraced = simulate

    async def run(uid):
        return await h._ask_moltbot_routed("Тёзка", "играем?", "чат", [], CHAT, actor_id=uid)

    a, b = await asyncio.gather(run(1), run(2))
    assert "соперничество" in a and "просил остановиться" not in a
    assert "просил остановиться" in b and "соперничество" not in b
    assert h.personality.state.await_count == 2
    assert molt._SOCIAL_TURN.get() is None
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert "соперничество" not in await run(1)
    assert h.personality.state.await_count == 2
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    h.personality.state.side_effect = RuntimeError("offline")
    assert "соперничество" not in await run(1)
    assert molt._SOCIAL_TURN.get() is None


@pytest.mark.asyncio
async def test_private_commands():
    service = AsyncMock()
    h = PersonalityHandlers(service)
    m = NS(chat=NS(type="supergroup", id=CHAT), from_user=NS(id=1, is_bot=False),
           text="/jarvis_me", sender_chat=None, answer=AsyncMock())
    await h.report(m)
    m.answer.assert_not_called()
    await h.personal(m)
    service.state.assert_not_called()
    m.chat.type = "private"
    await h.report(m)
    service.state.assert_not_called()
    m.text = "/jarvis_me off"
    await h.personal(m)
    service.preference.assert_awaited_once_with(CHAT, 1, "off")
    m.from_user.id = Settings.ADMIN_IDS[0]
    service.state.return_value = social.derive([], 1, NOW)
    await h.report(m)
    assert "Настроение" in m.answer.await_args.args[0]


def test_no_false_stop_and_no_fragment_matching():
    assert social.text_signal("хватит денег на игру?") is None
    assert social.text_signal("нам не хватит времени") is None
    assert social.text_signal("гуляю по двору") is None
    assert social.text_signal("Джарвис, хватит уже") == "stop"


def test_repeated_disapproval_quiets_voice_temporarily():
    rows = [ev(1, 21, "cool"), ev(2, 22, "stop")]
    assert "спокойно" in social.derive(rows, 3, NOW).hint("Что играем?")
    assert social.derive(rows, 3, NOW+timedelta(hours=5)).hint("Что играем?") == ""


@pytest.mark.asyncio
async def test_pause_never_changes_shadow_or_private_chats(monkeypatch):
    s = social.PersonalityService(AsyncMock())
    s.db.execute_query_strict.return_value = [(1,)]
    assert not await s.paused(12, 12)
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert not await s.paused(CHAT, 12)
    s.db.execute_query_strict.assert_not_called()
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    assert await s.paused(CHAT, 12)
    assert s.db.execute_query_strict.await_args.args[1] == (CHAT, 12)


@pytest.mark.asyncio
async def test_pause_suppresses_automatic_flashback_and_emoji(monkeypatch):
    from aiogram import Router
    h = object.__new__(molt.MoltbotHandlers)
    h.router = Router()
    h.personality = AsyncMock()
    h.personality.paused.return_value = True
    h.sprint = AsyncMock()
    h._store_user_message = AsyncMock()
    h._maybe_update_summary = Mock()
    h._maybe_extract_memory = Mock()
    h._maybe_react = AsyncMock()
    h._register()
    monkeypatch.setenv("JARVIS_FLASHBACKS", "1")
    callback = next(x.callback for x in h.router.message.handlers
                    if x.callback.__name__ == "handle_probabilistic")
    await callback(NS(chat=NS(id=CHAT), from_user=NS(id=101)))
    h.personality.paused.assert_awaited_once_with(CHAT, 101)
    h.sprint.flashback.assert_not_called()
    h._maybe_react.assert_not_called()
    h._store_user_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_profile_links_only_to_own_evidence(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-100321654")
    service = AsyncMock()
    rows = [ev(1, 21, "stop", 1), ev(1, 22, "laugh"), ev(2, 23, "warm")]
    service.state.return_value = social.derive(rows, 1, NOW)
    h = PersonalityHandlers(service)
    m = NS(chat=NS(type="private", id=1), from_user=NS(id=1, is_bot=False),
           text="/jarvis_me", sender_chat=None, answer=AsyncMock())
    await h.personal(m)
    text = m.answer.await_args.args[0]
    assert "https://t.me/c/321654/21" in text
    assert "/22" not in text and "/23" not in text
    assert "просьба остановиться" in text


@pytest.mark.asyncio
async def test_three_friends_personal_stop_and_shared_quiet(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(social, "datetime", Clock)
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    db = AsyncMock()
    service = social.PersonalityService(db)
    events = [ev(1, 21, "stop", 1)]
    async def sql(query, params):
        if query == social.RECENT:
            return events
        if query == social.jarvis_humor.RECENT:
            return [(21, 1, "stop", "Суд постановил")]
        return []
    db.execute_query_strict.side_effect = sql
    first, second, third = [await service.state(CHAT, uid) for uid in (1, 2, 3)]
    assert first.tone == "пауза"
    for other in (second, third):
        assert other.tone == "обычно" and not other.humor
        assert not other.hint("срочно помогите")
    events.extend([ev(2, 22, "stop", 1), ev(1, 24, "laugh"), ev(2, 25, "laugh")])
    assert social.derive(events, 3, NOW).mood.startswith("тихое")
    assert social.derive(events, 3, NOW + timedelta(hours=5)).mood == "ровное"
    assert social.derive(events, 1, NOW + timedelta(hours=5)).tone == "пауза"
