"""One fixed writing cue per eligible turn. No chat phrases enter the cue."""
from collections import defaultdict
from datetime import timedelta
import logging
import os
import re

from services import jarvis_style as style
from services.jarvis_callbacks import FILLERS
from services.ai_budget import enabled
from services.jarvis_timing import hold_reason

log = logging.getLogger(__name__)
MOVES = {
    "logistics": "прими нелепость как данность и уточни одну неожиданную бытовую деталь.",
    "tech": "объясни игровой абсурд одной неожиданной технической причиной.",
    "mix": "обыграй смену языка одним буквальным переводом или неожиданным окончанием.",
}
PLAY = re.compile(r"\b(?:прикол|рофл|пошути|вкинь|угар|мем|шутк\w*|лол|кек|ору|ахах\w*|хах\w*)\b|[😂🤣😈]", re.I)
HELP = re.compile(r"\b(?:помог\w*|объясни|подскажи|реши|почини|ошибк\w*|почему|как сделать|"
                  r"нужен совет|реально|без юмора|не рофл\w*|не прикол\w*|не надо|не шутка|не до юмора|не пошутишь|не прикалывайся)\b", re.I)
GAME = re.compile(r"\b(?:фпс|fps|пинг\w*|катк\w*|файт\w*|лобби|игр[аеуы]|дота|доте|рейд\w*|матч\w*)\b", re.I)
DAILY = re.compile(r"\b(?:заказ\w*|привез\w*|достав\w*|купил\w*|приеха\w*|сбор\w*|забы[лт]\w*|опозд\w*)\b", re.I)


def mode(chat):
    value = os.getenv("JARVIS_VOICE", "off")
    from services import jarvis_personality as social
    if not (style.active(chat) and social.mode() == "inject" and enabled("HUMOR")):
        return "off"
    return value if value in ("shadow", "inject") else "off"


def approved():
    return set(MOVES).intersection(m.strip() for m in os.getenv("JARVIS_VOICE_MOVES", "").split(","))


def select(text, allowed):
    if (not text or len(text) > 180 or "\n" in text or hold_reason([text])
            or HELP.search(text) or not PLAY.search(text)):
        return None
    if "tech" in allowed and GAME.search(text):
        return "tech"
    if ("mix" in allowed and re.search("[а-яё]", text, re.I)
            and re.search(r"\b[a-z]{3,}\b", text, re.I)):
        return "mix"
    if "logistics" in allowed and DAILY.search(text):
        return "logistics"
    return None


def cue(state, text, history, *, blocked=False):
    if (blocked or not state.voice_mode or state.humor or state.player_info
            or state.tone == "пауза" or state.tone.startswith("сдержаннее")
            or state.mood.startswith("тихое")):
        return ""
    move = select(text, approved())
    if not move:
        return ""
    recent = [line.split(": ", 1)[-1] for line in reversed((history or [])[-7:])]
    if hold_reason([text, *recent]) or any(HELP.search(line) for line in recent):
        return ""
    if state.voice_mode == "shadow":
        log.info("Jarvis voice candidate: %s", move)
        return ""
    if state.voice_mode != "inject":
        return ""
    return ("Если уместно, " + MOVES[move] +
            " Одна короткая реплика своими словами. Не копируй друзей и не объясняй шутку.")


# Compare eligible messages with genuine persona replies in database order.
# Only counts leave the service. Neither raw phrases nor author IDs are reported.
WINDOW = """SELECT m.user_id,m.timestamp,m.message_id,m.reply_to_message_id,left(m.message_text,500)
    FROM messages m
    WHERE m.chat_id=%s AND m.timestamp>localtimestamp-interval '30 days'
      AND m.message_id IS NOT NULL AND m.timestamp<=localtimestamp
      AND ((m.user_id=0 AND m.name='Jarvis'
            AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=m.chat_id
                AND t.reply_message_id=m.message_id AND t.kind='persona'))
        OR (m.user_id>0 AND EXISTS (SELECT 1 FROM jarvis_style_samples s
              WHERE s.chat_id=m.chat_id AND s.user_id=m.user_id AND s.message_id=m.message_id)
            AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
              WHERE p.chat_id=m.chat_id AND p.user_id=m.user_id AND p.disabled)))
    ORDER BY m.timestamp DESC,m.id DESC LIMIT 3000"""


def adoption(rows):
    """Count source replies, never overlapping n-grams or bot echoes."""
    first = {}
    users = defaultdict(set)
    sources = {}
    last_bot = {}
    for actor, when, mid, reply, text in reversed(rows):
        if not text or actor < 0 or (actor and not style.usable(text)):
            continue
        words = style.WORDS.findall(text.casefold())
        for size in (2, 3):
            for phrase in zip(*(words[i:] for i in range(size))):
                if sum(len(w) >= 4 and w not in FILLERS for w in phrase) < 2:
                    continue
                owner, source = first.setdefault(phrase, (actor, mid))
                if not actor:
                    last_bot[phrase] = when
                    continue
                if owner or reply is not None or when - last_bot[phrase] < timedelta(hours=1):
                    continue
                sources[phrase] = source
                users[phrase].add(actor)
    return len(set(sources.values())), len({sources[k] for k, ids in users.items() if len(ids) >= 2})


def report(counts):
    return (f"За 30 дней · выражения из ответов Джарвиса позже встретились у друзей — {counts[0]} "
            f"ответов, из них у двоих и более — {counts[1]}. "
            "Первые совпадения в выборке, авторство не установлено.")
