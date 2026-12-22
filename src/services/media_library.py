"""Stickers and GIFs Jarvis can send back.

The library is whatever the chat itself has posted: a Telegram file_id can be resent by the bot
that received it, so nothing is downloaded or searched for. The persona gets a short numbered menu
and answers with a marker like «[стикер 12]», which is cut out of the text before sending.
"""
from __future__ import annotations

import logging
import os
import random
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

MENU_SIZE = 15
MENU_TEXT_CHARS = 110
RECENT_SKIP = 10                    # the last N sent items stay off the menu
COOLDOWN = timedelta(minutes=20)    # a direct request ignores it

CREATE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS media_library ("
    " id SERIAL PRIMARY KEY,"
    " chat_id BIGINT NOT NULL,"
    " file_unique_id TEXT NOT NULL,"
    " file_id TEXT NOT NULL,"
    " kind TEXT NOT NULL,"
    " text TEXT NOT NULL,"
    " last_sent_at TIMESTAMPTZ,"
    " UNIQUE (chat_id, file_unique_id))"
)
REMEMBER_SQL = (
    "INSERT INTO media_library (chat_id, file_unique_id, file_id, kind, text) VALUES (%s, %s, %s, %s, %s) "
    "ON CONFLICT (chat_id, file_unique_id) DO UPDATE SET file_id = EXCLUDED.file_id"
)

_LABELS = {"sticker": "стикер", "gif": "гифка"}
# The id is optional so that a marker without one is still cut out and never reaches the chat.
_MARKER = re.compile(r"\[\s*(?:стикер(?:а|у|ом|е|ы|ов)?|гифк(?:а|у|и|ой|е)|гифок|гиф|gif|sticker)(?![а-яёa-z])"
                     r"\s*[№#:]?\s*(\d+)?[^\]\n]*\]", re.I)
_ONLY_PUNCTUATION = re.compile(r"[\s«»\"'`.,:;!…*()\-–—]*")
_NOUN = r"(?:гифк[а-яё]+|гифок|гифон[а-яё]+|гиф|gif|стикер[а-яё]*|стик)(?![а-яёa-z])"
_VERB = (r"(?<![а-яё])(?<!не )(?<!хватит )"
         r"(?:скинь|кинь|закинь|кидай|скидывай|пришли|отправь|ответь|дай|давай|покажи|шли)(?:те|ка|-ка)?(?![а-яё])")
_ASKED = re.compile(rf"{_VERB}(?:\s+[^\s.,!?]+){{0,3}}?\s+{_NOUN}|(?<![а-яё]){_NOUN}\s+(?:мне\s+|нам\s+)?{_VERB}", re.I)
_INTRO = re.compile(
    r"^(?:на\s+(?:этой\s+|этом\s+)?(?:гифке|стикере|видео)\s+(?:изображ[её]н[аоы]?\s+)?|это\s+)", re.I)


def enabled() -> bool:
    return os.getenv("JARVIS_MEDIA_REPLIES", "true").lower() not in ("0", "false", "off", "no")


def split_marker(reply: str | None) -> tuple[str, int | None]:
    """«ну ты дал [гифка 7]» → («ну ты дал», 7)."""
    reply = reply or ""
    if not _MARKER.search(reply):
        return reply.strip(), None
    ids = [int(m.group(1)) for m in _MARKER.finditer(reply) if m.group(1)]
    text = re.sub(r"[ \t]{2,}", " ", _MARKER.sub("", reply)).strip()
    if _ONLY_PUNCTUATION.fullmatch(text):  # the quotes or full stop that stood around the marker
        text = ""
    return text, ids[0] if ids else None


def asked_for_media(own_text: str) -> bool:
    """`own_text` is only what the person typed, without quotes or media descriptions."""
    return bool(_ASKED.search(own_text))


def on_menu(menu: str, item_id: int) -> bool:
    return bool(re.search(rf"^(?:стикер|гифка) {item_id}: ", menu, re.M))


def label(kind: str, item_id: int, text: str) -> str:
    """How a sent item looks in history: the same shape as the marker."""
    return f"[{_LABELS[kind]} {item_id}: {_short(text)}]"


def _short(text: str) -> str:
    text = _INTRO.sub("", " ".join(text.split())).replace("[", "(").replace("]", ")")
    return text if len(text) <= MENU_TEXT_CHARS else text[:MENU_TEXT_CHARS].rsplit(" ", 1)[0] + "…"


def build_menu(rows, own_text: str, now: datetime) -> str:
    """`rows`: (id, kind, text, last_sent_at). Returns the prompt block, or "" when it is not the time."""
    asked = asked_for_media(own_text)
    sent = sorted((r for r in rows if r[3]), key=lambda r: r[3], reverse=True)
    if sent and not asked and now - sent[0][3] < COOLDOWN:
        return ""
    recent = {r[0] for r in sent[:RECENT_SKIP]}
    pool = [r for r in rows if r[0] not in recent] or list(rows)
    if not pool:
        return ""
    picked = random.sample(pool, min(MENU_SIZE, len(pool)))
    when = ("Тебя просят прислать стикер или гифку: выбери самое подходящее."
            if asked else
            "Друзья тут постоянно так отвечают. Слив, победа, наезд, кринж, спор: если в списке есть картинка "
            "в тему, кидай её, часто она смешнее текста. Нет подходящей — просто ответь. "
            "Вопрос по делу или человеку плохо — без картинок.")
    return ("(Можешь отправить стикер или гифку из списка: напиши «[стикер N]» или «[гифка N]» с номером, "
            f"вместо текста или после короткой фразы. {when} Не больше одной, сам список не упоминай.\n"
            + "\n".join(f"{_LABELS[kind]} {item_id}: {_short(text)}" for item_id, kind, text, _ in picked) + ")")


class MediaLibrary:
    def __init__(self, db):
        self.db = db

    async def ensure_table(self) -> None:
        await self.db.execute_query(CREATE_TABLE_SQL)

    async def remember(self, message, text: str) -> None:
        """Keep a sticker or GIF someone posted, once its description is known."""
        media = getattr(message, "sticker", None) or getattr(message, "animation", None)
        if media is None or not text:
            return
        kind = "sticker" if getattr(message, "sticker", None) else "gif"
        await self.db.execute_query(
            REMEMBER_SQL, (message.chat.id, media.file_unique_id, media.file_id, kind, text))

    async def menu(self, chat_id: int, own_text: str) -> str:
        rows = await self.db.execute_query(
            "SELECT id, kind, text, last_sent_at FROM media_library WHERE chat_id = %s", (chat_id,))
        return build_menu(rows, own_text, datetime.now(timezone.utc)) if rows else ""

    async def get(self, chat_id: int, item_id: int):
        """(kind, file_id, text) or None. Scoped to the chat, so nothing leaks between chats."""
        rows = await self.db.execute_query(
            "SELECT kind, file_id, text FROM media_library WHERE chat_id = %s AND id = %s", (chat_id, item_id))
        return rows[0] if rows else None

    async def mark_sent(self, item_id: int) -> None:
        await self.db.execute_query("UPDATE media_library SET last_sent_at = NOW() WHERE id = %s", (item_id,))
