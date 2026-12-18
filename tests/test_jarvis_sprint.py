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
    monkeypatch.setattr(molt.jarvis_timing, "sleep", AsyncMock())
    h.db.execute_query_strict.side_effect = [
        [(50, 'ну погнали')], [(51, 'без рофлов'), (50, 'ну погнали')]]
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
    assert h.db.execute_query_strict.await_count == 2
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


def test_onthisday_calendar():
    from services.quote_games import anniversary, anniversary_params
    # In Kyiv the next day has already begun, and the previous year was a leap year.
    day = anniversary(datetime(2025, 2, 28, 22, tzinfo=timezone.utc))
    assert day.isoformat() == "2024-03-01"
    assert anniversary(datetime(2024, 2, 29, 10, tzinfo=timezone.utc)) is None
    day = anniversary(datetime(2025, 3, 31, 10, tzinfo=timezone.utc))
    _, start, end, _ = anniversary_params(-1, day)
    assert (start, end) == (datetime(2024, 3, 30, 22), datetime(2024, 3, 31, 21))


@pytest.mark.asyncio
async def test_onthisday_fences(monkeypatch):
    from services.command_menu import menu
    chat = Settings.CHAT_IDS["main"]
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", str(chat))
    m = message("/onthisday")
    h = JarvisSprint(AsyncMock())
    await h.onthisday(m)
    assert "onthisday" not in {i.command for i in menu(chat, chat)}
    monkeypatch.setenv("JARVIS_FLASHBACKS", "1")
    assert "onthisday" in {i.command for i in menu(chat, chat)}
    assert "onthisday" not in {i.command for i in menu(chat, private=True)}
    assert "onthisday" not in {i.command for i in menu(chat, chat-1)}
    original = m.chat
    for m.chat in (SimpleNamespace(id=chat-1, type="group"), SimpleNamespace(id=chat, type="private"),
                   SimpleNamespace(id=chat, type="supergroup", is_forum=True)):
        await h.onthisday(m)
    m.chat = original
    m.answer.assert_not_awaited()
    monkeypatch.setattr(jarvis_sprint, "emoji_only", lambda _: True)
    await h.onthisday(m)
    h.sql.assert_not_called()
    m.answer.assert_awaited_once_with("🤐⏳")


@pytest.mark.asyncio
async def test_onthisday_pause_revocation_and_deleted_original(monkeypatch):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage
    monkeypatch.setenv("JARVIS_FLASHBACKS", "1")
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    chat = Settings.CHAT_IDS["main"]
    for key in ("JARVIS_QUOTE_CHAT_ID", "JARVIS_PERSONALITY_CHAT_ID"):
        monkeypatch.setenv(key, str(chat))
    h = JarvisSprint(AsyncMock())
    h.autonomy = AsyncMock()
    m = message("/onthisday")
    rows = [(10, 1, "abc")]
    h.sql.side_effect = [rows, [(1,)], rows, [], [], rows, [], rows]
    await h.onthisday(m)
    await h.onthisday(m)
    assert all("reply_parameters" not in call.kwargs for call in m.answer.await_args_list)
    m.answer.side_effect = [TelegramBadRequest(method=SendMessage(chat_id=chat, text="x"),
                                               message="message to be replied not found"), None]
    await h.onthisday(m)
    params = m.answer.await_args_list[-2].kwargs["reply_parameters"]
    assert params.message_id == 10 and params.allow_sending_without_reply is False
    assert "недоступны" in m.answer.await_args.args[0]
    h.autonomy.permit.assert_not_called()


@pytest.mark.asyncio
async def test_onthisday_postgres(local_db, monkeypatch):
    from services import quote_games
    monkeypatch.setenv("JARVIS_FLASHBACKS", "1")
    monkeypatch.setenv("JARVIS_PERSONALITY", "off")
    chat = Settings.CHAT_IDS["main"]
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", str(chat))
    sql = local_db.execute_query_strict
    await sql("""CREATE TABLE messages(chat_id bigint,message_id bigint,user_id bigint,
               message_text text,timestamp timestamp,name text,PRIMARY KEY(chat_id,message_id))""")
    h = JarvisSprint(local_db)
    await h.setup()
    await h.setup()
    m = message("/onthisday")
    m.date = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    src = message(ROWS[0][3])
    src.date = datetime(2025, 12, 17, 22, tzinfo=timezone.utc)
    q = message("/quote", reply_to_message=None)
    q.date, q.reply_to_message = m.date, src
    for cid, mid, stamp in [(chat-1, 40, "2025-12-17 22:00"), (chat, 41, "2025-12-18 22:00"),
                            (chat, 42, "2025-12-17 21:59"), (chat, 43, "2025-12-17 22:00")]:
        await sql("INSERT INTO messages VALUES (%s,%s,1,%s,%s)", (cid, mid, src.text, stamp))
        if mid != 43:
            await sql(jarvis_sprint.ADD, (cid, mid, 1, src.text))
    await h.onthisday(m)
    assert "/quote" in m.answer.await_args.args[0]
    src.message_id = 43
    await h.quote(q)
    await h.onthisday(m)
    assert m.answer.await_args.kwargs["reply_parameters"].message_id == 43
    assert src.text not in m.answer.await_args.args[0]
    await sql("UPDATE messages SET message_text='changed' WHERE message_id=43")
    await h.quote(q)
    assert "Не нашёл" in q.answer.await_args.args[0]
    await h.onthisday(m)
    assert "reply_parameters" not in m.answer.await_args.kwargs
    src.message_id = 44
    await h.quote(q)
    assert "/onthisday" in q.answer.await_args.args[0]
    assert not await sql("SELECT * FROM messages WHERE message_id=44")
    assert all(r[0] != 44 for r in await sql(jarvis_sprint.POOL, (chat, 0, 0)))
    await h.onthisday(m)
    assert m.answer.await_args.kwargs["reply_parameters"].message_id == 44
    await h.revoke_edit(src)
    params = quote_games.anniversary_params(chat, quote_games.anniversary(m.date))
    assert not await sql(quote_games.ON_THIS_DAY, params)
    await h.quote(q)
    q.text = "/unquote"
    await h.quote(q)
    assert not await sql(quote_games.ON_THIS_DAY, params)


