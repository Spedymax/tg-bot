"""Jarvis answers with stickers and GIFs the chat has already posted."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from tests.test_media_history import _handler, _m, _msg  # puts src/ on the path
from services import media_library as ml

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)


def _rows(n, sent=None):
    sent = sent or {}
    return [(i, "gif" if i % 2 else "sticker", f"На гифке кот номер {i}", sent.get(i)) for i in range(1, n + 1)]


@pytest.mark.parametrize("reply, expected", [
    ("ну ты дал [гифка 7]", ("ну ты дал", 7)),
    ("[стикер 12]", ("", 12)),
    ("[Стикер №3: Леброн в шоке]\nбля", ("бля", 3)),
    ("[GIF: скелет читает книгу]", ("", None)),
    ("держи [гифка 1] и [стикер 2]", ("держи и", 1)),
    ("обычный ответ [1]", ("обычный ответ [1]", None)),
    ("[стикерпак] топ", ("[стикерпак] топ", None)),
    (None, ("", None)),
    ("«[гифка 7]».", ("", 7)),
    ("держи [гифку 7]", ("держи", 7)),
    ("[sticker 7] 😂", ("😂", 7)),
    ("if x:\n    y = 1", ("if x:\n    y = 1", None)),
])
def test_marker_is_cut_out(reply, expected):
    assert ml.split_marker(reply) == expected


@pytest.mark.parametrize("text, asked", [
    ("кеша скинь гифку", True), ("ответь стикером", True), ("скинь gif", True), ("гифку скинь", True),
    ("скинь мне какой-нибудь смешной стикер", True),
    ("не кидай стикеры", False), ("хватит слать гифки", False), ("что было на той гифке?", False),
    ("дай гифт карту", False), ("логистика", False),
])
def test_only_a_request_counts_as_a_request(text, asked):
    assert ml.asked_for_media(text) is asked


def test_history_label_can_always_be_cut_out_again():
    label = ml.label("sticker", 9, "кот [в шляпе]\nржёт")
    assert ml.split_marker(label) == ("", 9)


def test_menu_cooldown_yields_only_to_a_request():
    rows = _rows(40, {5: NOW - timedelta(minutes=3)})
    assert ml.build_menu(rows, "ахах", NOW) == ""
    menu = ml.build_menu(rows, "скинь гифку", NOW)
    assert menu.count("\n") == ml.MENU_SIZE and " 5: " not in menu
    assert ml.build_menu(rows, "ахах", NOW + ml.COOLDOWN)
    assert ml.build_menu([], "скинь гифку", NOW) == ""


def test_menu_still_works_when_everything_was_sent_recently():
    assert ml.build_menu(_rows(2, {1: NOW, 2: NOW}), "скинь гифку", NOW).count("\n") == 2


def test_long_descriptions_are_trimmed_and_brackets_cannot_break_the_marker():
    line = ml.build_menu([(1, "gif", "На гифке [кот] " + "очень " * 60, None)], "", NOW).split("\n")[1]
    assert line.startswith("гифка 1: (кот)") and len(line) < 130


def _reply_msg():
    return _msg(text="ну", reply_sticker=AsyncMock(return_value=NS(message_id=51)),
                reply_animation=AsyncMock(return_value=NS(message_id=52)),
                reply=AsyncMock(return_value=NS(message_id=50)))


def _sender(item, menu="(…\nстикер 9: кот\nгифка 9: кот)"):
    _m._MEDIA_MENU.set(menu)
    h = _handler(AsyncMock())
    h._library = NS(get=AsyncMock(return_value=item), mark_sent=AsyncMock())
    h._send_reaction_reply = AsyncMock()
    return h


def test_text_and_sticker_are_sent_and_stored():
    h, msg = _sender(("sticker", "FILE", "кот")), _reply_msg()
    sent = asyncio.run(h._send_persona_reply(msg, "на [стикер 9]"))
    msg.reply.assert_awaited_once_with("на", parse_mode=None)
    msg.reply_sticker.assert_awaited_once_with("FILE")
    h._library.get.assert_awaited_once_with(-100, 9)
    h._library.mark_sent.assert_awaited_once_with(9)
    stored = [v for c in h.db.execute_query.call_args_list for v in c.args[1]]
    assert sent.message_id == 50 and "на" in stored and "[стикер 9: кот]" in stored


def test_reply_with_angle_brackets_goes_out_as_plain_text():
    """The bot defaults to HTML, where Telegram refuses a stray "<"."""
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.methods import SendMessage
    h, msg = _sender(None), _reply_msg()
    asyncio.run(h._send_persona_reply(msg, "если ммр < 1000 <-- ты"))
    text, kw = msg.reply.call_args.args[0], msg.reply.call_args.kwargs
    assert text == "если ммр < 1000 <-- ты"
    bot = Bot("1:a", default=DefaultBotProperties(parse_mode="HTML"))
    prepare = lambda v: bot.session.prepare_value(v, bot=bot, files={})
    assert prepare(SendMessage(chat_id=1, text=text).parse_mode) == "HTML"
    assert prepare(SendMessage(chat_id=1, text=text, **kw).parse_mode) is None


def test_gif_alone_sends_no_text():
    h, msg = _sender(("gif", "FILE", "кот")), _reply_msg()
    assert asyncio.run(h._send_persona_reply(msg, "[гифка 9]")).message_id == 52
    msg.reply.assert_not_awaited()


@pytest.mark.parametrize("break_send", [False, True])
def test_unsendable_media_becomes_a_reaction_not_an_error(break_send):
    h, msg = _sender(("gif", "FILE", "кот") if break_send else None), _reply_msg()
    msg.reply_animation.side_effect = RuntimeError("wrong file_id")
    assert asyncio.run(h._send_persona_reply(msg, "[гифка 9]")) is None
    h._send_reaction_reply.assert_awaited_once()
    msg.reply.assert_not_awaited()
    h._library.mark_sent.assert_not_awaited()


def test_item_copied_from_history_is_not_sent_when_it_was_not_offered():
    h, msg = _sender(("sticker", "FILE", "кот"), menu=""), _reply_msg()
    assert asyncio.run(h._send_persona_reply(msg, "держись [стикер 9]")).message_id == 50
    msg.reply_sticker.assert_not_awaited()


@pytest.mark.parametrize("reply", ["[реакция: 🔥]\n[гифка 9]", "[молчу] [гифка 9]"])
def test_other_markers_next_to_media_do_not_leak(reply):
    h, msg = _sender(("gif", "FILE", "кот")), _reply_msg()
    asyncio.run(h._send_persona_reply(msg, reply))
    msg.reply.assert_not_awaited()
    msg.reply_animation.assert_awaited_once()


@pytest.mark.parametrize("fragment, saved", [
    ("[Стикер 🫥, набор «Legends1448»: Пират: в шляпе]", "Пират: в шляпе"),
    ("[Стикер 🫥, набор «Legends1448»]", None),
    ("[Стикер: не удалось разобрать, содержание неизвестно]", None),
])
def test_posted_sticker_joins_the_library(fragment, saved, monkeypatch):
    monkeypatch.setattr(_m.AIBudgetService, "allow_background", AsyncMock(return_value=True))
    h = _handler(AsyncMock(return_value=fragment))
    msg = _msg(sticker=NS(file_unique_id="u", file_id="f"))
    asyncio.run(h._store_media_message(msg))
    args = [c.args[1] for c in h.db.execute_query.call_args_list if c.args[0] == ml.REMEMBER_SQL]
    assert args == ([(-100, "u", "f", "sticker", saved)] if saved else [])


def test_menu_is_offered_for_banter_and_withheld_when_serious_or_off(monkeypatch):
    h = _handler(AsyncMock())
    h._library = NS(menu=AsyncMock(return_value="MENU"))
    assert asyncio.run(h._media_menu(-100, "ну ты и душнила", "")) == "MENU"
    assert asyncio.run(h._media_menu(-100, "если честно мне тяжело", "")) == ""
    assert asyncio.run(h._media_menu(None, "привет", "")) == ""
    monkeypatch.setenv("JARVIS_MEDIA_REPLIES", "0")
    assert asyncio.run(h._media_menu(-100, "ну ты и душнила", "")) == ""


@pytest.mark.asyncio
async def test_library_sql_on_postgres(local_db):
    db = NS(execute_query=local_db.execute_query_strict)
    lib = ml.MediaLibrary(db)
    await lib.ensure_table()
    msg = _msg(animation=NS(file_unique_id="u", file_id="old"))
    await lib.remember(msg, "кот")
    msg.animation.file_id = "new"
    await lib.remember(msg, "кот")
    assert await lib.get(-100, 1) == ("gif", "new", "кот")
    assert await lib.get(-200, 1) is None
    assert "гифка 1: кот" in await lib.menu(-100, "йо")
    await lib.mark_sent(1)
    assert await lib.menu(-100, "йо") == ""
    assert "гифка 1: кот" in await lib.menu(-100, "скинь гифку")
