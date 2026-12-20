"""Opt-in games for the three members of the main group."""
import html
import secrets
from datetime import date

from services import jarvis_promises, jarvis_timing
from services.memory_v2 import MEMBERS

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jarvis_registry (
        chat_id bigint, item integer, author bigint NOT NULL, source bigint NOT NULL,
        state text NOT NULL DEFAULT 'open', due date, PRIMARY KEY(chat_id,item))""",
    """CREATE TABLE IF NOT EXISTS jarvis_decks (
        chat_id bigint, day date, tasks text[] NOT NULL, PRIMARY KEY(chat_id,day))""",
    """CREATE TABLE IF NOT EXISTS jarvis_missions (
        chat_id bigint, day date, uid bigint, task text NOT NULL, skipped boolean DEFAULT false,
        PRIMARY KEY(chat_id,day, uid))""",
    """CREATE TABLE IF NOT EXISTS jarvis_verdicts (
        chat_id bigint, day date, uid bigint, voter bigint, yes boolean NOT NULL,
        PRIMARY KEY(chat_id,day, uid, voter), CHECK(uid<>voter),
        FOREIGN KEY(chat_id,day, uid) REFERENCES jarvis_missions(chat_id,day, uid))""",
)
# Recheck visibility and the original author on every display and action.
EVIDENCE = jarvis_promises.VISIBLE + " AND i.claim_type='self' AND i.subject_user_id IS NOT NULL"
LIST = f"""SELECT e.id,e.subject_user_id,e.text,e.message_id,r.state,r.due
    FROM ({EVIDENCE}) e JOIN jarvis_registry r ON r.item=e.id AND r.author=e.subject_user_id
    AND r.source=e.message_id WHERE r.chat_id=%s
    ORDER BY (r.state='done'),e.id DESC LIMIT 6 OFFSET %s"""
LABEL = {"open": "на контроле", "dispute": "оспорено", "done": "дело закрыто"}
HELP = ("📒 Реестр пиздежа\nИз /promises выбери своё безобидное обещание. "
        "Например, /registry add 42.\nАвтор — /registry due 42 2027-01-31, "
        "/registry done 42 или /registry hide 42. Друг — /registry dispute 42.")


async def registry(sql, chat, uid, args, today):
    if not args or (len(args) == 1 and args[0].isascii() and args[0].isdigit() and len(args[0]) <= 5):
        page = max(1, int(args[0])) if args else 1
        rows = await sql(LIST, (chat, chat, (page-1)*5))
        lines = [HELP]
        for num, author, text, mid, state, due in rows[:5]:
            deadline = f" · до {due:%d.%m.%Y}" if due else ""
            link = f"https://t.me/c/{str(chat)[4:]}/{mid}"
            lines.append(f'<a href="{link}">#{num} · {MEMBERS[author][0]}</a> · {LABEL[state]}{deadline}\n'
                         + html.escape(text[:300]))
        if len(rows) > 5:
            lines.append(f"/registry {page+1}")
        return "\n\n".join(lines)
    action = args[0]
    if (action not in {"add", "dispute", "done", "hide", "due"} or len(args) != (3 if action == "due" else 2)
            or not args[1].isascii() or not args[1].isdigit() or len(args[1]) > 9):
        return HELP
    item = int(args[1])
    if action == "hide":
        result = await sql("DELETE FROM jarvis_registry WHERE chat_id=%s AND item=%s AND author=%s RETURNING item",
                           (chat, item, uid))
        return "Убрал из игры. Память не менял." if result else "Своей записи с таким номером нет."
    if action == "add":
        rows = await sql(EVIDENCE + " AND i.id=%s AND i.subject_user_id=%s", (chat, item, uid))
        if not rows or jarvis_timing.hold_reason([rows[0][2]]):
            return "Нужно своё открытое обещание с источником из /promises без чувствительных тем."
        result = await sql("""INSERT INTO jarvis_registry(chat_id,item, author,source)
            VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING item""", (chat, item, uid, rows[0][3]))
        return "Записал. Отпираться теперь придётся со ссылкой 😈" if result else "Уже в реестре."
    if action == "due":
        try:
            due = date.fromisoformat(args[2])
            if due < today:
                raise ValueError
        except ValueError:
            return "Нужна сегодняшняя или будущая дата в формате ГГГГ-ММ-ДД."
        change, params = "due=%s", (due,)
    else:
        change, params = "state=%s", (action,)
    permission = "r.author<>%s AND r.state='open'" if action == "dispute" else "r.author=%s"
    result = await sql(f"""UPDATE jarvis_registry r SET {change} FROM ({EVIDENCE}) e
        WHERE r.chat_id=%s AND r.item=%s AND r.item=e.id AND r.author=e.subject_user_id
        AND r.source=e.message_id AND r.state<>'done' AND {permission} RETURNING r.item""",
                       (*params, chat, chat, item, uid))
    return f"Обновил #{item} в /registry." if result else "Проверь автора и статус записи в /registry."


TASKS = (
    "Добейся, чтобы кто-нибудь написал «гениально», не прося повторить слово.",
    "Уговори двоих выбрать название вашей воображаемой группы.",
    "Вплети в разговор «по документам я голубь» и получи вопрос.",
    "Заставь кого-нибудь прислать мем про работу, не упоминая мемы.",
    "Добейся, чтобы друг сам предложил вызвать Джарвиса.",
    "Придумай должность Пикселю. Пусть друг предложит зарплату.",
    "Собери два разных ответа на вопрос, что брать на необитаемый остров.",
    "Получи от друга оценку от 1 до 10 за максимально бесполезную идею.",
    "Начни серьёзное обсуждение того, у кого из вас длиннее отпуск на Марсе.",
)
ROSTER = """SELECT uid, task FROM jarvis_missions WHERE chat_id=%s AND day=%s AND NOT skipped ORDER BY uid"""
INTRO = ("🕵️ Секретки для троих. До 18:00 по Киеву каждый берёт /mission join в личке у бота. "
         "Пропустить — /mission skip там же до 18:00. Вечером /mission в группе раскроет задания "
         "только при участии всех троих. Два голоса друзей за успех дают титул «Агент дня».")


async def secret(sql, chat, uid, args, now):
    if args == ["skip"]:
        await sql("UPDATE jarvis_missions SET skipped=true WHERE chat_id=%s AND day=%s AND uid=%s",
                  (chat, now.date(), uid))
        return "Сегодня ты вне игры. Твоё задание не раскрою."
    if args != ["join"]:
        return INTRO
    # First join fixes a shuffled deck. Concurrent joins use the winning deck too.
    deck = secrets.SystemRandom().sample(TASKS, len(MEMBERS))
    slot = sorted(MEMBERS).index(uid) + 1
    rows = await sql("""WITH deck AS (
        INSERT INTO jarvis_decks AS d(chat_id,day, tasks) VALUES (%s,%s,%s)
        ON CONFLICT(chat_id,day) DO UPDATE SET tasks=d.tasks RETURNING chat_id,day, tasks)
        INSERT INTO jarvis_missions(chat_id,day, uid, task)
        SELECT chat_id,day, %s,tasks[%s] FROM deck
        ON CONFLICT(chat_id,day, uid) DO UPDATE SET skipped=false RETURNING task""",
                     (chat, now.date(), deck, uid, slot))
    return f"🤫 {rows[0][0]}\n\n{INTRO}"


async def reveal(sql, chat, now):
    day = now.date()
    roster = await sql(ROSTER, (chat, day))
    if now.hour >= 18 and {uid for uid, _ in roster} != set(MEMBERS):
        return "Сегодня тройка не собралась. Секреты остаются при вас. Следующий раунд завтра.", []
    if now.hour < 18:
        return f"{INTRO}\nВ игре {len(roster)}/3.", []
    votes = await sql("SELECT uid, voter, yes FROM jarvis_verdicts WHERE chat_id=%s AND day=%s", (chat, day))
    lines = ["🎭 Вскрываем карты! Оцени задания друзей до полуночи по Киеву. Голос можно изменить."]
    buttons = []
    for uid, task in roster:
        name = MEMBERS[uid][0]
        marks = [yes for target, voter, yes in votes if target == uid and voter in MEMBERS]
        result = (f"голосов {len(marks)}/2" if len(marks) < 2 else
                  "🏆 Агент дня" if all(marks) else "🤝 ничья" if any(marks) else "🫠 спалился")
        lines.append(f"{name} · {result}\n{task}")
        buttons.append((name, f"jvote:{day}:{uid}"))
    return "\n\n".join(lines), buttons


async def vote(sql, chat, day, uid, voter, yes):
    if uid not in MEMBERS or voter not in MEMBERS or uid == voter:
        return False
    return bool(await sql(f"""INSERT INTO jarvis_verdicts(chat_id,day, uid, voter, yes)
        SELECT %s,%s,%s,%s,%s WHERE (SELECT count(*) FROM ({ROSTER}) r WHERE uid=ANY(%s))=3
        ON CONFLICT(chat_id,day, uid, voter) DO UPDATE SET yes=excluded.yes RETURNING uid""",
                          (chat, day, uid, voter, yes, chat, day, list(MEMBERS))))
