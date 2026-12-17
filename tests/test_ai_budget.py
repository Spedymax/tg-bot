"""Offline checks for the optional, OpenRouter-only spending policy."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from config.settings import Settings
from handlers.moltbot_handlers import MoltbotHandlers
from services import ai_budget as budget, llm_trace
from services.health_monitor import HealthMonitor


@pytest.fixture(autouse=True)
def policy(monkeypatch):
    monkeypatch.setenv("JARVIS_MONTHLY_USD", "14")
    monkeypatch.setenv("JARVIS_RESERVE_USD", "0.10")
    monkeypatch.setenv("JARVIS_KEY_GUARD", "1")
    monkeypatch.delenv("JARVIS_ALLOW_GEMINI_MEDIA", raising=False)
    monkeypatch.setattr(budget, "read_key", AsyncMock(return_value=budget.KeyUsage(13.9, None)))


def response(cost):
    result = Mock()
    result.json.return_value = {"usage": {"cost": cost}}
    return result


@pytest.mark.asyncio
async def test_two_requests_compete_for_last_reserve():
    guard = budget.KeyGuard()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def hold():
        entered.set()
        await finish.wait()
        return response(.04)

    client = AsyncMock()
    client.post.side_effect = hold
    first = asyncio.create_task(guard.post(client))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        with pytest.raises(budget.BudgetBlocked):
            await guard.post(client)
    finally:
        finish.set()
        await first
    assert (await guard.snapshot()).monthly == pytest.approx(13.94)
    assert guard.reserved == pytest.approx(0)
    client.post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [budget.KeyUsage(14, None), budget.KeyUsage(2, 0.02)])
async def test_total_or_key_cap_denies_http(usage):
    budget.read_key.return_value = usage
    client = AsyncMock()
    with pytest.raises(budget.BudgetBlocked):
        await budget.KeyGuard().post(client)
    client.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_price_and_timeout_keep_reserve():
    guard = budget.KeyGuard()
    budget.read_key.return_value = budget.KeyUsage(0, None)
    client = AsyncMock()
    client.post.side_effect = [response(None), TimeoutError()]
    await guard.post(client)
    with pytest.raises(TimeoutError):
        await guard.post(client)
    assert guard.floor == pytest.approx(.2)
    guard.refresh_at = 0
    assert (await guard.snapshot()).monthly == pytest.approx(.2)
    guard.period = "2024-01"
    assert (await guard.snapshot()).monthly == 0


@pytest.mark.asyncio
async def test_offline_policy_and_disabled_mode(monkeypatch):
    budget.read_key.side_effect = budget.BudgetBlocked("offline")
    client = AsyncMock()
    guard = budget.KeyGuard()
    with pytest.raises(budget.BudgetBlocked):
        await guard.post(client)
    client.post.assert_not_awaited()
    monkeypatch.delenv("JARVIS_KEY_GUARD")
    await guard.post(client)
    client.post.assert_awaited_once()
    budget.check_route("gemini")


@pytest.mark.asyncio
async def test_external_routes_do_not_bypass_key(monkeypatch):
    monkeypatch.setattr(llm_trace, "persist_in_background", Mock())
    send = Mock()
    with pytest.raises(budget.BudgetBlocked):
        llm_trace.call_sync("media", "gemini", "model", send)
    for provider in ("together", "gemini", "brave"):
        with pytest.raises(budget.BudgetBlocked):
            await llm_trace.call("test", provider, "model", send)
    send.assert_not_called()


@pytest.mark.asyncio
async def test_alert_deduplication(monkeypatch):
    hm = HealthMonitor(None, None, None)
    hm._check_ai_jobs = AsyncMock(return_value={})
    hm._check_openrouter_credits = AsyncMock(return_value={})
    monkeypatch.setattr("services.health_monitor.key_guard", budget.KeyGuard())
    assert "OpenRouter" in (await hm._ai_issues())[0]
    assert not await hm._ai_issues()


@pytest.mark.asyncio
async def test_key_response_and_invalid_cost(monkeypatch):
    monkeypatch.setattr(Settings, "OPENROUTER_API_KEY", "fake")
    client = AsyncMock()
    result = Mock()
    result.json.return_value = {"data": {"usage_monthly": 7.19, "limit_remaining": None}}
    client.get.return_value = result
    manager = AsyncMock()
    manager.__aenter__.return_value = client
    monkeypatch.setattr(budget.httpx, "AsyncClient", lambda **kw: manager)
    assert (await original_read()).monthly == 7.19
    result.json.return_value = {"data": {"usage_monthly": "nan"}}
    with pytest.raises(budget.BudgetBlocked):
        await original_read()


original_read = budget.read_key


@pytest.mark.asyncio
async def test_media_exception_only_allows_gemini_media(monkeypatch):
    monkeypatch.setenv("JARVIS_ALLOW_GEMINI_MEDIA", "1")
    monkeypatch.setattr(llm_trace, "persist_in_background", Mock())
    send = AsyncMock(return_value={"usage": {}})
    await llm_trace.call("media", "gemini", "model", send)
    sync_send = Mock(return_value={"usage": {}})
    llm_trace.call_sync("media", "gemini", "model", sync_send)
    for kind, provider in [("persona", "gemini"), ("summary", "gemini"), ("media", "together")]:
        with pytest.raises(budget.BudgetBlocked):
            await llm_trace.call(kind, provider, "model", send)
    send.assert_awaited_once()
    sync_send.assert_called_once()


@pytest.mark.asyncio
async def test_exhaustion_does_not_trigger_paid_persona_fallback(monkeypatch):
    monkeypatch.setenv("JARVIS_ALLOW_GEMINI_MEDIA", "1")
    h = object.__new__(MoltbotHandlers)
    h._call_openrouter = AsyncMock(side_effect=budget.BudgetBlocked("cap"))
    h._call_gemini_text = AsyncMock()
    h._call_together = AsyncMock()
    with pytest.raises(budget.BudgetBlocked):
        await h._call_persona("Test", "hello", "chat")
    h._call_gemini_text.assert_not_called()
    h._call_together.assert_not_called()
