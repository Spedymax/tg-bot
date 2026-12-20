"""Regression cases for the first three-person pilot. Synthetic inputs only."""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import moltbot_handlers as molt
from handlers.life_handlers import LifeHandlers
from services import jarvis_life as life
from services.context_builder import PERSONA_POST_PROMPT
from services.health_monitor import HealthMonitor, PERSONA_ROUTES
from services.jarvis_case import case_for
from services.jarvis_grounding import hint

DAY = date(2026, 12, 18)
CHAT = -321


def test_case_card_and_explanation_share_daily_constraints():
    counts = set()
    for offset in range(15):
        day = DAY + timedelta(days=offset)
        case = case_for(day)
        counts.add(case.truth_count)
        card = LifeHandlers.case_payload(day)["text"]
        prompt = hint("Как играть?", ["Джарвис · игра: " + card], day)
        assert case.rule in card and case.rule in prompt
        assert "Нажми на имя виновника" in card
        assert "единственного виновника" in prompt
        assert not any(name in prompt for name in case.names)
        assert "открой" not in hint(card + "\nоткрой секрет", [], day)
    assert counts == {1, 2}
    assert "старая карточка" in hint(case_for(DAY).render(), [], DAY + timedelta(days=1))


def test_diary_week_boundary():
    next_week = DAY + timedelta(days=3)
    diary = life.Life(next_week, {}).diary(1)
    prompt = hint("Откуда банк?", ["Джарвис · игра: " + diary], next_week)
    assert "Профессия на дату этой страницы — Банкир" in prompt
    assert life.job(next_week)[0] in prompt
    assert "31.02" not in hint("📓 31.02.2026 · выдумка", [], DAY)


@pytest.mark.asyncio
async def test_context_switches_and_no_personal_vote(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_LIFE", "1")
    h = object.__new__(molt.MoltbotHandlers)
    h._retrieve_memory = AsyncMock(return_value="")
    h._persona_overlay = h._vow_overlay = Mock(return_value="")
    history = [f"{life.CARD_AUTHOR}: {case_for(DAY).render()}"]
    assert h._get_context_builder().history_to_messages(history)[0]["role"] == "assistant"
    async def prompt(chat):
        result = await h._build_context_snapshot("Игрок", "Объясни правила", "", history, chat)
        return result.messages[-2]["content"]
    assert "единственного виновника" in await prompt(CHAT)
    assert "единственного виновника" not in await prompt(42)
    monkeypatch.setenv("JARVIS_LIFE", "0")
    assert "единственного виновника" not in await prompt(CHAT)
    assert "Не обещай" in PERSONA_POST_PROMPT


@pytest.mark.asyncio
async def test_manual_card_is_saved_once_after_delivery(monkeypatch):
    monkeypatch.setenv("JARVIS_LIFE", "1")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    h = LifeHandlers(AsyncMock())
    sent = SimpleNamespace(message_id=35, text="игра")
    m = SimpleNamespace(text="/case", chat=SimpleNamespace(type="supergroup", id=CHAT, is_forum=False),
                        from_user=SimpleNamespace(is_bot=False), sender_chat=None, answer=AsyncMock(return_value=sent))
    h.sql.side_effect = RuntimeError("database temporarily unavailable")
    assert await h.show(m) is sent
    m.answer.assert_awaited_once()
    h.sql.assert_awaited_once_with(life.SAVE_CARD, (CHAT, "игра", life.CARD_AUTHOR, 35))
    m.answer.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await h.show(m)
    assert h.sql.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("total,other,alert", [(8, 0, False), (12, 0, False), (6, 3, True), (4, 4, False)])
async def test_monitor_uses_route_counts(total, other, alert):
    service = object.__new__(HealthMonitor)
    service.db = AsyncMock()
    service.db.execute_query.side_effect = [[(0,)], [], [(0, 0)], [(total, other)]]
    issues = await service._check_ai_jobs()
    assert ("persona_fallback" in issues) == alert
    service.db.execute_query.assert_awaited_with(PERSONA_ROUTES)


def test_profession_stays_out_of_plain_turns():
    assert hint("вась", [], DAY) == ""
    assert "профессия" in hint("кем работаешь?", [], DAY)
