"""Group style study. Keep only references to eligible messages, never prompt data."""
from collections import defaultdict
from datetime import timezone
import os
import re
from statistics import median

from config.settings import Settings
from services import jarvis_ballot, jarvis_ratings
from services.social_decision import SocialDecisionService

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jarvis_style_members (
        chat_id bigint, user_id bigint, since timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(chat_id,user_id))""",
    "ALTER TABLE jarvis_style_members ADD COLUMN IF NOT EXISTS group_enabled boolean NOT NULL DEFAULT false",
    jarvis_ballot.SCHEMA,
    """CREATE TABLE IF NOT EXISTS jarvis_style_samples (
        chat_id bigint, user_id bigint, message_id bigint, sent timestamptz NOT NULL,
        PRIMARY KEY(chat_id,message_id),
        FOREIGN KEY(chat_id,user_id) REFERENCES jarvis_style_members ON DELETE CASCADE)""",
    jarvis_ratings.SCHEMA,
)
JOIN = """INSERT INTO jarvis_style_members(chat_id,user_id)
    SELECT %s,%s WHERE NOT EXISTS (SELECT 1 FROM jarvis_social_prefs
        WHERE chat_id=%s AND user_id=%s AND disabled)
    ON CONFLICT DO NOTHING"""
LEAVE = "DELETE FROM jarvis_style_members WHERE chat_id=%s AND user_id=%s"
MEMBER = "SELECT group_enabled FROM jarvis_style_members WHERE chat_id=%s AND user_id=%s"
ADD = """INSERT INTO jarvis_style_samples
    SELECT c.chat_id,c.user_id,%s,%s FROM jarvis_style_members c
    WHERE c.chat_id=%s AND c.user_id=%s AND c.since<=%s
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
          WHERE p.chat_id=c.chat_id AND p.user_id=c.user_id AND p.disabled)
    ON CONFLICT DO NOTHING"""
READ = """SELECT s.user_id,s.sent,m.message_text,s.message_id,m.reply_to_message_id FROM jarvis_style_samples s
    JOIN messages m USING(chat_id,user_id,message_id)
    WHERE s.chat_id=%s AND s.sent>now()-interval '30 days' AND s.sent<=now()
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
          WHERE p.chat_id=s.chat_id AND p.user_id=s.user_id AND p.disabled)
    ORDER BY s.sent DESC,s.message_id DESC LIMIT 3000"""
PRUNE = "DELETE FROM jarvis_style_samples WHERE sent<=now()-interval '30 days'"
WORDS = re.compile("[а-яёіїєґa-z]+")
COMMON = set("это что где как или нет уже ещё еще там тут вот так был была будет если когда "
             "только просто меня тебя этот тоже надо есть все всё вообще почему".split())


def active(chat):
    from services import jarvis_personality as social
    return (os.getenv("JARVIS_STYLE") == "shadow" and chat == Settings.CHAT_IDS["main"]
            and social.active(chat))


def usable(text):
    return (bool(text) and len(text) <= 180 and not SocialDecisionService.quiet(text)
            and not re.search(r"[\d\n/@#:\[\]]|\w\.\w", text))


async def observe(sql, message):
    chat = message.chat.id
    actor = message.from_user
    if (not active(chat) or not actor or actor.is_bot or actor.id <= 0
            or message.sender_chat or message.forward_origin or message.via_bot
            or message.has_protected_content or message.quote or message.entities
            or not usable(message.text)):
        return
    await sql(ADD, (message.message_id, message.date, chat, actor.id, message.date))


def analyze(rows):
    lengths = []
    mixed = 0
    evidence = defaultdict(lambda: (set(), set()))
    for uid, sent, text, *_ in rows:
        if uid <= 0 or not usable(text):
            continue
        words = WORDS.findall(text.casefold())
        if not words:
            continue
        lengths.append(len(words))
        mixed += int(any(w.isascii() for w in words) and any(not w.isascii() for w in words))
        day = sent.astimezone(timezone.utc).date()
        for size in (1, 2, 3):
            for start in range(len(words) - size + 1):
                part = words[start:start + size]
                if not any(len(w) >= 3 and w not in COMMON for w in part):
                    continue
                users, days = evidence[" ".join(part)]
                users.add(uid)
                days.add(day)
    shared = [(phrase, len(users), len(days)) for phrase, (users, days) in evidence.items()
              if len(users) >= 2 and len(days) >= 2]
    shared.sort(key=lambda item: (-item[1], -item[2], -len(item[0].split()), item[0]))
    return len(lengths), median(lengths) if lengths else 0, mixed, shared


def report(result):
    count, typical, mixed, shared = result
    lines = [f"Стиль · до 30 дней · реплик {count} · медиана {typical:g} слов",
             f"Смешение языков — {mixed}. Кандидатов — {len(shared)}."]
    for phrase, users, days in shared[:8]:
        lines.append(f"«{phrase}» · авторов {users} · дней {days}")
    return "\n".join(lines)
