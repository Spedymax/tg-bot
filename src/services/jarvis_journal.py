"""One fictional page per group and Kyiv date. Re-read all removable evidence."""
from datetime import date, datetime, timedelta

from services import jarvis_life as life, jarvis_personality as social
from services.ai_budget import enabled

SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_diary (
    chat_id bigint NOT NULL, day date NOT NULL, role text NOT NULL,
    chapter text NOT NULL, aside text NOT NULL,
    PRIMARY KEY (chat_id,day))"""
SAVE = """INSERT INTO jarvis_diary(chat_id,day,role,chapter,aside)
    VALUES (%s,%s,%s,%s,%s) ON CONFLICT(chat_id,day) DO NOTHING"""
PAGE = "SELECT role,chapter,aside FROM jarvis_diary WHERE chat_id=%s AND day=%s"
INDEX = "SELECT day,role FROM jarvis_diary WHERE chat_id=%s ORDER BY day DESC LIMIT 14"
WALLET = """SELECT delta FROM jarvis_wallet WHERE chat_id=%s AND day >= %s AND day < %s"""
SHIFTS = """SELECT purchase IS NOT NULL, damage FROM jarvis_shifts
    WHERE chat_id=%s AND day >= %s AND day < %s"""
# Only a fixed theme crosses the DB boundary. A revoked, edited or missing
# original drops out of both the diary and the dream at the next read.
THEME = r"""SELECT motif,user_id FROM (
    SELECT CASE
      WHEN words COLLATE "C" ~ ' (дот[ауые]|dota|катк[ауеи]|лобби|мид) ' THEN 'game'
      WHEN words COLLATE "C" ~ ' (пицц[аыуе]|пельмен[а-яё]*|шаурм[а-яё]*|бургер[а-яё]*) ' THEN 'meal'
      WHEN words COLLATE "C" ~ ' (баг[аиу]?|сервер[а-яё]*|депло[а-яё]*|прод|хотфикс[а-яё]*) ' THEN 'code'
      WHEN words COLLATE "C" ~ ' (поезд[а-яё]*|вокзал[а-яё]*|рейс[а-яё]*|самол[её]т[а-яё]*) ' THEN 'trip'
    END AS motif, m.timestamp, m.message_id, m.user_id
    FROM jarvis_quotes q JOIN messages m USING(chat_id,message_id,user_id)
    CROSS JOIN LATERAL (
        SELECT ' ' || regexp_replace(translate(lower(m.message_text),
          'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ','абвгдеёжзийклмнопрстуфхцчшщъыьэюя')
          COLLATE "C", '[^а-яёa-z0-9]+',' ','g') || ' ' AS words
    ) normalized
    WHERE q.chat_id=%s AND md5(m.message_text)=q.fingerprint
      AND m.timestamp >= (%s::date::timestamp AT TIME ZONE 'Europe/Kyiv') AT TIME ZONE 'UTC'
      AND m.timestamp < (%s::date::timestamp AT TIME ZONE 'Europe/Kyiv') AT TIME ZONE 'UTC'
    ) t WHERE motif IS NOT NULL ORDER BY timestamp DESC,message_id DESC LIMIT 1"""

# Diary punchline and weekly dream setting, never an assertion about a member.
MOTIFS = {
    "game": ("Попросил на работе выходной. Сказали, что сначала надо выиграть мид.",
             "нас собрали в лобби на собеседование. На мид взяли бухгалтера"),
    "meal": ("Заказал ужин на троих. Курьер привёз три вилки и один промокод.",
             "мы открыли круглосуточную доставку пельменей. Первый заказ пришёл из морозилки"),
    "code": ("Выложил правку в пятницу. У сервера теперь тоже есть выходной.",
             "сервер подал заявление на отпуск. Вместо него на смену вышел чайник"),
    "trip": ("На вокзале объявили посадку на вчерашний поезд. Я опять не успел.",
             "мы ехали в вагоне тишины, а проводник принимал билеты только голосовыми"),
    "raid": ("В графе «производственная травма» написал «босс». Кадры поняли это по-своему.",
             "босс пришёл ко мне за справкой о побоях"),
    "pet": ("Пиксель уснул на клавиатуре. Первый в отделе, кто закрыл все вкладки.",
            "Пиксель открыл школу дрессировки людей"),
    "case": ("Сдал дело в архив. Через минуту архив нанял меня выяснить, куда оно делось.",
             "мы раскрыли пропажу улик. Оказалось, я сложил их в папку «Разное»"),
    "shop": ("Сохранил чек на снаряжение. Теперь осталось вспомнить, куда.",
             "в магазине снаряжения сдачу выдавали уликами"),
}


async def save(sql, chat, day):
    await sql(SAVE, (chat, day, *life.chapter(day)))


async def evening(sql, chat):
    await save(sql, chat, datetime.now(life.KYIV).date())


async def events(sql, chat, start, end, quotes):
    params = (chat, start, end)
    facts, motifs = [], []
    if enabled("PLAYER"):
        wallet = await sql(WALLET, params)
        if (1,) in wallet:
            facts.append("Раскрыли дело дня.")
            motifs.append("case")
        if (-1,) in wallet:
            facts.append("Потратил жетон на Пикселя.")
            motifs.insert(0, "pet")
        if enabled("RAIDS") or enabled("ECONOMY"):
            shifts = await sql(SHIFTS, params)
            damage = sum(hit for _, hit in shifts)
            if damage and enabled("RAIDS"):
                facts.append(f"Нанёс боссу {damage} урона.")
                motifs.insert(0, "raid")
            if enabled("ECONOMY") and any(bought for bought, _ in shifts):
                facts.append("Купил снаряжение.")
                motifs.append("shop")
    if quotes and enabled("FLASHBACKS"):
        theme = await sql(THEME, params)
        if theme:
            motif, author = theme[0]
            if not (social.active(chat) and social.mode() == "inject"
                    and await sql(social.PAUSE, (chat, author))):
                motifs.insert(0, motif)
    return facts, motifs


async def diary(sql, chat, now, arg, quotes):
    today = now.astimezone(life.KYIV).date()
    if arg == "archive":
        rows = await sql(INDEX, (chat,))
        return ("📚 Последние страницы · /diary ГГГГ-ММ-ДД\n" +
                ("\n".join(f"{day} · {role}" for day, role in rows) or "Архив пока пуст. Открой /diary."))
    if arg in tuple("01234567"):
        day = today - timedelta(days=int(arg))
    else:
        try:
            day = date.fromisoformat(arg)
            if day.isoformat() != arg or day > today:
                raise ValueError
        except ValueError:
            return "Вчера — /diary, сегодня с 18:00 — /diary 0, от 1 до 7 дней назад — /diary 1–7. Архив — /diary archive."
    if day == today and now.astimezone(life.KYIV).hour < 18:
        return "Сегодняшняя страница откроется в 18:00 по Киеву. Вчерашняя — /diary."
    if (today - day).days <= 7:
        await save(sql, chat, day)
    page = await sql(PAGE, (chat, day))
    if not page:
        return "За эту дату страницы нет. Список — /diary archive."
    end = day + timedelta(days=1)
    activity = await sql(life.ACTIVITY, (chat, day, end))
    state = life.Life(today, {d: (count, searches) for d, count, searches in activity})
    facts, motifs = await events(sql, chat, day, end, quotes)
    return state.diary((today-day).days, page[0], facts, MOTIFS[motifs[0]][0] if motifs else "")


async def dream(sql, chat, now, quotes):
    today = now.astimezone(life.KYIV).date()
    end = life.monday(today)
    start = end - timedelta(days=7)
    rows = await sql(life.ACTIVITY, (chat, start, end))
    state = life.Life(today, {d: (count, searches) for d, count, searches in rows})
    _, motifs = await events(sql, chat, start, end, quotes)
    scenes = [MOTIFS[key][1] for key in motifs[:2]]
    if motifs[:2] == ["pet", "case"]:
        scenes = ["Пиксель вёл дело о пропаже жетона. Всю ночь мы искали свидетелей, "
                  "а утром он попросил ещё один жетон для следственного эксперимента"]
    elif motifs[:2] == ["raid", "pet"]:
        scenes = ["босс попросил у Пикселя урок самообороны. Первое занятие стоило один жетон. "
                  "Второе отменили, потому что Пиксель уснул на боссе"]
    elif motifs[:2] == ["game", "pet"]:
        scenes = ["Пиксель взял мид и замьютил всю команду. На сороковой минуте "
                  "мы узнали, что он просто спал на кнопке микрофона"]
    return state.dream(scenes)
