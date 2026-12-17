"""Soft controls for background work. llm_traces is telemetry, not a billing ledger."""
import asyncio
import calendar
import logging
import math
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)


def enabled(name):
    return os.getenv("JARVIS_" + name, "").lower() in {"1", "true", "yes", "on"}


def limit():
    value = float(os.getenv("JARVIS_MONTHLY_USD", "14"))
    if not math.isfinite(value) or value <= 0:
        raise ValueError("JARVIS_MONTHLY_USD must be positive")
    return value


@dataclass(frozen=True)
class Report:
    spent: float
    cap: float
    forecast: float
    calls: int
    unpriced: int

    @property
    def mode(self):
        ratio = self.spent / self.cap
        if ratio >= 1:
            return "лимит достигнут"
        if ratio >= .95:
            return "пауза инициатив"
        if ratio >= .85 and self.forecast > self.cap:
            return "экономия"
        return "внимание" if ratio >= .75 else "обычный"

    @property
    def pause_background(self):
        return self.spent >= .95 * self.cap or (
            self.spent >= .85 * self.cap and self.forecast > self.cap)

    def render(self):
        return (f"AI · текущий месяц UTC · все чаты\n"
                f"Учтено ${self.spent:.2f} из ${self.cap:.2f} · прогноз ${self.forecast:.2f}\n"
                f"Остаток по журналу ${max(0, self.cap-self.spent):.2f}\n"
                f"Трассировок {self.calls}, без положительной цены {self.unpriced}\n"
                f"Порог для инициатив — {self.mode}. Данные llm_traces могут быть неполными.")


class AIBudgetService:
    def __init__(self, db):
        self.db = db

    async def report(self, now=None):
        now = now or datetime.now(timezone.utc)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rows = await self.db.execute_query_strict(
            """SELECT COALESCE(SUM(cost_usd),0), COUNT(*),
                      COUNT(*) FILTER (WHERE COALESCE(cost_usd,0)<=0)
               FROM llm_traces WHERE created_at >= %s AND created_at <= %s""",
            (start, now))
        cost, count, unknown = rows[0]
        days = calendar.monthrange(now.year, now.month)[1]
        elapsed = max(1, (now-start).total_seconds()/86400)
        return Report(float(cost), limit(), float(cost)*days/elapsed, count, unknown)

    async def allow_background(self):
        if not enabled("BUDGET_GUARD"):
            return True
        try:
            report = await self.report()
            if enabled("KEY_GUARD"):
                usage = await key_guard.snapshot()
                return not (report.pause_background or usage.pause_background())
            return not report.pause_background
        except Exception:
            log.exception("Budget unavailable, pausing optional AI")
            return False


class BudgetBlocked(RuntimeError):
    """No remote request may start on this route."""


def check_route(provider, kind=None):
    # A key limit cannot cover direct Gemini/Together calls or paid search.
    if provider == "gemini" and kind == "media" and enabled("ALLOW_GEMINI_MEDIA"):
        return
    if enabled("KEY_GUARD") and provider != "openrouter":
        raise BudgetBlocked("Direct route disabled by budget policy")


def _amount(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("Missing amount")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("Invalid amount")
    return number


@dataclass(frozen=True)
class KeyUsage:
    monthly: float
    remaining: float | None

    def pause_background(self):
        now = datetime.now(timezone.utc)
        days = calendar.monthrange(now.year, now.month)[1]
        forecast = self.monthly * days / max(1, now.day - 1 + now.hour / 24)
        return Report(self.monthly, limit(), forecast, 0, 0).pause_background

    def render(self):
        left = ("лимит ключа не задан" if self.remaining is None
                else f"остаток по лимиту ключа ${self.remaining:.2f}")
        return f"OpenRouter · весь ключ за месяц ${self.monthly:.2f}, {left}."


async def read_key():
    from config.settings import Settings
    if not Settings.OPENROUTER_API_KEY:
        raise BudgetBlocked("Missing OpenRouter key")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                "https://openrouter.ai/api/v1/key",
                headers={"Authorization": f"Bearer {Settings.OPENROUTER_API_KEY}"})
            response.raise_for_status()
            data = response.json()["data"]
            remaining = data.get("limit_remaining")
            if remaining is None and data.get("limit") is not None:
                raise ValueError("Missing key balance")
            return KeyUsage(_amount(data["usage_monthly"]),
                            None if remaining is None else _amount(remaining))
    except Exception:
        raise BudgetBlocked("Cannot verify OpenRouter usage") from None


class KeyGuard:
    """Single bot process. Keep a local spending floor while provider totals catch up.

    A reservation is an estimate, not a hard cap. Use a dedicated monthly key limit
    for enforcement across workers, restarts or other users of the same key.
    """
    def __init__(self):
        self.lock = asyncio.Lock()
        self.period = None
        self.last = None
        self.refresh_at = 0
        self.floor = 0.0
        self.reserved = 0.0

    async def _refresh(self):
        period = datetime.now(timezone.utc).strftime("%Y-%m")
        if period != self.period or time.monotonic() >= self.refresh_at:
            usage = await read_key()
            if self.period != period:
                self.floor = 0.0
                self.period = period
            self.floor = max(self.floor, usage.monthly)
            self.last = usage
            self.refresh_at = time.monotonic() + 30
        left = self.last.remaining
        if left is not None:
            left = max(0, left - (self.floor - self.last.monthly) - self.reserved)
        return KeyUsage(self.floor + self.reserved, left)

    async def snapshot(self):
        async with self.lock:
            return await self._refresh()

    async def post(self, client, *args, **kwargs):
        if not enabled("KEY_GUARD"):
            return await client.post(*args, **kwargs)
        reserve = _amount(os.getenv("JARVIS_RESERVE_USD", "0.10"))
        async with self.lock:
            usage = await self._refresh()
            if (not reserve or usage.monthly + reserve > limit()
                    or (usage.remaining is not None and reserve > usage.remaining)):
                raise BudgetBlocked("OpenRouter budget exhausted")
            self.reserved += reserve

        charge = reserve
        try:
            response = await client.post(*args, **kwargs)
            try:
                charge = _amount(response.json()["usage"]["cost"])
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("Unpriced OpenRouter attempt, retaining estimated charge")
            return response
        finally:
            # No await between updates. Cancelled or timed-out calls may still be billed.
            self.reserved = max(0.0, self.reserved - reserve)
            self.floor += charge


key_guard = KeyGuard()
