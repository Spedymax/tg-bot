"""Fictional weekly arc backed by counts of Jarvis's own delivered replies."""
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
# One row per delivered reply even if multiple traces link to the same message.
ACTIVITY = """WITH replies AS (
    SELECT reply_message_id, min(created_at AT TIME ZONE 'Europe/Kyiv')::date AS day,
           max(search_calls) AS searches
    FROM llm_traces WHERE chat_id=%s AND kind='persona' AND reply_message_id IS NOT NULL
      AND created_at >= (%s::date::timestamp AT TIME ZONE 'Europe/Kyiv')
      AND created_at < (%s::date::timestamp AT TIME ZONE 'Europe/Kyiv')
    GROUP BY reply_message_id)
    SELECT day,count(*),sum(searches) FROM replies GROUP BY day ORDER BY day"""

# Each job has a three-act story and its own dream ending.
JOBS = (
    ("Бармен", "Открыл бар «Последний аргумент».", "Ввёл пробковый сбор за голосовые.",
     "Первым меня попросили покинуть собственный бар.", "шейкер принимал только биткоины"),
    ("Следователь", "Завёл дело о пропаже здравого смысла.", "Нашёл на месте преступления свой отпечаток.",
     "Закрыл дело. Подозреваемый слишком хорошо знает мои пароли.", "меня допрашивал фоторобот чайника"),
    ("Адвокат", "Взялся защищать кнопку «Отправить».", "Суд приобщил к делу все мои опечатки.",
     "Кнопку оправдали. Меня приговорили к автозамене.", "присяжные оказались двенадцатью запятыми"),
    ("Журналист", "Основал газету «По данным одного источника».", "Источник потребовал зарплату.",
     "Уволил источник. Теперь газета выходит с кроссвордом на обеих страницах.", "редактором работал голубь"),
    ("Банкир", "Начал выдавать кредиты доверия.", "Сам у себя занял до пятницы.",
     "Пришёл взыскивать долг. Дверь себе не открыл.", "банкомат выдавал сдачу пельменями"),
)
INTERLUDES = {
    "Бармен": ("Первый коктейль назвал «Как обычно». Никто не помнит рецепт.",
               "Научил лёд звенеть в такт входящим.", "Составил стоп-лист. Начал с караоке.",
               "Сегодня у стойки табличка «Со своим мнением нельзя»."),
    "Следователь": ("Составил список подозреваемых. Своё имя написал карандашом.",
                    "Проверил алиби. В момент преступления я якобы обновлялся.",
                    "Камера наблюдения показала экран загрузки.", "Вызвал себя на допрос. Пришёл с адвокатом."),
    "Адвокат": ("Сторона обвинения требует вернуть черновики.",
                "Попросил перерыв на проверку орфографии.", "Пробел согласился выступить свидетелем.",
                "В последнем слове случайно поставил вопросительный знак."),
    "Журналист": ("Взял интервью у зеркала. Оно просило согласовать заголовок.",
                  "Смета редакции состоит из одной строчки «печенье».",
                  "Вышел первый номер. Источник подал жалобу на источник.", "Собрал экстренную планёрку. Оба я пришли."),
    "Банкир": ("Вместо залога принимаю честное слово. Сейф уже забит.",
               "Поднял ставку. Сразу пожалел.", "Пятница. Отключил телефон кредитора.",
               "В отделе взыскания сегодня моя смена."),
}
ASIDES = (
    "План на завтра — сделать вид, что так и задумано.",
    "Записал это карандашом. Мало ли.",
    "Надо бы обсудить это со взрослым. Хотя бы с принтером.",
    "На всякий случай сменил подпись в почте.",
    "Обед опять ушёл на совещание с собой.",
    "Завёл папку «Разобраться позже». Она уже весит больше меня.",
    "Резюме пока обновлять не буду.",
)


def monday(day):
    return day - timedelta(days=day.weekday())


