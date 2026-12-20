"""Replay shared game milestones. Never infer who solved a case from the wallet."""
from dataclasses import dataclass
from datetime import date
import re

from services.ai_budget import enabled
from services.jarvis_player import PETS

# Only dated, committed events. Replaying a command cannot advance any opinion.
WALLET = """(SELECT day, 'case' AS topic FROM jarvis_wallet
             WHERE chat_id=%s AND delta=1 ORDER BY day LIMIT 7)
            UNION ALL
            (SELECT day, 'pet' FROM jarvis_wallet
             WHERE chat_id=%s AND delta=-1 ORDER BY day LIMIT 70)"""
RAID = """ UNION ALL (SELECT day, 'raid' FROM jarvis_shifts
             WHERE chat_id=%s AND raid_id IS NOT NULL AND damage>0 ORDER BY day LIMIT 2)"""
TITLES = {"case": "🔎 Дело дня", "pet": "🐣 Пиксель", "raid": "⚔️ Рейд"}
TOPICS = {
    "pet": re.compile(r"\b(?:пиксел[ьяюе]|пикселем|тво\w* питом\w*)\b", re.I),
    "raid": re.compile(r"\b(?:рейд\w*|пудж\w*|босс\w*)\b", re.I),
    "case": re.compile(r"дел[оау] дня|/case\b|детектив|сыщик|любим\w* игр|какая игра|во что любишь играть", re.I),
}
ASK = re.compile(r"мнени|считаешь|думаешь|передумал|разубедил|неправ|не прав|любим|нравит|"
                 r"как тебе|ставишь на|веришь|во что любишь|переоцен|стоило ли", re.I)


def topic(text):
    if ASK.search(text):
        return next((k for k, pattern in TOPICS.items() if pattern.search(text)), None)


@dataclass(frozen=True)
class View:
    stance: str
    change: str
    day: date | None = None
    reason: str = ""

    def line(self):
        return f"{self.day:%d.%m.%Y} · {self.reason}. {self.stance}" if self.day else self.stance


def history(rows, raids):
    views = {
        "case": [View("Моя любимая игра — дело дня. Пока я за версию «нам просто везёт».",
                      "Покажите мне три раскрытых дела.")],
        "pet": [View("Греть яйцо за жетон? Я бы пока копил.", "Попробуем один раз и посмотрим.")],
    }
    if raids:
        views["raid"] = [View("Против босса с лупой? Я пока за то, чтобы позвать взрослого.",
                              "Хочу увидеть урон от раскрытого дела в живом рейде.")]
    counts = dict.fromkeys(views, 0)
    for day, key in rows:
        counts[key] += 1
        n = counts[key]
        if key == "case" and n == 3:
            views[key].append(View("Ладно, беру слова про везение обратно. У нас есть метод.",
                                   "На седьмом деле доверю вам ключи от агентства.", day, "Раскрыли третье дело"))
        elif key == "case" and n == 7:
            views[key].append(View("Вручаю вам ключи от агентства. Сам буду брать трубку.",
                                   "", day, "Раскрыли седьмое дело"))
        elif key == "pet" and n == 1:
            views[key].append(View("Забираю слова про экономию обратно. Греем дальше.",
                                   "Хочу увидеть, кто вылупится.", day, "Первый жетон дал Пикселю 10 XP"))
        elif key == "pet" and PETS.get_stage_from_xp(n*10) != PETS.get_stage_from_xp((n-1)*10):
            stage = PETS.get_stage_from_xp(n*10)
            stance = {"baby": "Вылупился! С этого дня Пиксель мой стажёр.",
                      "adult": "Повышаю Пикселя до напарника. Пусть тоже пишет отчёты.",
                      "legendary": "Кажется, теперь стажёр тут я."}[stage]
            views[key].append(View(stance, "Жду следующей эволюции." if stage != "legendary" else "",
                                   day, f"Пиксель достиг стадии «{PETS.get_stage_name(stage)}»"))
        elif key == "raid" and n == 1:
            views[key].append(View("Снимаю возражения. Лупа пробивает броню.",
                                   "Повторим в другой день?", day, "Первый урон боссу за дело дня"))
        elif key == "raid" and n == 2:
            views[key].append(View("Беру лупу в каждый рейд. Мечом улики искать неудобно.",
                                   "", day, "Урон за дело прошёл в два разных дня"))
    return views


async def read(sql, chat):
    raids = enabled("RAIDS")
    rows = await sql(WALLET + (RAID if raids else "") + " ORDER BY day, topic",
                     (chat, chat, chat) if raids else (chat, chat))
    return history(rows, raids)


def render(views, full=False):
    lines = ["🗣 Мои игровые убеждения"]
    for key, trail in views.items():
        lines.append("\n" + TITLES[key])
        lines.extend(view.line() for view in (trail if full else trail[-1:]))
        if full and trail[-1].change:
            lines.append(trail[-1].change)
    if not full:
        lines.append("\n/opinions history — как я передумал")
    return "\n".join(lines)


def cue(views, key):
    trail = views[key]
    current = trail[-1]
    previous = f" Раньше думал так — {trail[-2].stance}" if len(trail) > 1 else ""
    favorite = " Любимая игра — дело дня." if key == "case" and len(trail) > 1 else ""
    return (f"Твоя игровая позиция ({TITLES[key]}) — {current.line()}{previous}{favorite} "
            f"{current.change} Это общий результат чата. Не приписывай его отдельному игроку").strip()
