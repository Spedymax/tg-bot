"""Games use approved messages only. The legend title is a separate opt-in."""
import random
import re
from datetime import datetime, time, timedelta, timezone

from services.jarvis_life import KYIV

# Telegram can supply an old original in a reply even when the bot was absent.
# Keep just a reference, never replay historical messages into AI memory.
# A namespaced fingerprint cannot join regular games even after a history import.
ANNIVERSARY_SCHEMA = """ALTER TABLE jarvis_quotes
    ADD COLUMN IF NOT EXISTS archive_date date"""
ARCHIVE_ONLY = """INSERT INTO jarvis_quotes(chat_id,message_id,user_id,fingerprint,archive_date)
    SELECT %s,%s,%s,'archive:' || md5(%s),%s WHERE NOT EXISTS (
        SELECT 1 FROM messages WHERE chat_id=%s AND message_id=%s)
    ON CONFLICT(chat_id,message_id) DO UPDATE SET
        fingerprint=excluded.fingerprint, archive_date=excluded.archive_date
    WHERE jarvis_quotes.user_id=excluded.user_id AND jarvis_quotes.archive_date IS NOT NULL
    RETURNING message_id"""
ON_THIS_DAY = """SELECT q.message_id,q.user_id,q.fingerprint
    FROM jarvis_quotes q LEFT JOIN messages m USING(chat_id,message_id)
    WHERE q.chat_id=%s AND (
      (q.archive_date IS NULL AND m.user_id=q.user_id AND md5(m.message_text)=q.fingerprint
       AND m.timestamp >= %s AND m.timestamp < %s)
      OR (q.archive_date=%s AND m.message_id IS NULL))
    ORDER BY q.message_id DESC LIMIT 20"""


def anniversary(date):
    today = date.astimezone(KYIV).date()
    if (today.month, today.day) == (2, 29):
        return None
    return today.replace(year=today.year - 1)


def anniversary_params(chat, day):
    # messages.timestamp is a UTC timestamp without time zone in production.
    def midnight(d):
        local = datetime.combine(d, time.min, tzinfo=KYIV)
        return local.astimezone(timezone.utc).replace(tzinfo=None)
    return chat, midnight(day), midnight(day + timedelta(days=1)), day


TITLE = "ALTER TABLE jarvis_quotes ADD COLUMN IF NOT EXISTS legend text"
NAME = """UPDATE jarvis_quotes q SET legend=%s FROM messages m
    WHERE q.chat_id=%s AND q.message_id=%s AND q.user_id=%s
      AND (m.chat_id,m.message_id,m.user_id)=(q.chat_id,q.message_id,q.user_id)
      AND m.message_text=%s AND md5(m.message_text)=q.fingerprint RETURNING q.message_id"""
INDEX = """SELECT q.message_id,q.legend FROM jarvis_quotes q
    JOIN messages m USING(chat_id,message_id,user_id)
    WHERE q.chat_id=%s AND q.legend IS NOT NULL AND md5(m.message_text)=q.fingerprint
      AND (%s::bigint IS NULL OR q.message_id=%s)
    ORDER BY q.message_id DESC LIMIT 10"""


def continuation(rows):
    by_start = {}
    choices = []
    for row in rows:
        words = row[3].split()
        if len(words) < 5:
            continue
        split = (len(words) + 1) // 2
        start, end = " ".join(words[:split]), " ".join(words[split:])
        key = re.sub(r"[\W_]+", " ", end.casefold()).strip()
        if not key or len(end.encode("utf-16-le")) > 200:
            continue
        by_start.setdefault(start.casefold(), set()).add(key)
        choices.append((row, start, end, key))
    usable = [c for c in choices if len(by_start[c[1].casefold()]) == 1]
    if len({c[3] for c in usable}) < 2:
        return None
    fresh = [c for c in usable if c[0][4] is None]
    target = random.choice(fresh) if fresh else min(usable, key=lambda c: c[0][4])
    others = {c[3]: c for c in usable if c[3] != target[3]}
    options = [target, *random.sample(list(others.values()), min(3, len(others)))]
    random.shuffle(options)
    return target[1], [c[2] for c in options], options.index(target), [c[0] for c in options]


