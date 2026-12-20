from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.life_handlers import LifeHandlers
from services.jarvis_life import KYIV
from services.jarvis_case import case_for
from services.jarvis_player import Profile, CARE, EARN
from services.command_menu import menu


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", "-11")
    monkeypatch.setenv("JARVIS_LIFE", "1")
    monkeypatch.setenv("JARVIS_PLAYER", "1")
    h = LifeHandlers(AsyncMock())
    m = SimpleNamespace(text="/jarvis_player", chat=SimpleNamespace(type="supergroup", id=-11, is_forum=False),
                        from_user=SimpleNamespace(is_bot=False), sender_chat=None, answer=AsyncMock())
    return h, m, datetime.now(KYIV).date()


def test_growth():
    assert "Яйцо" in Profile(5, 1).pet()
    assert "Малыш" in Profile(5, 0).pet()
    assert "Взрослый" in Profile(15, 0).pet()
    assert "Легендарный" in Profile(35, 0).pet()
    assert Profile(70, 0).xp == 700


@pytest.mark.asyncio
async def test_profile_menu(player, monkeypatch):
    h, m, today = player
    cmds = {"jarvis_player", "jarvis_pet", "jarvis_wallet"}
    for admin in (True, False):
        group = menu(-11, -11, admin=admin)
        assert len(group) <= 100 and cmds <= {c.command for c in group}
        assert not cmds & {c.command for c in menu(-11, private=True, admin=admin)}
    await h.setup()
    from services.jarvis_journal import SCHEMA, SAVE
    assert h.sql.await_args_list[0].args[0] == SCHEMA
    assert len([c for c in h.sql.await_args_list if c.args[0] not in (SCHEMA, SAVE)]) == 2
    h.sql.return_value = []
    await h.show(m)
    assert "Пиксель" in m.answer.await_args.args[0]
    m.text = "/jarvis_wallet"
    await h.show(m)
    assert "Пока пусто" in m.answer.await_args.args[0]
    monkeypatch.setenv("JARVIS_PLAYER", "0")
    assert not cmds & {c.command for c in menu(-11, -11)}
    off = LifeHandlers(AsyncMock())
    await off.setup()
    assert all(c.args[0] in (SCHEMA, SAVE) for c in off.sql.await_args_list)


@pytest.mark.asyncio
async def test_earn(player):
    h, m, day = player
    case = case_for(day)
    c = SimpleNamespace(message=m, from_user=m.from_user, answer=AsyncMock(),
                        data=f"jcase:{day}:{(case.answer + 1) % 3}")
    await h.guess(c)
    h.sql.assert_not_called()
    c.data = f"jcase:{day}:{case.answer}"
    h.sql.side_effect = [[(1,)], []]
    await h.guess(c)
    h.sql.assert_awaited_once_with(EARN, (-11, day, day))
    assert "+1" in c.answer.await_args.args[0]
    await h.guess(c)
    assert "уже получен" in c.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_care(player):
    h, m, day = player
    m.text = "/jarvis_pet"
    h.sql.side_effect = [[(5, 1, day, None)], [(5,)], [], [(5, 0, day, day)]]
    await h.show(m)
    button = m.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    c = SimpleNamespace(message=m, from_user=m.from_user, answer=AsyncMock(), data=button.callback_data)
    await h.care(c)
    assert h.sql.await_args.args[0] == CARE
    assert "эволюционировал" in c.answer.await_args.args[0]
    await h.care(c)
    assert "не списан" in c.answer.await_args.args[0]
    await h.show(m)
    assert m.answer.await_args.kwargs["reply_markup"] is None
    c.data = "jcare:2020-01-01"
    await h.care(c)
    c.data = button.callback_data
    m.chat.id = -99
    await h.care(c)
    assert h.sql.await_count == 4


@pytest.mark.asyncio
async def test_profile_context_only_on_request(player, monkeypatch):
    from services import jarvis_personality as social
    h, _, today = player
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    state = social.derive([], 1, datetime.now(KYIV))
    h.sql.return_value = [(7, 2, today, None)]
    question = "Как там Пиксель?"
    for text in ("привет", "стоп", "мне плохо, как Пиксель?"):
        assert await social.with_player(state, text, -11, h.sql) is state
    assert await social.with_player(None, question, -11, h.sql) is None
    h.sql.assert_not_called()
    bound = await social.with_player(state, question, -11, h.sql)
    assert "50 XP" in bound.hint(question) and "Малыш" in bound.hint(question)
    assert "Пиксель" not in bound.hint("привет")
    monkeypatch.setenv("JARVIS_PERSONALITY", "shadow")
    assert await social.with_player(state, question, -11, h.sql) is state
    h.sql.assert_awaited_once()
