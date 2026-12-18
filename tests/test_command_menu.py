import ast
import re
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from config.settings import Settings
from services.command_menu import menu, menus, register_commands


@pytest.fixture
def configured(monkeypatch):
    chat = Settings.CHAT_IDS["main"]
    monkeypatch.setenv("JARVIS_PERSONALITY_CHAT_ID", str(chat))
    monkeypatch.setenv("JARVIS_PERSONALITY", "inject")
    monkeypatch.setenv("JARVIS_STYLE", "shadow")
    monkeypatch.setenv("JARVIS_MEMORY_V2", "inject")
    for key in ("WHO", "FLASHBACKS", "LORE", "LIFE", "HUMOR", "PLAYER"):
        monkeypatch.setenv("JARVIS_" + key, "1")
    return chat


def names(items):
    return {item.command for item in items}


def test_scopes(configured, monkeypatch):
    chat = configured
    group = names(menu(chat, chat))
    assert {"finish", "quote", "who", "dict", "legend", "iceberg", "jarvis_me"} <= group
    assert not group.intersection({"jarvis_debug", "budget", "vow", "admin"})
    assert not {"lore", "quote", "who"} & names(menu(chat, chat-1))
    assert {"features", "jarvis_state", "budget", "humor", "jarvis_debug"} <= names(menu(chat, private=True, admin=True))
    assert "humor" not in names(menu(chat, chat, admin=True))
    assert group <= names(menu(chat, chat, admin=True))
    for k in ("WHO", "FLASHBACKS", "LORE", "LIFE", "HUMOR", "PLAYER"):
        monkeypatch.setenv("JARVIS_" + k, "0")
    assert not {"who", "finish", "legend", "job", "quote"} & names(menu(chat, chat))
    assert "humor" not in names(menu(chat, private=True, admin=True))
    assert "unquote" in names(menu(chat, chat-1))
    assert "unquote" not in names(menu(chat, private=True))


def test_menu_coverage(configured):
    listed = set()
    for scope, items in menus(configured, Settings.ADMIN_IDS):
        assert len(names(items)) == len(items) <= 100
        assert all(re.fullmatch("[a-z0-9_]{1,32}", item.command) and 1 <= len(item.description) <= 256
                   for item in items)
        listed.update(names(items))
    # Every active Command filter must have a menu entry, including each new command
    # sharing a handler. Only alternative spellings are exempt.
    aliases = {"mut_reset", "remind", "sud", "sud_stop", "joke", "giveChar"}
    handlers = Path(__file__).resolve().parents[1] / "src" / "handlers"
    missing = set()
    for path in handlers.glob("*.py"):
        if path.name == "music_handlers.py":  # router not mounted
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Command":
                for arg in ast.walk(node):
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.isascii():
                        if arg.value not in listed | aliases:
                            missing.add(arg.value)
    assert not missing


@pytest.mark.asyncio
async def test_register(configured):
    bot = AsyncMock()
    await register_commands(bot, configured)
    assert bot.set_my_commands.await_count == len(list(menus(configured)))


def test_shortcuts_and_role_separation(configured, monkeypatch):
    from services.command_menu import PROMPT, admin_guide
    chat = configured
    group = names(menu(chat, chat, admin=True))
    private = names(menu(chat, private=True, admin=True, prompt_admin=True))
    assert max(len(private), len(group)) <= 95
    assert {"tools", "pudge_help", "memory", "mem"} <= group & private
    assert {"memory_clear", "mem_fix", "vow_off", "pudge_start"} <= private - group
    assert {"pudge_stop", "pudge_hit", "analitika", "court_stop"} <= group - private
    assert not set(PROMPT) & names(menu(chat, private=True, admin=True))
    assert not set(PROMPT) & group
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    per_user = {scope.chat_id: names(items) for scope, items in menus(chat, {2})
                if getattr(scope, "chat_id", 0) > 0}
    assert "tools" in per_user[1] and "prompt" not in per_user[1]
    assert set(PROMPT) <= per_user[2]
    assert not {"admin", "tools", "budget", "mem"} & per_user[2]
    for personal in (True, False):
        guide = admin_guide(personal)
        assert len(guide) < 4096
        assert set(re.findall(r"(?<!<)/([a-z][a-z_]+)", guide)) <= group | private
        assert ("/budget" in guide) == personal
    monkeypatch.setenv("JARVIS_PERSONALITY", "off")
    assert not {"jarvis_state", "humor"} & names(menu(chat, private=True, admin=True))
    assert "/jarvis_state" not in admin_guide(True) and "/humor" not in admin_guide(True)


@pytest.mark.asyncio
async def test_tools_checks_actor(configured):
    from types import SimpleNamespace as NS
    from handlers.jarvis_sprint import JarvisSprint
    handler = JarvisSprint(AsyncMock())
    message = NS(from_user=NS(id=-1, is_bot=False), chat=NS(type="group"),
                 sender_chat=None, answer=AsyncMock())
    await handler.tools(message)
    message.from_user.id = Settings.ADMIN_IDS[0]
    message.sender_chat = True
    await handler.tools(message)
    message.sender_chat = None
    message.from_user.is_bot = True
    await handler.tools(message)
    message.answer.assert_not_awaited()
    message.from_user.is_bot = False
    await handler.tools(message)
    assert "/budget" not in message.answer.await_args.args[0]
    message.chat.type = "private"
    await handler.tools(message)
    assert "/budget" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_prompt_menu_change(configured, monkeypatch):
    from services.command_menu import refresh_private_menu
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    bot = AsyncMock()
    await refresh_private_menu(bot, 2, True)
    assert "grant" in names(bot.set_my_commands.await_args.args[0])
    await refresh_private_menu(bot, 2, False)
    assert bot.delete_my_commands.await_args.kwargs["scope"].chat_id == 2
    await refresh_private_menu(bot, 1, False)
    current = names(bot.set_my_commands.await_args.args[0])
    assert "tools" in current and "grant" not in current
    bot.set_my_commands.side_effect = TimeoutError
    await refresh_private_menu(bot, 1, True)


@pytest.mark.asyncio
async def test_grant_revoke_respect_database_permissions(monkeypatch):
    from types import SimpleNamespace as NS
    from handlers import prompt_handlers as prompt
    service = AsyncMock()
    monkeypatch.setattr(prompt, "get_prompt_service", lambda: service)
    monkeypatch.setattr(Settings, "ADMIN_IDS", [1])
    msg = NS(from_user=NS(id=1), text="/grant 2", bot=AsyncMock(), reply=AsyncMock())
    command = NS(args="2")
    service.is_admin.return_value = False
    await prompt.cmd_grant(msg, command)
    service.grant.assert_not_awaited()
    msg.bot.set_my_commands.assert_not_awaited()
    service.is_admin.return_value = True
    service.grant.return_value = True
    await prompt.cmd_grant(msg, command)
    assert "prompt" in names(msg.bot.set_my_commands.await_args.args[0])
    service.revoke.return_value = (False, "protected")
    await prompt.cmd_revoke(msg, command)
    msg.bot.delete_my_commands.assert_not_awaited()
    service.revoke.return_value = (True, "ok")
    await prompt.cmd_revoke(msg, command)
    assert msg.bot.delete_my_commands.await_args.kwargs["scope"].chat_id == 2
