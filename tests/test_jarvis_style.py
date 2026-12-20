from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.personality_handlers import PersonalityHandlers
from services import jarvis_style as style
from services.command_menu import menu

CHAT = Settings.CHAT_IDS["main"]
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
NEXT = NOW + timedelta(days=1)


@pytest.fixture
def shadow(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(CHAT))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")


def message(**fields):
    attrs = dict(chat=NS(id=CHAT, type="supergroup"), message_id=6, date=NOW,
                 from_user=NS(id=42, is_bot=False), text="низкий ключ", sender_chat=None,
                 via_bot=None, quote=None, entities=None, has_protected_content=False,
                 forward_origin=None, answer=AsyncMock())
    return NS(**(attrs | fields))


def test_shared_requires_two_people_and_days():
    a = (1, NOW, "низкий ключ")
    b = (2, NEXT, "Низкий ключ again")
    assert not style.analyze([a, (1, NEXT, a[2]), (0, NEXT, a[2])])[3]
    assert not style.analyze([a, (2, NOW, a[2])])[3]
    count, typical, mixed, shared = style.analyze([a, b, (3, NEXT, "/низкий ключ")])
    assert (count, typical, mixed) == (2, 2.5, 1)
    assert ("низкий ключ", 2, 2) in shared


@pytest.mark.asyncio
async def test_filters_and_menu(shadow, monkeypatch):
    sql = AsyncMock()
    for attrs in [dict(forward_origin=True), dict(sender_chat=True), dict(via_bot=True),
                  dict(quote=True), dict(has_protected_content=True), dict(entities=[1]),
                  dict(from_user=NS(id=1, is_bot=True)), dict(chat=NS(id=CHAT - 1)),
                  dict(text="/quote"), dict(text="https://example.com"), dict(text="не шути")]:
        await style.observe(sql, message(**attrs))
    sql.assert_not_awaited()
    await style.observe(sql, message())
    sql.assert_awaited_once_with(style.ADD, (6, NOW, CHAT, 42, NOW))
    assert "style" in next(c.description for c in menu(CHAT, CHAT) if c.command == "jarvis_me")
    assert "jarvis_me" not in {c.command for c in menu(CHAT, CHAT - 1)}
    monkeypatch.setenv("JARVIS_STYLE", "inject")
    await style.observe(sql, message())
    assert sql.await_count == 1
    assert "style" not in next(c.description for c in menu(CHAT, CHAT) if c.command == "jarvis_me")


@pytest.mark.asyncio
async def test_report_only_private_admin(shadow, monkeypatch):
    monkeypatch.setattr(Settings, "ADMIN_IDS", [42])
    sql = AsyncMock(return_value=[])
    service = PersonalityHandlers(NS(db=NS(execute_query_strict=sql)))
    await service.personal(message(text="/jarvis_me style"))
    sql.assert_awaited_once_with(style.MEMBER, (CHAT, 42))
    await service.personal(message(text="/jarvis_me style", chat=NS(type="private", id=42)))
    sql.assert_awaited_with(style.READ, (CHAT,))
    monkeypatch.delenv("JARVIS_STYLE")
    sql.return_value = [(1,)]
    await service.personal(message(text="/jarvis_me style off"))
    sql.assert_awaited_with(style.LEAVE, (CHAT, 42))


@pytest.mark.asyncio
async def test_consent_is_personal(shadow):
    sql = AsyncMock(return_value=[(1,)])
    service = PersonalityHandlers(NS(db=NS(execute_query_strict=sql)))
    await service.personal(message(text="/jarvis_me style on", forward_origin=True))
    sql.assert_not_awaited()
    await service.personal(message(text="/jarvis_me style on"))
    sql.assert_any_await(style.JOIN, (CHAT, 42, CHAT, 42))
    sql.assert_awaited_with(style.MEMBER, (CHAT, 42))


@pytest.mark.asyncio
async def test_private_callback_report_rebuilds_after_removal(shadow, monkeypatch):
    monkeypatch.setattr(Settings, "ADMIN_IDS", [42])
    samples = [(1, NOW, "ранний доступ открыли", 1, None),
               (2, NOW + timedelta(minutes=2), "ну ранний доступ", 2, 1),
               (3, NEXT, "снова ранний доступ", 3, 2)]

    async def sql(query, params):
        return samples if query == style.READ else []

    handlers = PersonalityHandlers(NS(db=NS(execute_query_strict=sql)))
    m = message(text="/jarvis_me style", chat=NS(type="private", id=42))
    await handlers.personal(m)
    text = m.answer.await_args.args[0]
    assert "«ранний доступ» · в разные дни" in text
    assert "открыли" not in text
    samples.pop()
    await handlers.personal(m)
    assert "«ранний доступ» · один разговор" in m.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_group_flag_and_private_ballot(shadow):
    sql = AsyncMock(return_value=[(True,)])
    service = PersonalityHandlers(NS(db=NS(execute_query_strict=sql)))
    private = NS(type="private", id=42)
    status = message(chat=private, text="/jarvis_me style")
    await service.personal(status)
    assert "включил администратор" in status.answer.await_args.args[0]
    sql.reset_mock()
    await service.personal(message(text="/jarvis_me style test"))
    sql.assert_not_called()
    ballot = message(chat=private, text="/jarvis_me@bot style test")
    sql.return_value = [("unique", "121212", "")]
    await service.personal(ballot)
    card = ballot.answer.await_args.kwargs
    assert card["protect_content"] and "1/6" in card["text"]
    data = card["reply_markup"].inline_keyboard[0][1].callback_data
    call = NS(message=NS(chat=private, edit_text=AsyncMock()), data=data, from_user=ballot.from_user,
              answer=AsyncMock())
    sql.return_value = [("unique", "121212", "2")]
    await service.vote_style(call)
    assert "2/6" in call.message.edit_text.await_args.kwargs["text"]
    call.message.chat = NS(type="private", id=41)
    await service.vote_style(call)
    call.message.edit_text.assert_awaited_once()
