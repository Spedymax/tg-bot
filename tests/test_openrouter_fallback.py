"""Persona model chain: OpenRouter fallback list in the payload, regeneration when Qwen slips into Chinese."""
import sys, os, importlib.util, types, asyncio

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


def _run(replies):
    with patch.object(_m.MoltbotHandlers, "__init__", lambda self, *a, **kw: None):
        h = _m.MoltbotHandlers.__new__(_m.MoltbotHandlers)
    h._history_reset_time = {}
    h._reasoning_effort = _m.REASONING_DEFAULT
    h._reasoning_last_activity = None
    h._build_persona_messages = AsyncMock(return_value=[{"role": "user", "content": "привет"}])
    h._complete_with_tools = AsyncMock(side_effect=replies)

    async def traced(provider, model, fn):
        return await fn()
    h._traced_attempt = traced
    with patch.object(_m.Settings, "OPENROUTER_API_KEY", "k"), \
         patch.object(_m.Settings, "OPENROUTER_MODEL", "qwen/qwen4-max"), \
         patch.object(_m.Settings, "OPENROUTER_FALLBACK_MODELS", ["deepseek/x"]), \
         patch.object(_m.Settings, "OPENROUTER_MODELS", ["qwen/qwen4-max", "deepseek/x"]):
        reply = asyncio.run(h._call_openrouter("Макс", "привет", "", [], None))
    return reply, [c.args[1] for c in h._complete_with_tools.call_args_list]


def test_payload_carries_fallback_chain():
    reply, payloads = _run(["Здарова"])
    assert reply == "Здарова"
    assert payloads[0]["model"] == "qwen/qwen4-max"
    assert payloads[0]["models"] == ["qwen/qwen4-max", "deepseek/x"]


def test_chinese_character_regenerates_on_fallback():
    reply, payloads = _run(["Ну это 当然 база", "Ну это база"])
    assert reply == "Ну это база"
    assert [p["model"] for p in payloads] == ["qwen/qwen4-max", "deepseek/x"]


def test_empty_reply_regenerates_on_fallback():
    reply, payloads = _run(["", "Здарова"])
    assert reply == "Здарова"
    assert [p["model"] for p in payloads] == ["qwen/qwen4-max", "deepseek/x"]


def test_proactive_reply_leaves_room_for_thinking():
    with patch.object(_m.MoltbotHandlers, "__init__", lambda self, *a, **kw: None):
        h = _m.MoltbotHandlers()
    h._reasoning_effort = _m.REASONING_DEFAULT
    h._reasoning_last_activity = None
    h._build_persona_messages = AsyncMock(return_value=[])
    h._complete_with_tools = AsyncMock(return_value="че")
    with patch.object(_m.Settings, "OPENROUTER_API_KEY", "k"):
        assert asyncio.run(h._call_openrouter_simple("x")) == "че"
    assert h._complete_with_tools.call_args.args[1]["max_tokens"] >= 8000


def test_stray_bold_marker_stripped():
    assert _m.MoltbotHandlers._clean_persona_reply("**\n\nВстречаются хохол и москаль") == "Встречаются хохол и москаль"


def test_only_claude_requests_get_cache_marks():
    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"choices": []}

    h = _m.MoltbotHandlers.__new__(_m.MoltbotHandlers)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for model, marked in (("anthropic/claude-opus-5.6", True), ("deepseek/x", False)):
        with patch.object(_m.key_guard, "post", AsyncMock(return_value=Response())) as post:
            asyncio.run(h._openrouter_post({"model": model, "messages": messages}, 5))
        assert isinstance(post.call_args.kwargs["json"]["messages"][0]["content"], list) is marked
    assert messages[0]["content"] == "s"
