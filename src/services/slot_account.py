"""Server-owned UTC spin counter. A day and slot number identify one attempt."""
import secrets

LIMIT = 6
USED = """CASE WHEN (miniapp_last_spin_date AT TIME ZONE 'UTC')::date =
                 (statement_timestamp() AT TIME ZONE 'UTC')::date
          THEN coalesce(miniapp_daily_spins,0) ELSE 0 END"""
FIELDS = f"""coins, {USED}, coalesce(miniapp_total_winnings,0),
             (statement_timestamp() AT TIME ZONE 'UTC')::date"""
READ = f"SELECT {FIELDS} FROM pisunchik_data WHERE player_id=%s"
SPIN = f"""UPDATE pisunchik_data SET coins=coins+%s,
    miniapp_daily_spins=({USED})+1, miniapp_last_spin_date=statement_timestamp(),
    miniapp_total_winnings=coalesce(miniapp_total_winnings,0)+%s
    WHERE player_id=%s AND (statement_timestamp() AT TIME ZONE 'UTC')::date=%s
      AND ({USED})=%s AND ({USED})<{LIMIT}
    RETURNING {FIELDS}"""


def prize(n):
    for cutoff, kind, value in ((3, "jackpot", 500), (8, "big_win", 300),
                                (15, "medium_win", 150), (25, "small_win", 50)):
        if n < cutoff:
            return dict(type=kind, value=value)
    return dict(type="lose", value=0, text="Попробуйте ещё раз! 🎲")


def status(row):
    coins, used, total, day = row
    return dict(coins=int(coins), spins_left=max(0, LIMIT-used), daily_spins=used,
                max_daily_spins=LIMIT, total_winnings=float(total), day=day.isoformat())


async def play(db, players, uid, day, used):
    reward = prize(secrets.randbelow(100))
    amount = reward["value"]
    rows = await db.execute_query_strict(SPIN, (amount, amount, uid, day, used))
    if not rows:
        return None
    await players.remove_from_cache(uid)
    return dict(status(rows[0]), prize=reward, coins_gained=amount)
