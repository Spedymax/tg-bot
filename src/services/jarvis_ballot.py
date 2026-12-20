"""Private, hand-written style comparisons. No chat text or model calls."""
import secrets

# Keep a published set immutable. Bump EDITION for new scenes.
EDITION = 1
SCENES = (
    ("купил робот-пылесос, он съел гарантию",
     "концы в мешок", "Первое правило бытовой техники — уничтожить улики до приезда мастера."),
    ("пинг упал, а мы всё равно проиграли",
     "теперь виноваты вы", "Соболезную. Вы только что потеряли последнее технически обоснованное алиби."),
    ("доставка приехала раньше, чем я заказал",
     "курьер просто с завтрашней смены", "Уточни у курьера, что ты завтра закажешь. Хоть разморозить успеешь."),
    ("созвон на пять минут идёт второй час",
     "пятая минута на согласовании", "Пять минут уже прошли. Сейчас обсуждают, как это получилось и кто ответственный."),
    ("у Пикселя второй день выходной",
     "дайте контакты его профсоюза", "Я заглянул в его трудовой договор. Там из обязанностей только иногда моргать."),
    ("взяли троих саппортов и никто не лечит",
     "они оказывают моральную поддержку", "Они взяли тариф с психологической поддержкой. Хилки там отдельной подпиской."),
)
SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_style_ballots (
    chat_id bigint, user_id bigint, edition int, token text NOT NULL, layout text NOT NULL,
    votes text NOT NULL DEFAULT '', PRIMARY KEY(chat_id,user_id,edition),
    FOREIGN KEY(chat_id,user_id) REFERENCES jarvis_style_members ON DELETE CASCADE)"""
OPEN = """INSERT INTO jarvis_style_ballots AS b(chat_id,user_id,edition,token,layout)
    SELECT chat_id,user_id,%s,%s,%s FROM jarvis_style_members WHERE chat_id=%s AND user_id=%s
    ON CONFLICT(chat_id,user_id,edition) DO UPDATE SET token=b.token RETURNING token,layout,votes"""
CAST = """UPDATE jarvis_style_ballots SET votes=votes||%s
    WHERE chat_id=%s AND user_id=%s AND edition=%s AND token=%s AND length(votes)=%s
    RETURNING token,layout,votes"""
RESULTS = """SELECT layout,votes FROM jarvis_style_ballots WHERE chat_id=%s AND edition=%s
    AND length(votes)=%s"""


async def open_card(sql, chat, user):
    layout = list("12" * (len(SCENES)//2))
    secrets.SystemRandom().shuffle(layout)
    return await sql(OPEN, (EDITION, secrets.token_hex(8), "".join(layout), chat, user))


async def cast(sql, chat, user, data):
    parts = data.split(":")
    if len(parts) != 4 or parts[0] != "jstyle" or parts[3] not in ("0", "1", "2"):
        return []
    _, token, index, choice = parts
    if index not in map(str, range(len(SCENES))):
        return []
    return await sql(CAST, (choice, chat, user, EDITION, token, int(index)))


def card(row):
    token, layout, votes = row
    i = len(votes)
    if i == len(SCENES):
        return "Готово! Все шесть оценок сохранены. Настройки Джарвиса не менялись.", None
    scene, short, long = SCENES[i]
    first, second = (short, long) if layout[i] == "1" else (long, short)
    return (f"Как бы Джарвис ответил у нас? {i+1}/{len(SCENES)} · вымышленная сцена\n\n"
            f"💬 {scene}\n\n1 · {first}\n\n2 · {second}", f"jstyle:{token}:{i}")


def report(rows):
    if len(rows) < 2:
        return f"Сравнение в личке · заполнено анкет {len(rows)}. Для сводки нужны хотя бы две."
    short = long = neither = 0
    for layout, votes in rows:
        for index, choice in zip(layout, votes):
            if choice == "0":
                neither += 1
            elif choice == index:
                short += 1
            else:
                long += 1
    return (f"Ручные примеры · анкет {len(rows)}. Короткий — {short}, развёрнутый — {long}, "
            f"оба мимо — {neither}. Это предпочтения, качество модели здесь не измеряется.")
