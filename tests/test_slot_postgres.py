"""Run with PostgreSQL initdb and pg_ctl on PATH. No external database is used."""
import asyncio
from contextlib import asynccontextmanager
import os
import shutil
import subprocess
import tempfile
from unittest.mock import AsyncMock

import psycopg
import pytest

from database.player_service import PlayerService
from models.player import Player
from services import slot_account as slots


SCHEMA = """
CREATE TABLE pisunchik_data (
 player_id bigint PRIMARY KEY, player_name text, coins bigint, pisunchik_size int,
 items text[], statuetki text[], player_stocks text[], characteristics text[],
 chat_id bigint[], correct_answers text[], nnn_checkins text[], last_joke text,
 last_used timestamptz, last_prezervativ timestamptz, last_vor timestamptz,
 casino_last_used timestamptz, casino_usage_count int, ballzzz_number int, notified boolean,
 miniapp_daily_spins int, miniapp_last_spin_date timestamptz, miniapp_total_winnings numeric,
 pet jsonb, pet_titles jsonb, pet_active_title varchar, pet_revives_used int,
 pet_revives_reset_date timestamptz, trivia_streak int, last_trivia_date timestamptz,
 pet_hunger int, pet_happiness int, pet_hunger_last_decay timestamptz,
 pet_happiness_last_activity timestamptz, pet_ulta_used_date timestamptz,
 pet_ulta_free_roll_pending boolean, pet_ulta_oracle_pending boolean,
 pet_ulta_trivia_pending boolean, pet_casino_extra_spins int, pet_ulta_oracle_preview jsonb,
 pet_death_pending_notify boolean, wordle_streak int, wordle_max_streak int,
 wordle_wins int, wordle_played int, wordle_last_played_date timestamptz)
"""


class LocalDB:
    def __init__(self, path):
        self.path = path

    @asynccontextmanager
    async def connection(self):
        async with await psycopg.AsyncConnection.connect(
                host=self.path, dbname="postgres", user="slot_test") as conn:
            yield conn

    async def execute_query_strict(self, sql, args=()):
        async with self.connection() as conn:
            return await (await conn.execute(sql, args)).fetchall()


@pytest.fixture
def local_db(monkeypatch):
    for key in ("PGHOSTADDR", "PGSERVICE", "PGPORT", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    if not all(shutil.which(cmd) for cmd in ("initdb", "pg_ctl")) or (
            hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("needs local PostgreSQL tools and a non-root user")
    with tempfile.TemporaryDirectory(dir="/tmp") as path:
        data = path + "/data"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        subprocess.run(["initdb", "-D", data, "-U", "slot_test", "-A", "trust",
                        "--locale=C", "-E", "UTF8"], check=True, env=env, stdout=subprocess.DEVNULL)
        ctl = ["pg_ctl", "-D", data, "-w"]
        subprocess.run(ctl + ["-l", path + "/log", "-o", f"-h '' -k {path}", "start"],
                       env=env, check=True)
        try:
            yield LocalDB(path)
        finally:
            subprocess.run(ctl + ["-m", "fast", "stop"], env=env, check=True)


@pytest.mark.asyncio
async def test_spin_shop_and_stale_save(local_db, monkeypatch):
    db = local_db
    async with db.connection() as conn:
        await conn.execute(SCHEMA)
    players = PlayerService(db)
    for uid in (11, 22):
        assert await players.save_player(Player(uid, "test", coins=200), create_only=True)
    shop = await players.get_player(11)
    stale = players._deserialize_player(players._serialize_player(shop))
    day = (await db.execute_query_strict(slots.READ, (11,)))[0][-1]
    monkeypatch.setattr(slots.secrets, "randbelow", lambda n: 20)
    assert shop.spend_coins(80)
    shop.add_item("ticket")
    saved, first, second = await asyncio.gather(
        players.save_player(shop), slots.play(db, players, 11, day, 0),
        slots.play(db, players, 11, day, 0))
    assert saved and bool(first) != bool(second)
    stale.player_name = "old"
    assert not await players.save_player(stale)
    current = await players.get_player(11)
    assert (current.coins, current.items, current.miniapp_daily_spins) == (170, ["ticket"], 1)
    assert await players.save_player(current)
    # A stale inventory must not overwrite an item even at identical balances.
    competing = await players.get_player(11)
    current.add_item("bonus")
    assert await players.save_player(current)
    competing.add_item("other")
    assert not await players.save_player(competing)
    assert (await players.get_player(11)).items == ["ticket", "bonus"]
    assert "_account_snapshot" not in current.to_db_dict()
    players.remove_from_cache = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        await slots.play(db, players, 11, day, 1)
    assert await slots.play(db, players, 11, day, 1) is None
    status = slots.status((await db.execute_query_strict(slots.READ, (11,)))[0])
    assert (status["coins"], status["spins_left"], status["total_winnings"]) == (220, 4, 100)
    other = await players.get_player(22)
    assert other.coins == 200 and not other.items and not other.miniapp_daily_spins
