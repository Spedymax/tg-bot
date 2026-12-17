"""Non-transferable group rewards. No player_id, BTC balance or Mini App writes."""
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from services.jarvis_life import job
from services.pet_service import PetService

PETS = PetService(str(Path(__file__).resolve().parents[2] / "assets/data/pet_titles.json"))
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jarvis_players (
        chat_id bigint PRIMARY KEY, solved integer NOT NULL CHECK (solved > 0),
        balance integer NOT NULL CHECK (balance BETWEEN 0 AND solved),
        last_case date NOT NULL, last_care date)""",
    """CREATE TABLE IF NOT EXISTS jarvis_wallet (
        chat_id bigint NOT NULL REFERENCES jarvis_players(chat_id),
        day date NOT NULL, delta smallint NOT NULL CHECK (delta IN (-1,1)),
        seq bigserial NOT NULL, PRIMARY KEY(chat_id,day,delta))""",
)
# One statement per mutation, including the ledger. Postgres rechecks the
# predicate after waiting on another writer. Old buttons cannot advance a day.
EARN = """WITH earned AS (
    INSERT INTO jarvis_players AS p (chat_id,solved,balance,last_case)
    SELECT %s,1,1,%s::date WHERE %s::date=(now() AT TIME ZONE 'Europe/Kyiv')::date
    ON CONFLICT(chat_id) DO UPDATE SET solved=p.solved+1, balance=p.balance+1,
        last_case=excluded.last_case WHERE p.last_case < excluded.last_case
    RETURNING chat_id,last_case)
    INSERT INTO jarvis_wallet(chat_id,day,delta) SELECT chat_id,last_case,1 FROM earned
    RETURNING delta"""
CARE = """WITH spent AS (
    UPDATE jarvis_players SET balance=balance-1,last_care=%s::date
    WHERE chat_id=%s AND balance>0 AND (solved-balance)*10 < %s AND (last_care IS NULL OR last_care < %s::date)
      AND %s::date=(now() AT TIME ZONE 'Europe/Kyiv')::date
    RETURNING chat_id,last_care,solved-balance AS meals),
    logged AS (
    INSERT INTO jarvis_wallet(chat_id,day,delta) SELECT chat_id,last_care,-1 FROM spent
    RETURNING chat_id)
    SELECT meals FROM spent JOIN logged USING(chat_id)"""
GET = "SELECT solved,balance,last_case,last_care FROM jarvis_players WHERE chat_id=%s"
HISTORY = """SELECT day,delta FROM jarvis_wallet WHERE chat_id=%s ORDER BY seq DESC LIMIT 6"""


@dataclass(frozen=True)
class Profile:
    solved: int = 0
    balance: int = 0
    last_case: date | None = None
    last_care: date | None = None

    @property
    def xp(self):
        return min((self.solved - self.balance) * 10, PETS.xp_thresholds["max_xp"])

    def pet(self):
        stage = PETS.get_stage_from_xp(self.xp)
        milestone = PETS.get_xp_for_next_evolution(stage)
        next_level = f"До эволюции — {milestone - self.xp} XP" if milestone else "Высшая форма"
        return (f"{PETS.get_stage_emoji(stage)} Пиксель · {PETS.get_stage_name(stage)}\n"
                f"Уровень {PETS.calculate_level(self.xp)} · {self.xp} XP · {next_level}")

    def card(self, today):
        title = ("Легенда сыска" if self.solved >= 30 else "Частный детектив" if self.solved >= 7
                 else "Стажёр с лупой")
        task = ("Дело дня раскрыто." if self.last_case == today else "Раскройте /case вместе со мной.")
        return (f"🕵️ Джарвис · {title}\nРабота недели — {job(today)[0]}\n"
                f"Раскрыто дел — {self.solved} · Жетонов — {self.balance}\n\n"
                f"{self.pet()}\n\n{task} Первый верный ответ за день приносит мне один жетон.\n"
                "/jarvis_pet — позаботиться о Пикселе\n/jarvis_wallet — история жетонов")


class Player:
    def __init__(self, sql):
        self.sql = sql

    async def setup(self):
        for statement in SCHEMA:
            await self.sql(statement)

    async def profile(self, chat):
        rows = await self.sql(GET, (chat,))
        return Profile(*rows[0]) if rows else Profile()

    async def earn(self, chat, today):
        return bool(await self.sql(EARN, (chat, today, today)))

    async def care(self, chat, today):
        count = await self.sql(CARE, (today, chat, PETS.xp_thresholds["max_xp"], today, today))
        if not count:
            return "Жетон не списан. Проверь уровень Пикселя, баланс и дневной лимит в /jarvis_pet."
        xp = count[0][0] * 10
        if PETS.get_stage_from_xp(xp) != PETS.get_stage_from_xp(xp - 10):
            return "Пиксель эволюционировал! −1 жетон. Загляни в /jarvis_pet."
        return "Пиксель доволен! −1 жетон, +10 XP."

    async def wallet(self, chat):
        rows = await self.sql(HISTORY, (chat,))
        lines = [f"{day:%d.%m} · " + ("+1 за дело" if delta > 0 else "−1 на Пикселя")
                 for day, delta in rows]
        state = await self.profile(chat)
        return (f"🪙 Жетонов у Джарвиса — {state.balance}\n" +
                ("\n".join(lines) or "Пока пусто. Начните с /case.") +
                "\nЖетоны действуют только для Пикселя. Обмена на BTC нет.")
