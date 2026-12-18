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


@pytest.mark.asyncio
async def test_soft_alerts_with_key_guard_off(monkeypatch):
    monkeypatch.setenv("JARVIS_KEY_GUARD", "0")
    monkeypatch.setenv("JARVIS_BUDGET_GUARD", "1")
    db = AsyncMock()
    hm = HealthMonitor(None, db, None)
    hm._check_ai_jobs = hm._check_openrouter_credits = AsyncMock(return_value={})
    for amount, band in [(10.49, 0), (10.50, 75), (11.90, 85), (13.30, 95), (14, 100)]:
        db.execute_query_strict.return_value = [(amount, 10, 0)]
        alerts = await hm._ai_issues()
        assert len(alerts) == bool(band)
        if band:
            assert f"{band}%" in alerts[0]
        assert not await hm._ai_issues()
    budget.read_key.assert_not_called()


@pytest.mark.asyncio
async def test_breakdown_separates_direct_routes():
    from datetime import datetime, timezone
    db = AsyncMock()
    db.execute_query_strict.return_value = [
        ("reaction", True, .12, 4, 1), ("media", False, .4, 3, 2),
        ("<name>", False, 0, 1, 1)]
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    total, details = await budget.AIBudgetService(db).breakdown(now)
    assert total == .12
    assert "реакции $0.120 · 4 / 1" in details
    assert "вне OR · медиа $0.400 · 3 / 2" in details
    assert "<name>" not in details
    db.execute_query_strict.assert_awaited_once_with(budget.ROUTE_COSTS, (now.replace(day=1), now))


@pytest.mark.asyncio
async def test_background_pause_preserves_work(monkeypatch):
    monkeypatch.setenv("JARVIS_KEY_GUARD", "0")
    monkeypatch.setenv("JARVIS_BUDGET_GUARD", "1")
    monkeypatch.setattr(llm_trace, "persist_in_background", Mock())
    h = object.__new__(MoltbotHandlers)
    h.db = AsyncMock()
    h.db.execute_query_strict.return_value = [(13.3, 50, 0)]
    h._last_summary_update = {}
    h._rebuild_summary = AsyncMock()
    h._get_media = Mock()
    h._store_user_message = AsyncMock()
    store = AsyncMock()
    store.pending_batch.return_value = [(123,)]
    h._get_memory_store = Mock(return_value=store)
    await h._extract_memory(1)
    store.active_items.assert_not_called()
    store.advance_cursor.assert_not_called()
    assert not (await h._update_summary(1))[0]
    h._rebuild_summary.assert_not_called()
    assert 1 in h._last_summary_update
    msg = Mock(caption="подпись", video=None)
    await h._store_media_message(msg)
    h._get_media.assert_not_called()
    assert "подпись" in h._store_user_message.await_args.kwargs["text_override"]


@pytest.mark.asyncio
async def test_retry_cannot_spend_last_reserve_twice(monkeypatch):
    monkeypatch.setattr("handlers.moltbot_handlers.key_guard", budget.KeyGuard())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    manager = AsyncMock()
    client = manager.__aenter__.return_value
    client.post.return_value = Mock(status_code=429, json=Mock(return_value={}))
    monkeypatch.setattr(budget.httpx, "AsyncClient", lambda: manager)
    with pytest.raises(budget.BudgetBlocked):
        await object.__new__(MoltbotHandlers)._openrouter_post({}, 2)
    client.post.assert_awaited_once()


@pytest.mark.asyncio
async def test_unsent_budget_warning_survives_cooldown(monkeypatch):
    monkeypatch.setenv("JARVIS_KEY_GUARD", "0")
    monkeypatch.setenv("JARVIS_BUDGET_GUARD", "1")
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    db = Mock()
    db.connection.return_value = AsyncMock()
    db.get_pool_status.return_value = {}
    db.execute_query_strict = AsyncMock(return_value=[(10.5, 5, 0)])
    bot = AsyncMock()
    bot.send_message.side_effect = [TimeoutError(), None]
    hm = HealthMonitor(bot, db, Mock(_redis=None))
    hm._check_ai_jobs = hm._check_openrouter_credits = AsyncMock(return_value={})
    await hm._check_health()
    assert not hm._ai_alerted
    await hm._check_health()
    bot.send_message.assert_awaited_once()
    hm._last_alert_time = 0
    await hm._check_health()
    assert bot.send_message.await_count == 2
    assert "75%" in bot.send_message.await_args.args[1]
    assert "ledger_75" in hm._ai_alerted
