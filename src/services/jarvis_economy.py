"""One group case = one shift. The bot never owns a human login or a transferable balance."""
from dataclasses import dataclass
from datetime import datetime

from config.game_config import GameConfig
from services.jarvis_player import EARN
from services.jarvis_life import KYIV, job
from services.ai_budget import enabled

SHIFT = GameConfig.PISUNCHIK_MIN_COINS
# Cosmetic upgrades only. No damage boost, withdrawals or player transfers.
BASIC = ("🔎 Лупа", "🧥 Плащ", "🚲 Служебный велосипед")
GEAR = {**dict(zip(BASIC, (15, 30, 60))), "🍸 Шейкер": 15, "🎙 Диктофон": 20, "🐷 Копилка": 10}
PREFERENCES = {
    "Бармен": ("🍸 Шейкер", "Хочу взболтать аргументы, пока они не осели."),
    "Следователь": ("🔎 Лупа", "Буду искать улики в мелком шрифте."),
    "Адвокат": ("🧥 Плащ", "В нём эффектнее покидать зал суда."),
    "Журналист": ("🎙 Диктофон", "Мой единственный источник постоянно меняет показания."),
    "Банкир": ("🐷 Копилка", "Нужен зам по финансам, который умеет молчать."),
}
SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_shifts (
    chat_id bigint NOT NULL, day date NOT NULL, pay integer NOT NULL CHECK(pay>=0),
    purchase text, spent integer NOT NULL DEFAULT 0 CHECK(spent>=0),
    raid_id integer, damage integer NOT NULL DEFAULT 0 CHECK(damage>=0),
    PRIMARY KEY (chat_id, day), UNIQUE (chat_id, purchase))"""
TOTALS = """SELECT COALESCE(sum(pay-spent),0),COALESCE(array_agg(purchase ORDER BY day)
            FILTER (WHERE purchase IS NOT NULL), ARRAY[]::text[]),COALESCE(sum(damage),0)
            FROM jarvis_shifts WHERE chat_id=%s"""


def reserve(day):
    # Keep one or two shifts in reserve, depending on the current job.
    if not enabled("AUTONOMY"):
        return 0
    return {"Банкир": 2 * SHIFT, "Адвокат": SHIFT, "Следователь": SHIFT}.get(job(day)[0], 0)


@dataclass(frozen=True)
class Plan:
    item: str | None
    price: int
    floor: int
    missing: int
    reason: str

    def purchase(self):
        return (self.item, self.price) if self.item and not self.missing else (None, 0)


def shopping(day, balance, owned):
    """Choose one target for the current job, including when still saving up."""
    floor = reserve(day)
    reason = "Беру самое дешёвое из того, чего ещё нет."
    if enabled("AUTONOMY"):
        role = job(day)[0]
        favorite, motive = PREFERENCES[role]
        if favorite not in owned:
            item = favorite
            reason = f"Профессия недели — {role}. {motive}"
        else:
            item = min((name for name in GEAR if name not in owned), key=GEAR.get, default=None)
    else:
        item = next((name for name in BASIC if name not in owned), None)
    if not item:
        return Plan(None, 0, floor, 0, "Весь ассортимент собран. Коплю дальше.")
    price = GEAR[item]
    return Plan(item, price, floor, max(0, price + floor - balance), reason)


def account_summary(day, balance, owned):
    plan = shopping(day, balance, owned)
    lines = [f"💰 Игровой счёт Джарвиса — {balance} BTC · за дело +{SHIFT} BTC"]
    if owned:
        lines.append("Снаряжение — " + ", ".join(owned))
    if plan.item:
        lines.append(f"План недели — {plan.item} за {plan.price} BTC · резерв {plan.floor} BTC.")
        lines.append(f"Не хватает {plan.missing} BTC с учётом резерва." if plan.missing else
                     "Денег хватает. Покупка при следующей оплаченной смене.")
    lines.append(plan.reason)
    return "\n".join(lines)


async def wallet_info(sql, chat):
    balance, owned, _ = (await sql(TOTALS, (chat,)))[0]
    return account_summary(datetime.now(KYIV).date(), balance, owned)


class Economy:
    def __init__(self, db, boss, bot_id):
        self.db, self.boss, self.bot_id = db, boss, bot_id

    async def setup(self):
        await self.db.execute_query_strict(SCHEMA)
        if enabled("RAIDS") and self.boss.enabled and self.bot_id:
            await self.boss.ensure_tables()

    async def solve(self, chat, today):
        """Keep the daily token, salary, purchase, hit and boss scenes in one transaction."""
        async with self.db.connection() as conn, conn.transaction():
            async def query(sql, params):
                return await (await conn.execute(sql, params)).fetchall()

            if not await query(EARN, (chat, today, today)):
                return "Награда за сегодня уже получена."
            pay = SHIFT if enabled("ECONOMY") else 0
            balance, owned, _ = (await query(TOTALS, (chat,)))[0]
            item, spent = shopping(today, balance + pay, owned).purchase() if pay else (None, 0)
            raid = None
            if enabled("RAIDS") and self.boss.enabled and self.bot_id:
                raid = await self.boss.deal_damage(self.bot_id, "Джарвис", "jarvis_case",
                                                   chat_id=chat, transaction_query=query)
            await conn.execute(
                """INSERT INTO jarvis_shifts(chat_id,day,pay,purchase,spent,raid_id,damage)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (chat, today, pay, item, spent, raid["event_id"] if raid else None,
                 raid["damage"] if raid else 0))
            parts = ["+1 жетон"]
            if pay:
                parts.append(f"+{pay} BTC")
            if item:
                parts.append(f"купил {item} за {spent} BTC")
            if raid:
                parts.append(f'урон {raid["damage"]}')
            return "Джарвис · " + " · ".join(parts)

    async def summary(self, chat):
        balance, owned, total = (await self.db.execute_query_strict(TOTALS, (chat,)))[0]
        lines = []
        if enabled("ECONOMY"):
            lines.append(account_summary(datetime.now(KYIV).date(), balance, owned))
        if enabled("RAIDS"):
            lines.append(f"⚔️ Урон в рейдах за всё время — {total}")
        return "\n".join(lines)

    async def history(self, chat):
        rows = await self.db.execute_query_strict(
            """SELECT day,pay,purchase,spent,raid_id,damage FROM jarvis_shifts
               WHERE chat_id=%s ORDER BY day DESC LIMIT 5""", (chat,))
        lines = [await self.summary(chat)]
        for day, pay, item, spent, raid, damage in rows:
            parts = [day.strftime("%d.%m")]
            if pay:
                parts.append(f"+{pay} BTC")
            if item:
                parts.append(f"−{spent} BTC за {item}")
            if raid:
                parts.append(f"рейд №{raid} · {damage} урона")
            if len(parts) > 1:
                lines.append(" · ".join(parts))
        return "\n".join(lines)
