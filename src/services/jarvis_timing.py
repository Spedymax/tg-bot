"""Conservative vetoes for optional posts only. Input is newest first."""
import re

from services import jarvis_personality as social
from services.social_decision import SocialDecisionService

FLASH_WAIT = 8
SERIOUS = re.compile(
    r"\b(?:без (?:рофл\w*|шуток|прикол\w*)|не до (?:смеха|рофл\w*)|"
    r"если честно мне (?:тяжело|страшно)|нужна помощь|не смешно|не надо шутить)\b", re.I)
UNFINISHED = re.compile(
    r"(?:[,:\-–—…]|\.\.+|\b(?:короче(?: там)?|потому что|дело в том что|"
    r"(?:щас|сейчас|я) (?:объясню|расскажу|допишу|скину|покажу)|"
    r"погоди(?:те)?|секунду|так вот|а потом|и тут|смотри(?:те)?))\s*$", re.I)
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
