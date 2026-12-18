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


def test_menu_coverage(configured):
    listed = set()
    for scope, items in menus(configured):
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
