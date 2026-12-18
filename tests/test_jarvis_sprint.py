"""Offline replay of synthetic chat scenes. No Telegram, keys or provider calls."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Message

from config.settings import Settings
from handlers.moltbot_handlers import MoltbotHandlers
from handlers import jarvis_sprint
from handlers.jarvis_sprint import JarvisSprint, FLAGS, quiz, CLAIM
from services.ai_budget import AIBudgetService, Report
from services.social_decision import SocialDecisionService as Social

ROWS = [(40, 1, 'Лена', 'Завтра открываем клуб любителей картошки'),
        (41, 2, 'Петя', 'Обещаю починить чайник в воскресенье')]


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    for name in FLAGS:
        monkeypatch.delenv('JARVIS_' + name, raising=False)
    monkeypatch.setenv('JARVIS_MONTHLY_USD', '14')


def message(text, uid=1, **extra):
    m = Message.model_validate(dict(message_id=50, date=1700000000, text=text,
                                   chat=dict(id=Settings.CHAT_IDS["main"], type="supergroup"),
                                   **{"from": dict(id=uid, first_name="Тест", is_bot=False)}, **extra))
    proxy = SimpleNamespace(**dict(m))
    proxy.answer = AsyncMock()
    proxy.answer_poll = AsyncMock()
    return proxy


@pytest.mark.asyncio
async def test_defaults_are_quiet():
    db = AsyncMock()
    h = JarvisSprint(db)
    await h.setup()
    await h.who(message('/who'))
    assert not await h.flashback(message(ROWS[0][3]))
    assert await h.budget.allow_background()
    db.execute_query_strict.assert_not_called()


@pytest.mark.parametrize('cost,forecast,pause', [
    (10, 25, False), (11.9, 15, True), (12, 13, False), (13.3, 13.5, True), (14, 14, True)])
def test_budget_thresholds(cost, forecast, pause):
    assert Report(cost, 14, forecast, 0, 0).pause_background is pause


@pytest.mark.asyncio
async def test_month_rollover_and_missing_price(monkeypatch):
    db = AsyncMock()
    db.execute_query_strict.return_value = [(2, 4, 1)]
    budget = AIBudgetService(db)
    report = await budget.report(datetime(2028, 2, 3, tzinfo=timezone.utc))
    assert report.forecast == 29 and report.unpriced == 1
    assert db.execute_query_strict.call_args.args[1][0].day == 1
    monkeypatch.setenv('JARVIS_BUDGET_GUARD', '1')
    db.execute_query_strict.side_effect = RuntimeError('offline')
    assert not await budget.allow_background()


@pytest.mark.asyncio
async def test_admin_private_only():
    h = JarvisSprint(AsyncMock())
    m = message('/budget', Settings.ADMIN_IDS[0])
    await h.admin(m)
    m.answer.assert_not_called()
    m.chat = SimpleNamespace(type="private")
    h.sql.return_value = [(3, 6, 0)]
    await h.admin(m)
    assert '$3.00' in m.answer.call_args.args[0]
    m.from_user = SimpleNamespace(id=-1)
    await h.admin(m)
    m.answer.assert_awaited_once()


@pytest.mark.parametrize('text', [
    'Срочно, открываем клуб любителей картошки',
    'Мне плохо, открываем клуб любителей картошки',
    'Не шути про клуб любителей картошки',
    '/who', 'любителей', 'Сегодня опять завтра точно',
    'https://example.org открываем клуб любителей картошки'])
def test_silence(text):
    assert Social.match(text, ROWS) is None


@pytest.mark.asyncio
async def test_recall_original_and_cooldown(monkeypatch):
    monkeypatch.setenv('JARVIS_FLASHBACKS', 'true')
    h = JarvisSprint(AsyncMock())
    m = message('Ну что, открываем клуб любителей картошки?')
    monkeypatch.setattr(jarvis_sprint, 'sleep', AsyncMock())
    latest = [(m.message_id, m.text)]
    h.sql.side_effect = [[(m.text,)], ROWS, latest, [(1,)], [(40,)], [], ROWS, latest, []]
    assert await h.flashback(m)
    assert h.sql.await_args_list[3].args == (CLAIM, (m.chat.id, 'flash', 86400))
    reply = m.answer.call_args.kwargs['reply_parameters']
    assert reply.message_id == 40 and not reply.allow_sending_without_reply
    assert not await h.flashback(m)
    m.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_serious_context_or_wrong_chat(monkeypatch):
    monkeypatch.setenv('JARVIS_FLASHBACKS', '1')
    h = JarvisSprint(AsyncMock())
    h.sql.return_value = [('Срочно нужна помощь',)]
    m = message(ROWS[0][3])
    assert not await h.flashback(m)
    m.chat = SimpleNamespace(id=999, type='supergroup')
    assert not await h.flashback(m)
    h.sql.assert_awaited_once()


@pytest.mark.asyncio
async def test_quote_requires_author_and_revocation_works_when_off(monkeypatch):
    h = JarvisSprint(AsyncMock())
    monkeypatch.setenv('JARVIS_WHO', '1')
    m = message('/quote')
    m.reply_to_message = message(ROWS[1][3], 2)
    await h.quote(m)
    h.sql.assert_not_called()
    m.reply_to_message = message(ROWS[0][3])
    h.sql.return_value = [(1,)]
    await h.quote(m)
    assert h.sql.call_args.args[1][-1] == ROWS[0][3]
    monkeypatch.setenv('JARVIS_WHO', '0')
    m.text = '/unquote'
    await h.quote(m)
    assert 'DELETE FROM jarvis_quotes' in h.sql.call_args.args[0]


@pytest.mark.asyncio
async def test_quiz_and_author(monkeypatch):
    assert quiz(ROWS[:1]) is None
    assert quiz([*ROWS[:1], (3, 2, 'лена', 'другая фраза')]) is None
    monkeypatch.setenv('JARVIS_WHO', '1')
    h = JarvisSprint(AsyncMock())
    h.sql.side_effect = [ROWS, [(1,)], [(40,)]]
    m = message('/who')
    await h.who(m)
    args = m.answer_poll.call_args.kwargs
    i = args.get('correct_option_ids', [args.get('correct_option_id')])[0]
    author = next(r[2] for r in ROWS if r[3] in args['question'])
    assert args['options'][i] == author
    assert args['type'] == 'quiz' and args['is_anonymous']


def test_ambiguous_quote_is_never_played():
    assert quiz([ROWS[0], (42, 2, 'Петя', ROWS[0][3].upper())]) is None


@pytest.mark.asyncio
async def test_proactive_budget_and_context_gate(monkeypatch):
    h = object.__new__(MoltbotHandlers)
    h.db = AsyncMock()
    h.db.execute_query_strict.return_value = [(14, 50, 0)]
    h._get_recent_group_messages = AsyncMock(return_value=['Петя: мне плохо'])
    h._call_persona_simple = AsyncMock()
    monkeypatch.setenv('JARVIS_BUDGET_GUARD', '1')
    await h._send_proactive_message(123)
    h._get_recent_group_messages.assert_not_awaited()
    monkeypatch.setenv('JARVIS_BUDGET_GUARD', '0')
    monkeypatch.setenv('JARVIS_SOCIAL_GATE', '1')
    await h._send_proactive_message(123)
    h._get_recent_group_messages.assert_awaited_once()
    h._call_persona_simple.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaction_guard_skips_model(monkeypatch):
    h = object.__new__(MoltbotHandlers)
    h.db = AsyncMock()
    h._reaction_gate = lambda *_: None
    h._get_recent_group_messages = AsyncMock(return_value=['ахаха'])
    h._openrouter_post = AsyncMock()
    monkeypatch.setattr(Settings, 'OPENROUTER_API_KEY', 'test')
    monkeypatch.setenv('JARVIS_SOCIAL_GATE', '1')
    await h._maybe_react(message('Срочно, мне плохо'))
    h._get_recent_group_messages.assert_not_awaited()
    h._openrouter_post.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_quote_leak_during_vow(monkeypatch):
    monkeypatch.setenv('JARVIS_WHO', '1')
    monkeypatch.setenv('JARVIS_FLASHBACKS', '1')
    monkeypatch.setattr(jarvis_sprint, "emoji_only", lambda _: True)
    h = JarvisSprint(AsyncMock())
    m = message('/who')
    await h.who(m)
    m.answer_poll.assert_not_awaited()
    assert not await h.flashback(message(ROWS[0][3]))
    h.sql.assert_not_called()


@pytest.mark.asyncio
async def test_debug_is_private_and_escapes_model_name():
    h = JarvisSprint(AsyncMock())
    h.sql.return_value = [("a/b<c>", 3, 0.02)]
    m = message('/jarvis_debug', Settings.ADMIN_IDS[0])
    await h.admin(m)
    h.sql.assert_not_called()
    m.chat = SimpleNamespace(type="private")
    await h.admin(m)
    assert 'a/b&lt;c&gt;' in m.answer.call_args.args[0]


def test_quiz_prioritises_unused_then_oldest():
    assert quiz([(*ROWS[0], 10), (*ROWS[1], None)])[0][0] == 41
    assert quiz([(*ROWS[0], 10), (*ROWS[1], 20)])[0][0] == 40


@pytest.mark.asyncio
async def test_withdrawal_while_selecting_skips_poll(monkeypatch):
    monkeypatch.setenv('JARVIS_WHO', '1')
    h = JarvisSprint(AsyncMock())
    h.sql.side_effect = [ROWS, [(1,)], []]
    m = message('/who')
    await h.who(m)
    m.answer_poll.assert_not_called()


@pytest.mark.asyncio
async def test_flashback_waits_and_skips_stale_trigger(monkeypatch):
    monkeypatch.setenv('JARVIS_FLASHBACKS', '1')
    wait = AsyncMock()
    monkeypatch.setattr(jarvis_sprint, 'sleep', wait)
    h = JarvisSprint(AsyncMock())
    m = message(ROWS[0][3])
    h.sql.side_effect = [[(m.text,)], ROWS, [(51, 'дописываю'), (50, m.text)]]
    assert not await h.flashback(m)
    wait.assert_awaited_once_with(8)
    m.answer.assert_not_awaited()
    assert h.sql.await_count == 3


@pytest.mark.asyncio
async def test_reaction_drops_when_chat_moves_during_generation(monkeypatch):
    from handlers import moltbot_handlers as molt
    h = object.__new__(MoltbotHandlers)
    h.db = AsyncMock()
    h.bot = AsyncMock()
    h.db.execute_query_strict.return_value = [(51, 'без рофлов'), (50, 'ну погнали')]
    h._reaction_gate = lambda *_: None
    h._get_recent_group_messages = AsyncMock(return_value=['ну давай'])
    h._traced_attempt = AsyncMock(return_value={'choices': [{'message': {'content': '😂'}}]})
    h._parse_reaction_decision = lambda *_: '😂'
    monkeypatch.setattr(Settings, 'OPENROUTER_API_KEY', 'test')
    monkeypatch.setenv('JARVIS_SOCIAL_GATE', '1')
    monkeypatch.setattr(molt.llm_trace, 'persist_in_background', lambda *_: None)
    monkeypatch.setattr(AIBudgetService, 'allow_background', AsyncMock(return_value=True))
    await h._maybe_react(message('ну погнали'))
    h._traced_attempt.assert_awaited_once()
    h.db.execute_query_strict.assert_awaited_once()
    h.bot.set_message_reaction.assert_not_awaited()


@pytest.mark.asyncio
async def test_withdraw_buttons_scope_cancel_confirm_and_expire(monkeypatch):
    monkeypatch.setenv('JARVIS_WHO', '1')
    clock = [50]
    monkeypatch.setattr(jarvis_sprint, 'monotonic', lambda: clock[0])
    h = JarvisSprint(AsyncMock())
    h.sql.return_value = [(2, "snapshot")]
    m = message("/unquote")
    m.edit_text = AsyncMock()

    async def request():
        await h.quote(m)
        buttons = m.answer.await_args.kwargs["reply_markup"].inline_keyboard[0]
        return [SimpleNamespace(message=m, from_user=m.from_user, data=b.callback_data,
                                answer=AsyncMock()) for b in buttons]

    yes, no = await request()
    yes.from_user = SimpleNamespace(id=2)
    await h.withdraw(yes)
    await h.withdraw(no)
    assert "Отменено" in m.edit_text.await_args.args[0]
    yes.from_user = m.from_user
    await h.withdraw(yes)
    expired, _ = await request()
    clock[0] += 301
    await h.withdraw(expired)
    old, _ = await request()
    current, _ = await request()
    await h.withdraw(old)
    assert all(c.args[0] == jarvis_sprint.QUOTE_SET for c in h.sql.await_args_list)
    h.sql.return_value = [(1,), (2,)]
    await h.withdraw(current)
    await h.withdraw(current)
    assert h.sql.await_count == 5
    key = (m.chat.id, m.from_user.id)
    assert h.sql.await_args.args == (jarvis_sprint.REMOVE_SET, key + key + ("snapshot",))


@pytest.mark.asyncio
async def test_flashback_respects_quote_author_pause(monkeypatch):
    monkeypatch.setenv('JARVIS_FLASHBACKS', '1')
    monkeypatch.setenv('JARVIS_PERSONALITY', 'inject')
    monkeypatch.setattr(jarvis_sprint, 'sleep', AsyncMock())
    h = JarvisSprint(AsyncMock())
    m = message(ROWS[0][3], uid=2)
    monkeypatch.setenv('JARVIS_PERSONALITY_CHAT_ID', str(m.chat.id))
    h.sql.side_effect = [[(m.text,)], ROWS, [(1,)]]
    assert not await h.flashback(m)
    assert h.sql.await_args.args[1] == (m.chat.id, ROWS[0][1])
    m.answer.assert_not_awaited()
