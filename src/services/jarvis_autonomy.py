"""One persistent two-message budget per chat, including competing workers."""
import logging
from dataclasses import dataclass
from datetime import datetime

from services import jarvis_life as life, jarvis_personality as social
from services.jarvis_player import PETS
from services.jarvis_timing import hold_reason

log = logging.getLogger(__name__)

SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_initiatives (
    chat_id bigint PRIMARY KEY, latest timestamptz, previous timestamptz,
    seen jsonb NOT NULL DEFAULT '{}'::jsonb)"""
# The locked row carries both timestamps across midnight and restarts. Store
# only the newest edition per category. A lost Telegram ACK must not trigger a retry.
CLAIM = """INSERT INTO jarvis_initiatives AS j(chat_id,latest,seen)
    SELECT %s,now(),jsonb_build_object(%s::text,%s::text)
    WHERE %s::date=(now() AT TIME ZONE 'Europe/Kyiv')::date
      AND (SELECT id FROM messages WHERE chat_id=%s ORDER BY timestamp DESC,id DESC LIMIT 1)=%s
    ON CONFLICT(chat_id) DO UPDATE SET previous=j.latest,latest=excluded.latest,
    seen=j.seen || excluded.seen
    WHERE NOT j.seen @> excluded.seen
      AND (j.latest IS NULL OR j.latest <= now()-interval '4 hours')
      AND (j.previous IS NULL OR (
        j.previous <= now()-interval '24 hours'
        AND (j.previous AT TIME ZONE 'Europe/Kyiv')::date < %s::date))
    RETURNING latest"""
SEEN = """INSERT INTO jarvis_initiatives AS j(chat_id,seen)
    VALUES (%s,jsonb_build_object(%s::text,%s::text))
    ON CONFLICT(chat_id) DO UPDATE SET seen=j.seen || excluded.seen"""
STATUS = """SELECT seen, (latest IS NULL OR latest <= now()-interval '4 hours')
    AND (previous IS NULL OR (previous <= now()-interval '24 hours'
      AND (previous AT TIME ZONE 'Europe/Kyiv')::date < %s::date))
    FROM jarvis_initiatives WHERE chat_id=%s"""
RECENT = """SELECT user_id,left(message_text,600),extract(epoch FROM localtimestamp-timestamp),id,message_id
    FROM messages WHERE chat_id=%s AND timestamp>localtimestamp-interval '90 minutes'
    ORDER BY timestamp DESC,id DESC LIMIT 20"""


def edition(kind, day):
    if kind in ("dream", "job"):
        day = life.monday(day)
    elif kind == "goal":
        day = day.replace(day=1)
    return day.isoformat()


@dataclass(frozen=True)
class Window:
    seen: dict
    latest: int


def suitable(rows, immediate=False):
    people = [(uid, text, age) for uid, text, age, *_ in rows if uid > 0]
    if len(people) < 4 or len({r[0] for r in people}) < 2:
        return False
    if hold_reason([text for _, text, _ in people]):
        return False
    if any(uid == 0 and age < 600 for uid, _, age, *_ in rows):
        return False
    return (0 if immediate else 180) <= people[0][2] <= 2400


class Autonomy:
    def __init__(self, bot, handler, chat, busy):
        self.bot, self.handler, self.chat, self.busy = bot, handler, chat, busy
        self.sql = handler.sql

    async def setup(self):
        await self.sql(SCHEMA)

    async def usage(self):
        rows = await self.sql(
            """SELECT count(*) FROM jarvis_initiatives j,
                LATERAL (VALUES (j.latest), (j.previous)) AS times(t)
                WHERE chat_id=%s AND t>now()-interval '24 hours'""", (self.chat,))
        return f"Инициативы за 24 часа — {rows[0][0]}/2 · пауза минимум 4 ч"

    async def remember(self, chat, kind, day):
        if chat == self.chat:
            try:
                await self.sql(SEEN, (chat, kind, edition(kind, day)))
            except Exception:
                log.warning("Could not remember manual Jarvis page", exc_info=True)

    async def ready(self, chat, now, trigger=None):
        if chat != self.chat or not 9 <= now.hour < 22 or self.busy(chat):
            return None
        director = self.handler.director
        if not director or director.chat != chat:
            return None
        rows = await self.sql(STATUS, (now.date(), chat))
        if rows and not rows[0][1]:
            return None
        recent = await self.sql(RECENT, (chat,))
        if not suitable(recent, immediate=trigger is not None):
            return None
        if trigger is not None and recent[0][4] != trigger:
            return None
        if social.active(chat) and social.mode() == "inject" and await self.sql(social.PAUSE, (chat, None)):
            return None
        if not await director.allow(chat, reserve=False):
            return None
        return Window(rows[0][0] if rows else {}, recent[0][3])

    async def claim(self, chat, kind, day, latest):
        if self.busy(chat):
            return False
        return bool(await self.sql(CLAIM, (chat, kind, edition(kind, day), day, chat, latest, day)))

    async def permit(self, chat, kind, *, cooldown=None, trigger=None, initial=None):
        now = datetime.now(life.KYIV)
        window = await self.ready(chat, now, trigger=trigger)
        if window is None or window.seen.get(kind) == edition(kind, now.date()):
            return False
        if initial is not None and window.latest != initial.latest:
            return False
        if cooldown and not await self.sql(*cooldown):
            return False
        return await self.claim(chat, kind, now.date(), window.latest)

    async def choose(self, now, seen, profile):
        day = now.date()
        def fresh(kind):
            return seen.get(kind) != edition(kind, day)
        if now.hour < 12:
            if day.weekday() == 0 and fresh("job"):
                role = life.job(day)
                return "job", f"💼 На этой неделе я {role[0].lower()}. {role[1]}"
            if day.weekday() in (1, 2) and fresh("dream"):
                return "dream", (await life.read(self.sql, self.chat, now)).dream()
        elif now.hour < 18:
            if fresh("case") and (not profile or profile.last_case != day):
                return "case", None
        else:
            if self.handler.economy and fresh("shift"):
                shifts = await self.sql(
                    "SELECT purchase,damage FROM jarvis_shifts WHERE chat_id=%s AND day=%s",
                    (self.chat, day))
                if shifts:
                    item, damage = shifts[0]
                    if item or damage:
                        parts = []
                        if item:
                            parts.append(f"Зарплату получил. Покупка дня — {item}.")
                        if damage:
                            parts.append(f"Вмазал Пуджинио на {damage} HP. И это без рук.")
                        return "shift", " ".join(parts)
            if profile and profile.last_care == day and fresh("pixel"):
                if PETS.get_stage_from_xp(profile.xp) != PETS.get_stage_from_xp(max(0, profile.xp - 10)):
                    return "pixel", "Пиксель эволюционировал! Я, конечно, не плачу. Это конденсат.\n" + profile.pet()
            if day.day >= 25 and fresh("goal"):
                return "goal", (await life.read(self.sql, self.chat, now)).goal()
            if fresh("diary") and day.weekday() in (0, 2, 4, 6):
                return "diary", (await life.read(self.sql, self.chat, now)).diary(1)
        return None

    async def tick(self, now=None):
        now = now or datetime.now(life.KYIV)
        day = now.date()
        try:
            if not 9 <= now.hour < 22:
                return
            player = self.handler.player
            profile = await player.profile(self.chat) if player else None
            # Quiet housekeeping is independent of permission to interrupt.
            if (profile and now.hour >= 19 and profile.balance and profile.last_care != day
                    and profile.xp < PETS.xp_thresholds["max_xp"]):
                await player.care(self.chat, day)
                profile = await player.profile(self.chat)
            window = await self.ready(self.chat, now)
            if window is None:
                return
            candidate = await self.choose(now, window.seen, profile)
            if not candidate:
                return
            kind, text = candidate
            current = await self.sql(RECENT, (self.chat,))
            if not suitable(current) or current[0][3] != window.latest or self.busy(self.chat):
                return
            if (social.active(self.chat) and social.mode() == "inject"
                    and await self.sql(social.PAUSE, (self.chat, None))):
                return
            if kind == "case" and not await self.handler.director.allow(self.chat):
                return
            if not await self.claim(self.chat, kind, day, window.latest):
                return
            if kind == "case":
                payload = self.handler.case_payload(day)
            else:
                payload = dict(text=text, parse_mode=None, protect_content=True)
            await self.bot.send_message(self.chat, disable_notification=True, **payload)
        except Exception:
            log.exception("Jarvis skipped autonomous event")