async def validate(sql, chat, rows, index):
    # Recheck the distractors as well as the correct answer in a single statement.
    values = ",".join(["(%s::bigint,md5(%s))"] * len(rows))
    params = [v for row in rows for v in (row[0], row[3])]
    return await sql(f"""WITH valid AS (
        SELECT q.message_id FROM jarvis_quotes q JOIN messages m USING(chat_id,message_id,user_id)
        JOIN (VALUES {values}) AS requested(mid,fp)
          ON q.message_id=requested.mid AND q.fingerprint=requested.fp
        WHERE q.chat_id=%s AND md5(m.message_text)=q.fingerprint)
        UPDATE jarvis_quotes SET last_quiz=now() WHERE chat_id=%s AND message_id=%s
        AND (SELECT count(DISTINCT message_id) FROM valid)=%s RETURNING message_id""",
        (*params, chat, chat, rows[index][0], len(rows)))


DEFINITION = "ALTER TABLE jarvis_quotes ADD COLUMN IF NOT EXISTS definition text"
DEFINE = """UPDATE jarvis_quotes q SET definition=%s FROM messages m
    WHERE q.chat_id=%s AND q.message_id=%s AND q.user_id=%s AND q.legend IS NOT NULL
      AND (m.chat_id,m.message_id,m.user_id)=(q.chat_id,q.message_id,q.user_id)
      AND m.message_text=%s AND md5(m.message_text)=q.fingerprint RETURNING q.message_id"""
DICTIONARY = """SELECT q.message_id,q.legend,q.definition FROM jarvis_quotes q
    JOIN messages m USING(chat_id,message_id,user_id)
    WHERE q.chat_id=%s AND q.legend IS NOT NULL AND q.definition IS NOT NULL
      AND md5(m.message_text)=q.fingerprint AND strpos(lower(q.legend),lower(%s))>0
    ORDER BY q.message_id DESC LIMIT 10"""
ICEBERG = """WITH levels AS (
    SELECT q.message_id,q.legend,CASE
        WHEN m.timestamp <= now()-interval '90 days' THEN 2
        WHEN m.timestamp <= now()-interval '7 days' THEN 1 ELSE 0 END AS depth
    FROM jarvis_quotes q JOIN messages m USING(chat_id,message_id,user_id)
    WHERE q.chat_id=%s AND q.legend IS NOT NULL AND md5(m.message_text)=q.fingerprint
), ranked AS (
    SELECT *,row_number() OVER (PARTITION BY depth ORDER BY message_id DESC) AS position
    FROM levels)
    SELECT message_id,legend,depth FROM ranked WHERE position<=5 ORDER BY depth,position"""


def iceberg(rows):
    lines = ["🧊 Айсберг чата"]
    for level, label in enumerate(("☀️ На поверхности · до недели", "🌊 Под водой · от недели",
                                   "🦑 На дне · от 90 дней")):
        titles = [f"{mid} · {title}" for mid, title, depth in rows if depth == level]
        if titles:
            lines.extend(["", label, *titles])
    lines.append("\n/origin номер — оригинал" if rows else "Добавь первую легенду через /lore.")
    return "\n".join(lines)


def dictionary(rows):
    lines = ["📖 Словарь чата"]
    lines.extend(f"{mid} · {term} — {meaning}" for mid, term, meaning in rows)
    if not rows:
        lines.append("Совпадений нет. Ответь /define Значение на оригинал своей легенды из /lore.")
    lines.append("/dict слово — поиск по названию · /origin номер — оригинал")
    return "\n".join(lines)


def callback(text, rows):
    """Match a unique multiword legend title, even when the quote used other words."""
    def tokens(value):
        return re.findall(r"[а-яёa-z0-9]+", value.casefold().replace("ё", "е"))

    words = tokens(text)
    matches = []
    for row in rows:
        title = tokens(row[5] or "")
        if len(set(title)) < 2 or sum(map(len, title)) < 9:
            continue
        if any(words[i:i + len(title)] == title for i in range(len(words) - len(title) + 1)):
            matches.append(row)
    return matches[0] if len(matches) == 1 else None
