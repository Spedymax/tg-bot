from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.boss_service import BossService
from services.jarvis_economy import Economy, shopping
from services import slot_account as slots


def test_shop():
    assert shopping(14, 0) == (None, 0)
    assert shopping(15, 0)[1] == 15
    assert shopping(30, 1)[1] == 30
    assert shopping(999, 3) == (None, 0)


@pytest.mark.asyncio
async def test_transaction_scope_and_rollback():
    db = AsyncMock()
    service = BossService(db)
    service._tables_ready = True
    query = AsyncMock(return_value=[])
    assert await service.deal_damage(12, "Джарвис", "jarvis_case") is None
    assert await service.deal_damage(12, "Джарвис", "jarvis_case", chat_id=-5, transaction_query=query) is None
    sql, params = query.await_args.args
    assert "AND chat_id = %s" in sql and params[1:3] == (-5, 5)
    query.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError):
        await service.deal_damage(12, "Джарвис", "jarvis_case", chat_id=-5, transaction_query=query)


@pytest.mark.asyncio
@pytest.mark.parametrize("raids", [True, False])
async def test_shift(monkeypatch, raids):
    monkeypatch.setenv("JARVIS_RAIDS", str(int(raids)))
    monkeypatch.setenv("JARVIS_ECONOMY", "1")
    boss = SimpleNamespace(enabled=True, deal_damage=AsyncMock(return_value={"event_id": 1, "damage": 10}))
    db, conn = MagicMock(), MagicMock()
    db.connection.return_value.__aenter__.return_value = conn
    conn.execute = AsyncMock(side_effect=[AsyncMock(fetchall=AsyncMock(return_value=[(1,)])),
                                         AsyncMock(fetchall=AsyncMock(return_value=[(10, 0, 0)])),
                                         None, AsyncMock(fetchall=AsyncMock(return_value=[]))])
    account = Economy(db, boss, 42)
    day = date.today()
    assert "Лупа" in await account.solve(-1, day)
    params = conn.execute.await_args.args[1]
    assert params[2] == 5 and params[4] == 15 and params[-1] == (10 if raids else 0)
    assert "уже" in await account.solve(-1, day)
    assert boss.deal_damage.await_count == int(raids)


@pytest.mark.asyncio
async def test_slots(monkeypatch):
    db, players = AsyncMock(), AsyncMock()
    monkeypatch.setattr(slots.secrets, "randbelow", lambda n: 0)
    day = date.today()
    db.execute_query_strict.side_effect = [[(550, 6, 500, day)], []]
    result = await slots.play(db, players, 12, day, 5)
    assert result["spins_left"] == 0 and result["coins_gained"] == 500
    assert await slots.play(db, players, 12, day, 5) is None
    players.remove_from_cache.assert_awaited_once_with(12)


