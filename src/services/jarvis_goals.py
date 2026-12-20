"""One group mission per Kyiv month, derived from the existing reward ledger."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from services import jarvis_life as life
from services.ai_budget import enabled
from services.jarvis_player import PETS

# Older care rows are bounded by the XP cap. They fix eligibility at month start.
FIRST_MONTH = date(2026, 12, 1)
WALLET = """SELECT day,delta FROM jarvis_wallet
    WHERE chat_id=%s AND day<=%s AND (day>=%s OR delta=-1)"""


@dataclass(frozen=True)
class Mission:
    target: int
    title: str
    task: str
    halfway: str
    success: str
    failure: str


AGENCY = Mission(5, "Открыть детективное агентство", "Раскрыть /case в 5 разных дней",
                 "Офис уже есть. Пока это стул в коридоре.",
                 "Агентство открыто. Первое дело — кто спиздил мой стул?",
                 "Агентство не открылось. Зато я теперь подозреваемый.")
PIXEL = Mission(4, "Подготовить Пикселя к выставке", "Ухаживать за Пикселем через /jarvis_pet в 4 разных дня",
                "Команду «сидеть» освоили. Пока только я.",
                "Взяли золото! Пиксель в номинации «питомец», я — «поводок».",
                "На выставку не попали. Пиксель съел заявку.")
STREAK = Mission(3, "Поймать серийного вора", "Раскрывать /case 3 дня подряд · лучшая серия",
                 "Два дня иду по следу. Походу, он тоже ходит кругами.",
                 "Вора поймал. Это я забирал ручки из офиса.",
                 "Вор ушёл. Вместе с папкой «Как поймать вора».")


def score(start, cases, care):
    index = start.month % 3
    if index == 1 and (sum(d < start for d in care) + PIXEL.target) * 10 <= PETS.xp_thresholds["max_xp"]:
        return PIXEL, sum(d.replace(day=1) == start for d in care)
    days = sorted(d for d in cases if d.replace(day=1) == start)
    if index != 2:
        return AGENCY, len(days)
    best = run = 0
    previous = None
    for day in days:
        run = run + 1 if previous and day - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = day
    return STREAK, best


def render(today, rows, *, facts=False):
    start = today.replace(day=1)
    previous = (start - timedelta(days=1)).replace(day=1)
    cases = {d for d, delta in rows if delta == 1 and d <= today}
    care = {d for d, delta in rows if delta == -1 and d <= today}
    mission, count = score(start, cases, care)
    done = count >= mission.target
    lines = [f"🎯 {today:%m.%Y} · {mission.title}", mission.task]
    bar = "🟩" * min(count, mission.target) + "⬜" * max(0, mission.target - count)
    progress = f"{count}/{mission.target} дн."
    lines.append(("" if facts else bar + " ") + progress + (" Сделано!" if done else ""))
    if not done:
        action = "/jarvis_pet" if mission == PIXEL else "/case"
        counted = today in (care if mission == PIXEL else cases)
        lines.append("Сегодня уже зачтено." if counted else f"Сегодня ещё можно засчитать {action}.")
    if not facts:
        if done:
            lines.append(mission.success)
        elif count * 2 >= mission.target:
            lines.append("Половина есть! " + mission.halfway)
    if previous >= FIRST_MONTH and any(previous <= d < start for d in cases | care):
        last, total = score(previous, cases, care)
        won = total >= last.target
        ending = ("выполнено" if won else "не выполнено") if facts else (last.success if won else last.failure)
        lines.append(f"Итог {previous:%m.%Y} · {last.title} · {total}/{last.target} дн. — {ending}")
    return "\n".join(lines)


async def read(sql, chat, now=None, *, facts=False):
    now = now or datetime.now(life.KYIV)
    today = now.astimezone(life.KYIV).date()
    if not enabled("PLAYER") or today < FIRST_MONTH:
        return (await life.read(sql, chat, now)).goal()
    previous = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    rows = await sql(WALLET, (chat, today, previous))
    return render(today, rows, facts=facts)
