"""Group media lands in chat history as «[Картинка: описание] подпись»."""
import sys, os, importlib.util, types, asyncio
from types import SimpleNamespace as NS

_src = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, _src)
for _mod in ("psycopg", "psycopg_pool", "google.generativeai"):
    sys.modules.setdefault(_mod, types.ModuleType(_mod))
_spec = importlib.util.spec_from_file_location(
    "handlers.moltbot_handlers", os.path.join(_src, "handlers", "moltbot_handlers.py"))
_m = importlib.util.module_from_spec(_spec)
sys.modules["handlers.moltbot_handlers"] = _m
_spec.loader.exec_module(_m)

from unittest.mock import AsyncMock, patch


def _handler(fragment):
    with patch.object(_m.MoltbotHandlers, "__init__", lambda self, *a, **kw: None):
        h = _m.MoltbotHandlers.__new__(_m.MoltbotHandlers)
    h._reasoning_effort = _m.REASONING_DEFAULT
    h._reasoning_last_activity = None
    h._history_reset_time = {}
    h._save_reasoning_state = lambda: None
    h.db = NS(execute_query=AsyncMock())
    h._get_media = lambda: NS(fragment=fragment)
    return h


def _msg(**kw):
    base = dict(text=None, caption=None, photo=None, animation=None, sticker=None, voice=None, audio=None,
                video_note=None, video=None, reply_to_message=None, message_id=7,
                chat=NS(id=-100), from_user=NS(id=1, is_bot=False, first_name="Юра", username=None))
    base.update(kw)
    return NS(**base)


def _stored(h, message):
    async def go():
        await h._store_user_message(message)
        await asyncio.sleep(0.05)  # media is stored by a background task
    asyncio.run(go())
    return [c.args[1][2] for c in h.db.execute_query.call_args_list]


def test_photo_with_caption_stored_with_description():
    h = _handler(AsyncMock(return_value="[Картинка: кот в коробке]"))
    assert _stored(h, _msg(photo=[object()], caption="зацени")) == ["[Картинка: кот в коробке] зацени"]


def test_text_message_unchanged():
    h = _handler(AsyncMock())
    assert _stored(h, _msg(text="привет")) == ["привет"]
    h._get_media().fragment.assert_not_called()


def test_description_timeout_still_stores_a_marker():
    async def slow(_):
        await asyncio.sleep(5)
    h = _handler(slow)
    with patch.object(_m, "MEDIA_DESCRIBE_TIMEOUT", 0.01):
        assert _stored(h, _msg(video=object())) == ["[Видео]"]
