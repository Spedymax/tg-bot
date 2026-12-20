from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from handlers.jarvis_sprint import JarvisSprint
from services import jarvis_growth as growth, jarvis_voice as voice

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def samples():
    rows = []
    for i in range(6):
        t = NOW + timedelta(hours=i*6)
        mid = 10*i + 1
        rows.extend([(1+i%2, t, mid, None, "катка на чайнике 😈"),
                     (0, t+timedelta(seconds=5), mid+1, mid, "длинный ответ с восемью словами про очень старый чайник")])
    return rows[::-1]


def test_proposal_needs_evidence(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_VARIANT", raising=False)
    rows = samples()
    review = growth.replay(rows, {"tech"})
    assert review.enough and review.long == review.changed == 6
    assert "Предлагаю" in review.report() and "чайник" not in review.report()
    assert not growth.replay([r for r in rows if r[0] != 2], {"tech"}).enough
    assert not growth.replay(rows, set()).changed
    assert "Мало данных" in growth.replay([], {"tech"}).report()
    assert not voice.compact_enabled()


def test_no_echoes_stale_replies_or_stopped_scenes():
    rows = [(0, NOW+timedelta(minutes=11), 9, 8, "слишком поздно"),
            (1, NOW, 8, None, "катка 😈"),
            (0, NOW, 7, 5, "дубль"), (0, NOW, 6, 5, "ответ"),
            (1, NOW, 5, None, "катка 😈"),
            (0, NOW, 4, 3, "ответ"), (2, NOW, 3, None, "катка 😈"),
            (1, NOW, 2, None, "стоп")]
    assert growth.replay(rows, {"tech"}).changed == 1


@pytest.mark.asyncio
async def test_growth_private_admin(monkeypatch):
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    monkeypatch.setenv("JARVIS_HUMOR", "1")
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(Settings.CHAT_IDS["main"]))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")
    monkeypatch.setenv("JARVIS_VOICE", "shadow")
    handler = JarvisSprint(AsyncMock())
    handler.sql.return_value = []
    msg = NS(chat=NS(type="group"), from_user=NS(id=1), text="/humor growth", answer=AsyncMock())
    await handler.admin(msg)
    msg.chat.type = "private"
    msg.from_user.id = 2
    await handler.admin(msg)
    handler.sql.assert_not_called()
    msg.from_user.id = 1
    await handler.admin(msg)
    assert "Мало данных" in msg.answer.await_args.args[0]
    assert msg.answer.await_args.kwargs["protect_content"]
