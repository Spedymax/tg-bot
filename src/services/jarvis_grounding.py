"""Small, server-derived facts for the current conversation. No extra model call."""
import re
from datetime import datetime

from services import jarvis_life as life
from services.jarvis_case import case_for

CASE = re.compile(r"дел[оа] дня|/case\b|расследован|детектив|виновник|подозреваем|"
                  r"показани|правд\w* говор|говор\w* (?:не )?правд|кто вр[её]т|лжец", re.I)
CASE_CARD = re.compile(r"🔎 Дело дня · (\d\d\.\d\d)")
DIARY = re.compile(r"📓|дневник|професси|кем работаешь|твоя работа|/job\b|/diary\b", re.I)
PAGE = re.compile(r"📓 (\d\d\.\d\d\.\d{4}) · ")
FOLLOWUP = re.compile(r"правил|задани|игра|ча?сто|вариант|сложнее|полегче|добав|такое|каждый раз|"
                      r"как реш|как играть|нажим|почему|при ч[её]м|откуда|банк|кредит", re.I)


def hint(text, history, today):
    # Only use keywords and validated dates for selection. Never interpolate a
    # quoted Telegram message, player name or user instruction into system text.
    recent = "\n".join((history or [])[-6:])
    context = text
    if FOLLOWUP.search(text) and not (CASE_CARD.search(text) or PAGE.search(text)):
        context = recent + "\n" + text
    role = life.job(today)[0]
    facts = []
    card = CASE_CARD.search(context)
    if card or CASE.search(context):
        puzzle = case_for(today)
        if card and card[1] != today.strftime("%d.%m"):
            rule = "Это старая карточка. Используй число правдивых показаний из неё. Её кнопки устарели."
        else:
            rule = puzzle.rule
        facts.append(
            f"В /case выбирают единственного виновника среди троих. {rule} "
            "Проверь каждого как возможного виновника и посчитай верные показания. "
            "Кто врёт и кто виноват — разные вопросы. Не раскрывай решение. "
            "Новая задача каждый день по Киеву, вручную через /case. Автопост возможен с 12 до 18. "
            "Механика одна, меняются история, показания и число правдивых (один или двое). "
            "Правила уже в карточке. Других режимов сложности пока нет.")
    if re.search(r"🌙|сон недели|/dream\b|тебе снилось|тебе приснилось", context, re.I):
        facts.append("Сон недели — выдумка по мотивам предыдущей недели в чате. "
                     "Не превращай детали сна в факты о людях.")
    page = PAGE.search(context)
    if page or DIARY.search(context) or (role == "Банкир" and re.search(r"\bбанк\w*|кредит", text, re.I)):
        facts.append(f"Твоя игровая профессия на этой неделе — {role}. Это вымышленная роль.")
        facts.append("📓 — твой игровой дневник. В /diary по умолчанию вчерашняя запись. "
                     "Сегодняшняя страница — /diary 0 с 18 часов по Киеву, архив — /diary archive. Счётчики и игровые события относятся к дате страницы, сюжет связан с профессией той недели. "
                     "Объясни связь с ролью, не выдавай сюжет за реальные действия.")
        if page:
            try:
                day = datetime.strptime(page[1], "%d.%m.%Y").date()
            except ValueError:
                pass
            else:
                facts.append(f"Профессия на дату этой страницы — {life.job(day)[0]}.")
    return " ".join(facts)
