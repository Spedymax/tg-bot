"""Conservative vetoes for optional posts only. Input is newest first."""
from asyncio import sleep
import re

from services import jarvis_personality as social
from services.social_decision import SocialDecisionService

FLASH_WAIT = 8
REACTION_WAIT = 3
SERIOUS = re.compile(
    r"\b(?:без (?:рофл\w*|шуток|прикол\w*)|не до (?:смеха|рофл\w*)|"
    r"если честно мне (?:тяжело|страшно)|нужна помощь|не смешно|не надо шутить)\b", re.I)
UNFINISHED = re.compile(
    r"(?:[,:\-–—…]|\.\.+|\b(?:короче(?: там)?|потому что|дело в том что|"
    r"(?:ща|щас|сейчас|я) (?:объясню|расскажу|допишу|скину|покажу)|"
    r"погоди(?:те)?|секунду|так вот|а потом|и тут|смотри(?:те)?|я ещ[её] не закончил|дописываю|ща поясню))\s*$", re.I)
LANDED = re.compile(
    r"(?:[😂🤣😆]|\b(?:[ахпкв]{0,3}х[ао]х[аох]+|ору|меня вынесло|убил|разъебал)\b|\){3,})", re.I)


def hold_reason(texts):
    for text in texts[:8]:
        if not text or social.STOP.search(text) or SERIOUS.search(text) or SocialDecisionService.quiet(text):
            return "sensitive"
    if not texts or UNFINISHED.search(texts[0]):
        return "unfinished"
    if LANDED.search(texts[0]):
        return "landed"
    return None


async def still_current(sql, chat, trigger):
    latest = await sql(
        "SELECT message_id, message_text FROM messages WHERE chat_id=%s "
        "ORDER BY timestamp DESC,id DESC LIMIT 8", (chat,))
    return bool(latest and latest[0][0] == trigger and not hold_reason([row[1] for row in latest]))


def mention_spans(text, entities, username):
    """Telegram offsets count UTF-16 code units, including surrogate pairs."""
    if not text or not entities or not username:
        return []
    raw = text.encode("utf-16-le")
    spans = []
    for entity in entities:
        if entity.type != "mention":
            continue
        start = 2 * entity.offset
        end = start + 2 * entity.length
        if raw[start:end].decode("utf-16-le", errors="replace").lower() == "@" + username.lower():
            spans.append((start, end))
    return sorted(spans)


def without_mentions(text, entities, username):
    raw = text.encode("utf-16-le")
    for start, end in reversed(mention_spans(text, entities, username)):
        raw = raw[:start] + raw[end:]
    return raw.decode("utf-16-le").strip()


class Turns:
    """Observe incoming group updates before handlers, even when no DB row is written."""

    def __init__(self):
        self.latest = {}
        self.direct = set()

    def current(self, chat, mid):
        return self.latest.get(chat, mid) == mid and not self.answering(chat)

    def answering(self, chat):
        return any(cid == chat for cid, _ in self.direct)

    def observer(self, me):
        async def observe(handler, event, data):
            if event.chat.type not in ("group", "supergroup"):
                return await handler(event, data)
            chat, mid = event.chat.id, event.message_id
            parent = event.reply_to_message
            direct = (parent and parent.from_user and parent.from_user.id == me.id) or mention_spans(
                event.text or event.caption, event.entities or event.caption_entities, me.username)
            # Even a command or a slow media upload supersedes a pending reaction.
            self.latest[chat] = None if direct or self.answering(chat) else mid
            if direct:
                self.direct.add((chat, mid))
            try:
                return await handler(event, data)
            finally:
                if direct:
                    self.direct.discard((chat, mid))
        return observe


async def reaction_ready(sql, chat, mid, turns=None):
    if turns and not turns.current(chat, mid):
        return False
    await sleep(REACTION_WAIT)
    if turns and not turns.current(chat, mid):
        return False
    return await still_current(sql, chat, mid)
