from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.life_handlers import LifeHandlers
from services.jarvis_autonomy import Autonomy, CLAIM, SEEN, FINISH, SKIP, describe, edition, suitable
from services.jarvis_life import KYIV
from services.jarvis_player import Profile
from services.jarvis_economy import reserve

DAY = datetime(2026, 12, 18, 14, tzinfo=KYIV)
ACTIVE = [(i % 2 + 1, "где наш чайник", 300 + i, 100 - i, 50 - i) for i in range(5)]


@pytest.fixture
def auto(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY", "off")
    director = SimpleNamespace(chat=-11, allow=AsyncMock(return_value=True))
    handler = SimpleNamespace(sql=AsyncMock(), director=director, player=None, economy=None,
                              case_payload=LifeHandlers.case_payload)
    service = Autonomy(AsyncMock(), handler, -11, lambda chat: False)
    service.skip = AsyncMock(return_value=None)
    service.finish = AsyncMock()
    return service


def test_lull():
    assert suitable(ACTIVE)
    assert not suitable(ACTIVE[:2])
    assert not suitable([(1, "хаха", 300)] * 5)
    assert not suitable([(1, "мне плохо", 220)] + ACTIVE)
    assert not suitable([(0, "игра", 59)] + ACTIVE)
    assert not suitable([(1, "привет", 1)] + ACTIVE)
    assert suitable([(1, "привет", 1)] + ACTIVE, immediate=True)
    assert not suitable([(1, "стоп", 1)] + ACTIVE, immediate=True)


@pytest.mark.asyncio
async def test_auto_case(auto):
    auto.sql.side_effect = [[], ACTIVE, ACTIVE, [(1,)]]
    await auto.tick(DAY)
    assert auto.sql.await_args.args[0] == CLAIM
    kwargs = auto.bot.send_message.await_args.kwargs
    assert len(kwargs["reply_markup"].inline_keyboard) == 3 and kwargs["disable_notification"]
    auto.bot.send_message.assert_awaited_once()
    auto.finish.assert_awaited_once_with(1, "sent")


@pytest.mark.asyncio
async def test_quota_and_restart(auto):
    auto.sql.side_effect = [[({}, False)], [({"case": DAY.date().isoformat()}, True)], ACTIVE, [], ACTIVE, ACTIVE, []]
    for _ in range(3):
        await auto.tick(DAY)
    auto.bot.send_message.assert_not_called()
    assert auto.sql.await_args.args[0] == CLAIM


@pytest.mark.asyncio
async def test_game_and_pause(auto, monkeypatch):
    await auto.tick(DAY.replace(hour=23))
    auto.sql.assert_not_called()
    auto.handler.director.allow.return_value = False
    auto.sql.side_effect = [[], ACTIVE, [], ACTIVE, [(1,)]]
    await auto.tick(DAY)
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    await auto.tick(DAY)
    auto.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_housekeeping_even_with_full_budget(auto):
    player = auto.handler.player = AsyncMock()
    player.profile.side_effect = [Profile(5, 1), Profile(5, 0, None, DAY.date())]
    auto.sql.return_value = [({}, False)]
    await auto.tick(DAY.replace(hour=20))
    player.care.assert_awaited_once_with(-11, DAY.date())
    auto.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_editions(auto):
    day = DAY.date()
    await auto.remember(-11, "dream", day)
    auto.sql.assert_awaited_once_with(SEEN, (-11, "dream", "2026-12-14"))
    assert edition("dream", day) == edition("dream", day + timedelta(days=1))
    assert edition("job", day) != edition("job", day + timedelta(days=7))
    assert edition("goal", day) == "2026-12-01"
    result = await auto.choose(DAY.replace(hour=20), {}, Profile(5, 0, None, day))
    assert result[0] == "pixel" and "Малыш" in result[1]


def test_profession_savings(monkeypatch):
    monkeypatch.setenv("JARVIS_AUTONOMY", "1")
    assert {reserve(date(2026, 12, 1) + timedelta(weeks=n)) for n in range(5)} == {0, 5, 10}


@pytest.mark.asyncio
async def test_failed_send_no_retry(auto):
    auto.bot.send_message.side_effect = TimeoutError()
    auto.sql.side_effect = [[], ACTIVE, ACTIVE, [(1,)], [({}, False)]]
    await auto.tick(DAY)
    await auto.tick(DAY + timedelta(minutes=10))
    auto.finish.assert_awaited_once_with(1, "unknown")
    auto.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_prophecy_and_flash_use_one_budget(auto, monkeypatch):
    from services import jarvis_autonomy
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return DAY
    monkeypatch.setattr(jarvis_autonomy, "datetime", Clock)
    auto.sql.side_effect = [[], ACTIVE, [(1,)], [({}, False)]]
    assert await auto.permit(-11, "prophecy")
    assert auto.sql.await_args.args[0] == CLAIM
    assert not await auto.permit(-11, "flash", cooldown=("cooldown", ()))
    assert auto.sql.await_count == 4


@pytest.mark.asyncio
async def test_no_post_while_busy_or_in_other_chat(auto):
    auto.busy = lambda chat: True
    assert await auto.ready(-11, DAY) is None
    auto.busy = lambda chat: False
    assert await auto.ready(-12, DAY) is None
    auto.sql.assert_not_called()


@pytest.mark.parametrize("line", [
    "я щас объясню", "короче там", "и тут...", "а потом", "без рофлов пожалуйста",
    "ХАХАХАХА", "КХАХАХАХАХА", ")))", "стоп", "давай без шуток",
])
def test_hold_optional_posts(line):
    assert not suitable([(1, line, 300)] + ACTIVE, immediate=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("line", ["стоп", "хахахаха", "новая тема"])
async def test_chat_moves_while_preparing(auto, line):
    auto.sql.side_effect = [[], ACTIVE, [(2, line, 300, 101, 51)] + ACTIVE]
    await auto.tick(DAY)
    auto.bot.send_message.assert_not_called()
    assert auto.sql.await_count == 3
    assert all(call.args[0] != CLAIM for call in auto.sql.await_args_list)


@pytest.mark.asyncio
async def test_flash_guard_before_cooldown(auto, monkeypatch):
    from services import jarvis_autonomy
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return DAY
    monkeypatch.setattr(jarvis_autonomy, "datetime", Clock)
    auto.sql.side_effect = [[], ACTIVE, [], ACTIVE, [(1,)], [(1,)]]
    assert not await auto.permit(-11, "flash", trigger=49, cooldown=("cooldown", ()))
    assert auto.sql.await_count == 2
    assert await auto.permit(-11, "flash", trigger=50, cooldown=("cooldown", ()))
    assert auto.sql.await_args.args[1][-3:] == (-11, 100, DAY.date())


@pytest.mark.asyncio
async def test_prophecy_does_not_spend_quota_on_changed_chat(auto, monkeypatch):
    from services import jarvis_autonomy
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return DAY
    monkeypatch.setattr(jarvis_autonomy, "datetime", Clock)
    auto.sql.side_effect = [[], ACTIVE, [], [(2, "а где чайник", 305, 101, 51)] + ACTIVE]
    initial = await auto.ready(-11, DAY)
    assert initial is not None
    assert not await auto.permit(-11, "prophecy", initial=initial)
    assert all(call.args[0] != CLAIM for call in auto.sql.await_args_list)


def test_report_midnight_and_unknown():
    t = DAY.replace(hour=21, minute=59)
    report = describe(t, t, None, "case", "reserved", "few", DAY)
    assert "19.12 09:00" in report and "зарезервирован" in report and "мало реплик" in report
    report = describe(t + timedelta(minutes=3), t, None, "case", "reserved", None, None)
    assert "исход неизвестен" in report
    report = describe(t, t, DAY, "flash", "sent", None, None)
    assert "19.12 14:00" in report and "2/2" in report and "подтвердил" in report
    assert "сейчас" in describe(DAY, None, None, None, None, None, None)


@pytest.mark.asyncio
async def test_delivery_matches_original_reservation(auto):
    service = Autonomy(auto.bot, auto.handler, -11, auto.busy)
    await service.skip("changed")
    service.sql.assert_awaited_with(SKIP, (-11, "changed"))
    await service.deliver(DAY, auto.bot.send_message(-11, "hello"))
    service.sql.assert_awaited_with(FINISH, ("sent", -11, DAY))
    auto.bot.send_message.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await service.deliver(DAY, auto.bot.send_message(-11, "hello"))
    service.sql.assert_awaited_with(FINISH, ("unknown", -11, DAY))
    assert auto.bot.send_message.await_count == 2


def test_skip_explains_block_and_rounding_respects_quiet_hours():
    now = DAY.replace(hour=20)
    last = DAY.replace(hour=17, minute=59, second=5)
    assert "19.12 09:00" in describe(now, last, None, "case", "unknown", None, None)
    result = describe(now, last, None, "flash", "cancelled", "changed", now)
    assert "отменено" in result and "новая реплика" in result
