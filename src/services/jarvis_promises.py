"""A read-only group view over Memory v2, never over private chats."""
import html
import os

from config.settings import Settings
from services.memory_v2 import MEMBERS

PAGE_SIZE = 6


def available(chat_id):
    return (chat_id is not None and chat_id == Settings.CHAT_IDS["main"]
            and os.getenv("JARVIS_MEMORY_V2", "shadow").strip().lower() == "inject")


# Memory references messages.id, while t.me links require messages.message_id.
# Prefer evidence from the speaker. Never substitute another chat's message.
VISIBLE = """
SELECT i.id, i.subject_user_id, i.text, evidence.message_id, evidence.timestamp
FROM memory_items i
JOIN LATERAL (
    SELECT m.message_id, m.timestamp FROM messages m
    WHERE m.chat_id=i.chat_id AND m.id=ANY(i.source_message_ids)
      AND m.user_id=ANY(i.source_author_ids) AND m.user_id<>0
      AND (i.subject_user_id IS NULL OR m.user_id=i.subject_user_id)
      AND m.message_id>0 AND NULLIF(btrim(m.message_text),'') IS NOT NULL
    ORDER BY m.id DESC LIMIT 1
) evidence ON true
WHERE i.chat_id=%s AND i.kind='open_loop' AND i.status='active'
  AND NOT i.sensitive AND i.claim_type IN ('self','group','admin')
  AND (i.subject_user_id IS NOT NULL OR i.claim_type='group')
  AND (i.expires_at IS NULL OR i.expires_at>now())
"""
OPEN = VISIBLE + """
ORDER BY i.last_seen_at DESC, i.id DESC LIMIT %s OFFSET %s
"""


async def render(sql, chat_id, page):
    rows = await sql(OPEN, (chat_id, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE))
    if not rows:
        if page > 1:
            return "На этой странице ничего нет. Вернись к /promises."
        return "Открытых договорённостей с источниками пока нет. Я разбираю сообщения партиями."
    lines = ["<b>🤝 На чём договорились</b>", "Планы, обещания и споры · по последнему разбору"]
    for number, uid, text, mid, stamp in rows[:PAGE_SIZE]:
        name = MEMBERS[uid][0] if uid in MEMBERS else "Вместе"
        link = f"https://t.me/c/{str(chat_id)[4:]}/{mid}"
        lines.append(f"\n<b>#{number} · {name}</b>\n{html.escape(text[:300])}\n"
                     f'<a href="{link}">Источник · {stamp:%d.%m}</a>')
    if len(rows) > PAGE_SIZE:
        lines.append(f"\nДальше — <code>/promises {page+1}</code>")
    return "\n".join(lines)