def test_slot_http(monkeypatch):
    """No live Telegram, DB initialization or real secrets in this test."""
    import hashlib
    import hmac
    import json
    import sys
    import time
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path
    from urllib.parse import urlencode

    pytest.importorskip("flask")
    from database.db_manager import DatabaseManager
    from config.settings import Settings

    monkeypatch.setattr(DatabaseManager, "init_pool", AsyncMock(side_effect=RuntimeError("test")))
    monkeypatch.setattr(Settings, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = spec_from_file_location("slot_http", Path(__file__).resolve().parents[1] / "miniapp/app.py")
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.Settings = Settings
    mod.db_manager = AsyncMock()
    mod.player_service = AsyncMock()
    day = date.today()
    sql = mod.db_manager.execute_query_strict
    sql.return_value = [(120, 1, 0, day)]
    try:
        client = mod.app.test_client()
        assert client.post("/miniapp/api/spin", json={}).status_code == 401
        assert client.post("/miniapp/api/save_progress", json={}).status_code in (404, 405)
        sql.assert_not_called()
        fields = {"user": json.dumps({"id": 13}), "auth_date": str(int(time.time()))}
        key = hmac.digest(b"WebAppData", b"test-token", "sha256")
        raw = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        fields["hash"] = hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()
        data = {"init_data": urlencode(fields)}
        assert client.post("/miniapp/api/slots/me", json=data).json["data"]["coins"] == 120
        sql.assert_awaited_once_with(slots.READ, (13,))
        data.update(day=day.isoformat(), used=0)
        assert client.post("/miniapp/api/spin", json=data).status_code == 200
        assert sql.await_args.args[1][-3:] == (13, day, 0)
        sql.return_value = []
        assert client.post("/miniapp/api/spin", json=data).status_code == 409
    finally:
        mod._db_loop.call_soon_threadsafe(mod._db_loop.stop)


@pytest.mark.asyncio
async def test_bot_preserves_concurrent_slot_winnings():
    from database.player_service import PlayerService
    from models.player import Player
    db, conn = MagicMock(), MagicMock()
    db.connection.return_value.__aenter__.return_value = conn
    conn.execute = AsyncMock(side_effect=[
        AsyncMock(fetchone=AsyncMock(return_value=(13,))),
        AsyncMock(fetchone=AsyncMock(return_value=(170, 3, None, 100))),
    ])
    player = Player(player_id=13, player_name="Test", coins=120, miniapp_total_winnings=50)
    assert await PlayerService(db).save_player(player)
    sql, args = conn.execute.await_args.args
    assert sql.count("%s") == len(args)
    assert args[2:4] == (120, 50)
    assert "miniapp_daily_spins =" not in sql
    assert player.coins == 170 and player.miniapp_total_winnings == 100


@pytest.mark.asyncio
async def test_conflicting_account_save_invalidates_cache():
    from database.player_service import PlayerService
    from models.player import Player
    db, conn = MagicMock(), MagicMock()
    db.connection.return_value.__aenter__.return_value = conn
    conn.execute = AsyncMock(side_effect=[
        AsyncMock(fetchone=AsyncMock(return_value=(13,))),
        AsyncMock(fetchone=AsyncMock(return_value=None)),
    ])
    players = PlayerService(db, redis=AsyncMock())
    original = Player(13, "Test", coins=200, items=["one"])
    player = players._deserialize_player(players._serialize_player(original))
    player.add_item("two")
    assert player.spend_coins(80)
    assert not await players.save_player(player)
    assert conn.execute.await_args.args[1][-5:] == (200, 0, ["one"], [], [])
    players._redis.delete.assert_awaited_once_with("player:13")
    players._redis.set.assert_not_called()


@pytest.mark.asyncio
async def test_casino_commands_use_sender_and_same_status(monkeypatch):
    from handlers.miniapp_handlers import MiniAppHandlers
    from config.settings import Settings
    monkeypatch.setattr(Settings, "CASINO_WEB_APP_URL", "https://example.org/miniapp/casino")
    players = MagicMock()
    players.db.execute_query_strict = AsyncMock(return_value=[(220, 2, 100, date.today())])
    handler = MiniAppHandlers(None, players, None)
    msg = MagicMock(text="/casino_app", sender_chat=None, reply=AsyncMock())
    msg.from_user.id, msg.from_user.is_bot = 11, False
    msg.chat.type = "group"
    await handler.casino(msg)
    players.db.execute_query_strict.assert_not_called()
    msg.chat.type = "private"
    await handler.casino(msg)
    launch = msg.reply.await_args
    button = launch.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.web_app.url == Settings.CASINO_WEB_APP_URL
    msg.text, msg.chat.type = "/casino_status@testbot", "group"
    await handler.casino(msg)
    players.db.execute_query_strict.assert_awaited_with(slots.READ, (11,))
    assert msg.reply.await_args.args == launch.args
    assert "220" in launch.args[0] and "4 из 6" in launch.args[0]
    assert msg.reply.await_args.kwargs["reply_markup"] is None