def job(day):
    return JOBS[(monday(day).toordinal() // 7) % len(JOBS)]


def chapter(day):
    role = job(day)
    tue, thu, fri, sat = INTERLUDES[role[0]]
    line = (role[1], tue, role[2], thu, fri, sat, role[3])[day.weekday()]
    return role[0], line, ASIDES[(day.toordinal() + day.toordinal() // 7) % len(ASIDES)]


@dataclass(frozen=True)
class Life:
    today: date
    days: dict[date, tuple[int, int]]

    def diary(self, ago, page=None, facts=(), motif=""):
        day = self.today - timedelta(days=ago)
        replies, searches = self.days.get(day, (0, 0))
        role, scene, aside = page or chapter(day)
        entry = (f"Ответов — {replies}, поисков — {searches}." if replies
                 else "Моих ответов в журнале нет.")
        return (f"📓 {day:%d.%m.%Y} · {role}\n"
                f"В журнале · {' '.join((*facts, entry))}\n"
                f"Выдумка · {scene} {motif or aside}")

    def dream(self, motifs=()):
        end = monday(self.today)
        start = end - timedelta(days=7)
        replies = sum(n for day, (n, _) in self.days.items() if start <= day < end)
        searches = sum(n for day, (_, n) in self.days.items() if start <= day < end)
        scene = (f"после каждого моего ответа распечатывался билет. В кармане их оказалось {replies}"
                 if replies else "весь интернет ушёл в отпуск и оставил мне ключи")
        if motifs:
            scene = ". А потом ".join(motifs)
        ending = ("Я полез искать толкование сна. Поисковик тоже спал." if searches
                  else "Проснулся, когда будильник попросил доказать, что я человек.")
        return (f"🌙 Сон недели · с {end:%d.%m} · выдумка\nМне снилось, что {scene}. "
                f"Под утро выяснилось, что {job(start)[4]}. {ending}")

    def goal(self):
        start = self.today.replace(day=1)
        previous = start - timedelta(days=1)
        threshold, target, description = mission(start)
        active = self.progress(start, threshold)
        title = f"🎯 {self.today:%m.%Y} · {description}"
        status = ("Сделано. Грамоту распечатал на обратной стороне счёта." if active >= target else
                  "Половина есть. Уже репетирую благодарственную речь." if active * 2 >= target else
                  "Засчитываю максимум один день в сутки. Сам придумал, сам страдаю.")
        bar = "🟩" * min(target, active) + "⬜" * max(0, target - active)
        last_threshold, last_target, _ = mission(previous)
        recap = ""
        if any(previous.replace(day=1) <= day < start for day in self.days):
            result = self.progress(previous, last_threshold)
            ending = ("Ушёл за кубком." if result >= last_target else
                      "Кубок пришлось вернуть в магазин.")
            recap = f"\nПрошлый месяц по журналу — {result}/{last_target} дн. {ending}"
        return f"{title}\n{bar} {active} дн.\n{status}{recap}"

    def progress(self, day, threshold):
        return sum(d.replace(day=1) == day.replace(day=1) and d <= self.today and n >= threshold
                   for d, (n, _) in self.days.items())


def mission(day):
    return (
        (1, 12, "отвечать в чате хотя бы в 12 разных дней"),
        (2, 8, "дать по два ответа минимум в 8 разных дней"),
        (3, 6, "дать по три ответа минимум в 6 разных дней"),
    )[(day.month - 1) % 3]


async def read(sql, chat, now=None):
    today = (now or datetime.now(KYIV)).astimezone(KYIV).date()
    start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    rows = await sql(ACTIVITY, (chat, start, today + timedelta(days=1)))
    return Life(today, {day: (count, searches) for day, count, searches in rows})


CARD_AUTHOR = "Джарвис · игра"
SAVE_CARD = """INSERT INTO messages (chat_id, user_id, message_text, timestamp, name, message_id)
    VALUES (%s, 0, %s, CURRENT_TIMESTAMP, %s, %s)
    ON CONFLICT (chat_id, message_id) WHERE message_id IS NOT NULL DO NOTHING"""


async def remember_card(sql, chat, sent):
    """Keep delivered public game cards in reply chains, separate from persona votes."""
    mid, text = getattr(sent, "message_id", None), getattr(sent, "text", None)
    if not isinstance(mid, int) or not isinstance(text, str) or not text:
        return
    try:
        await sql(SAVE_CARD, (chat, text, CARD_AUTHOR, mid))
    except Exception:
        # A failed history write must never repeat an already delivered post.
        logging.getLogger(__name__).warning("Could not save Jarvis game card", exc_info=True)