@pytest.mark.asyncio
async def test_origin_recognises_missing_reply_but_not_unrelated_error(monkeypatch):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage
    monkeypatch.setenv("JARVIS_LORE", "1")
    monkeypatch.setenv("JARVIS_QUOTE_CHAT_ID", str(Settings.CHAT_IDS["main"]))
    h = JarvisSprint(AsyncMock())
    h.sql.return_value = [(11, "Название")]
    m = message("/origin 11")
    method = SendMessage(chat_id=m.chat.id, text="x")
    m.answer.side_effect = [TelegramBadRequest(method=method, message="message to be replied not found"),
                            None, TelegramBadRequest(method=method, message="chat not found")]
    await h.archive(m)
    assert m.answer.await_args.args[0] == "Оригинал недоступен."
    with pytest.raises(TelegramBadRequest):
        await h.archive(m)


@pytest.mark.asyncio
async def test_short_burst_skips_model_and_serious_context(monkeypatch):
    from services import jarvis_timing as timing
    h = object.__new__(MoltbotHandlers)
    h.db = AsyncMock()
    h.sprint = JarvisSprint(h.db)
    h._reaction_gate = lambda *_: None
    h._traced_attempt = AsyncMock()
    h._get_recent_group_messages = AsyncMock()
    monkeypatch.setattr(Settings, "OPENROUTER_API_KEY", "test")
    monkeypatch.setenv("JARVIS_SOCIAL_GATE", "1")
    m = message("давай так")
    chat = m.chat.id
    turns = h.sprint.turns
    turns.latest[chat] = m.message_id

    async def continued(seconds):
        assert seconds == 3
        turns.latest[chat] = 51

    monkeypatch.setattr(timing, "sleep", continued)
    await h._maybe_react(m)
    h.db.execute_query_strict.assert_not_called()
    monkeypatch.setattr(timing, "sleep", AsyncMock())
    m.message_id = 51
    h.db.execute_query_strict.return_value = [(51, m.text), (50, "без рофлов, нужна помощь")]
    await h._maybe_react(m)
    h.db.execute_query_strict.assert_awaited_once()
    h._get_recent_group_messages.assert_not_called()
    h._traced_attempt.assert_not_called()
    assert not h._react_option_allowed(message("без шуток, нужна помощь"))
    assert timing.hold_reason(["ща поясню"]) == "unfinished"


@pytest.mark.asyncio
async def test_current_reaction_after_pause(monkeypatch):
    from handlers import moltbot_handlers as molt
    h = object.__new__(MoltbotHandlers)
    h.db, h.bot = AsyncMock(), AsyncMock()
    h.sprint = JarvisSprint(h.db)
    h._last_reaction_time = {}
    h._get_recent_group_messages = AsyncMock(return_value=[])
    h._traced_attempt = AsyncMock(return_value={"choices": [{"message": {
        "content": '{"action": "react", "emoji": "🏆"}'}}]})
    monkeypatch.setenv("JARVIS_SOCIAL_GATE", "1")
    monkeypatch.setenv("JARVIS_REACTIONS", "1")
    monkeypatch.setattr(Settings, "OPENROUTER_API_KEY", "test")
    monkeypatch.setattr(molt.jarvis_timing, "sleep", AsyncMock())
    monkeypatch.setattr(molt.llm_trace, "persist_in_background", lambda *_: None)
    m = message("Я выиграл турнир по выносу мусора")
    h.db.execute_query_strict.return_value = [(m.message_id, m.text)]
    await h._maybe_react(m)
    molt.jarvis_timing.sleep.assert_awaited_once_with(3)
    h._traced_attempt.assert_awaited_once()
    h.bot.set_message_reaction.assert_awaited_once()
    assert h.bot.set_message_reaction.await_args.kwargs["message_id"] == m.message_id


@pytest.mark.asyncio
async def test_caption_with_astral_emoji_and_two_mentions():
    from aiogram.types import MessageEntity
    h = object.__new__(MoltbotHandlers)
    h._bot_username = "jarvis_bot"
    m = message("")
    m.caption = "😈 @friend 📸 @Jarvis_bot глянь"
    m.caption_entities = [MessageEntity(type="mention", offset=3, length=7),
                          MessageEntity(type="mention", offset=14, length=11)]
    assert await h._is_bot_mentioned_in_caption(m)
    assert await h._extract_caption_text(m) == "😈 @friend 📸  глянь"
