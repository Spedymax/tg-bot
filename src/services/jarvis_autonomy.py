"""One persistent two-message budget per chat, including competing workers."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from services import jarvis_life as life, jarvis_personality as social
from services import jarvis_goals
from services.jarvis_player import PETS
from services.jarvis_timing import hold_reason

log = logging.getLogger(__name__)

SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_initiatives (
    chat_id bigint PRIMARY KEY, latest timestamptz, previous timestamptz,
    seen jsonb NOT NULL DEFAULT '{}'::jsonb)"""
DIAGNOSTICS = """ALTER TABLE jarvis_initiatives
    ADD COLUMN IF NOT EXISTS last_kind text,
    ADD COLUMN IF NOT EXISTS delivery text,
    ADD COLUMN IF NOT EXISTS skip_reason text,
    ADD COLUMN IF NOT EXISTS skipped_at timestamptz"""
SKIP = """INSERT INTO jarvis_initiatives AS j(chat_id,skip_reason,skipped_at)
    VALUES (%s,%s,now()) ON CONFLICT(chat_id) DO UPDATE
    SET skip_reason=excluded.skip_reason,skipped_at=excluded.skipped_at
    WHERE j.skipped_at IS NULL OR j.skipped_at<=excluded.skipped_at"""
FINISH = """UPDATE jarvis_initiatives SET delivery=%s
    WHERE chat_id=%s AND latest=%s AND delivery='reserved'"""
REPORT = """SELECT now(),latest,previous,last_kind,delivery,skip_reason,skipped_at
    FROM (SELECT %s::bigint AS chat_id) c LEFT JOIN jarvis_initiatives USING(chat_id)"""
# The locked row carries both timestamps across midnight and restarts. Store
# only the newest edition per category. A lost Telegram ACK must not trigger a retry.
CLAIM = """INSERT INTO jarvis_initiatives AS j(chat_id,latest,seen,last_kind,delivery)
    SELECT %s,now(),jsonb_build_object(%s::text,%s::text),%s,'reserved'
    WHERE %s::date=(now() AT TIME ZONE 'Europe/Kyiv')::date
      AND (SELECT id FROM messages WHERE chat_id=%s ORDER BY timestamp DESC,id DESC LIMIT 1)=%s
    ON CONFLICT(chat_id) DO UPDATE SET previous=j.latest,latest=excluded.latest,
    seen=j.seen || excluded.seen,last_kind=excluded.last_kind,delivery='reserved'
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


REASONS = {
    "hours": "вне окна 09–22 по Киеву", "busy": "идёт игра, действует обет или готовлю прямой ответ",
    "director": "пересечение с играми или расписанием", "limit": "лимит или пауза между инициативами",
    "few": "мало реплик или участников", "sensitive": "серьёзная тема или просьба остановиться",
    "unfinished": "мысль не закончена", "landed": "уже смеются",
    "bot": "бот недавно писал", "active": "разговор ещё идёт", "idle": "чат затих",
    "changed": "появилась новая реплика", "pause": "общая пауза",
    "seen": "выпуск уже был", "cooldown": "пауза между флешбэками",
    "race": "при резервировании изменился чат, день или лимит",
    "empty": "нет подходящего события", "error": "ошибка подготовки",
    "quote": "цитата или разговор изменились", "author": "пауза автора цитаты",
}
KINDS = {"case": "дело дня", "flash": "флешбэк", "prophecy": "пророчество",
         "dream": "сон", "job": "профессия", "shift": "смена", "pixel": "Пиксель",
         "goal": "цель", "diary": "дневник"}


def reason(rows, immediate=False):
    people = [(uid, text, age) for uid, text, age, *_ in rows if uid > 0]
    if len(people) < 4 or len({r[0] for r in people}) < 2:
        return "few"
    hold = hold_reason([text for _, text, _ in people])
    if hold:
        return hold
    if any(uid == 0 and age < 600 for uid, _, age, *_ in rows):
        return "bot"
    if people[0][2] < (0 if immediate else 180):
        return "active"
    if people[0][2] > 2400:
        return "idle"
    return None


def suitable(rows, immediate=False):
    return reason(rows, immediate) is None


def describe(now, latest, previous, kind, delivery, skip, skipped_at):
    # Elapsed hours use UTC even when Kyiv switches daylight saving time.
    now = now.astimezone(timezone.utc)
    slots = [t.astimezone(timezone.utc) for t in (latest, previous) if t]
    used = sum(t > now - timedelta(hours=24) for t in slots)
    earliest = now
    if latest:
        earliest = max(earliest, slots[0] + timedelta(hours=4))
    if previous:
        midnight = (previous.astimezone(life.KYIV) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        earliest = max(earliest, slots[-1] + timedelta(hours=24), midnight.astimezone(timezone.utc))
    if earliest > now:
        earliest = (earliest + timedelta(seconds=59, microseconds=999999)).replace(second=0, microsecond=0)
    local = earliest.astimezone(life.KYIV)
    if local.hour >= 22:
        local += timedelta(days=1)
        local = local.replace(hour=0)
    if local.hour < 9:
        local = local.replace(hour=9, minute=0, second=0, microsecond=0)
    def stamp(t):
        return t.astimezone(life.KYIV).strftime("%d.%m %H:%M")
    if local <= now:
        when = "сейчас"
    else:
        when = stamp(local)
    lines = [f"Занято слотов за 24 часа — {used}/2 · пауза минимум 4 ч",
             f"По лимиту и часам работы — {when} (Киев)"]
    if latest:
        if delivery == "reserved" and now - slots[0] >= timedelta(minutes=2):
            delivery = "unknown"
        status = {"reserved": "слот зарезервирован", "sent": "Telegram подтвердил отправку",
                  "cancelled": "отменено до отправки"}.get(delivery, "исход неизвестен")
        lines.append(f"{stamp(latest)} · {KINDS.get(kind, 'инициатива')} · {status}")
    if skipped_at:
        lines.append(f"Последний пропуск {stamp(skipped_at)} · {REASONS.get(skip, 'причина неизвестна')}")
    return "\n".join(lines)


class Autonomy:
    def __init__(self, bot, handler, chat, busy):
        self.bot, self.handler, self.chat, self.busy = bot, handler, chat, busy
        self.sql = handler.sql

    async def setup(self):
        await self.sql(SCHEMA)
        await self.sql(DIAGNOSTICS)

    async def usage(self):
        return describe(*(await self.sql(REPORT, (self.chat,)))[0])

    async def skip(self, code):
        try:
            await self.sql(SKIP, (self.chat, code))
        except Exception:
            log.warning("Cannot record Jarvis skip", exc_info=True)

    async def finish(self, reservation, status):
        try:
            await self.sql(FINISH, (status, self.chat, reservation))
        except Exception:
            log.warning("Cannot record Jarvis delivery", exc_info=True)

    async def deliver(self, reservation, request):
        try:
            result = await request
        except Exception:
            await self.finish(reservation, "unknown")
            raise
        await self.finish(reservation, "sent")
        return result

    async def remember(self, chat, kind, day):
        if chat == self.chat:
            try:
                await self.sql(SEEN, (chat, kind, edition(kind, day)))
            except Exception:
                log.warning("Could not remember manual Jarvis page", exc_info=True)

    async def ready(self, chat, now, trigger=None):
        if chat != self.chat:
            return None
        if not 9 <= now.hour < 22:
            return await self.skip("hours")
        if self.busy(chat):
            return await self.skip("busy")
        director = self.handler.director
        if not director or director.chat != chat:
            return await self.skip("director")
        rows = await self.sql(STATUS, (now.date(), chat))
        if rows and not rows[0][1]:
            return await self.skip("limit")
        recent = await self.sql(RECENT, (chat,))
        if why := reason(recent, immediate=trigger is not None):
            return await self.skip(why)
        if trigger is not None and recent[0][4] != trigger:
            return await self.skip("changed")
        if social.active(chat) and social.mode() == "inject" and await self.sql(social.PAUSE, (chat, None)):
            return await self.skip("pause")
        if not await director.allow(chat, reserve=False):
            return await self.skip("director")
        return Window(rows[0][0] if rows else {}, recent[0][3])

    async def claim(self, chat, kind, day, latest):
        if self.busy(chat):
            return await self.skip("busy")
        rows = await self.sql(CLAIM, (chat, kind, edition(kind, day), kind, day, chat, latest, day))
        if not rows:
            return await self.skip("race")
        return rows[0][0]

    async def permit(self, chat, kind, *, cooldown=None, trigger=None, initial=None):
        now = datetime.now(life.KYIV)
        window = await self.ready(chat, now, trigger=trigger)
        if window is None:
            return None
        if window.seen.get(kind) == edition(kind, now.date()):
            return await self.skip("seen")
        if initial is not None and window.latest != initial.latest:
            return await self.skip("changed")
        if cooldown and not await self.sql(*cooldown):
            return await self.skip("cooldown")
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
                return "dream", await self.handler.story(self.chat, now, "dream")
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
                return "goal", await jarvis_goals.read(self.sql, self.chat, now)
            if fresh("diary") and day.weekday() in (0, 2, 4, 6):
                return "diary", await self.handler.story(self.chat, now, "diary")
        return None

    async def tick(self, now=None):
        now = now or datetime.now(life.KYIV)
        day = now.date()
        reservation = None
        try:
            if not 9 <= now.hour < 22:
                return await self.skip("hours")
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
                return await self.skip("empty")
            kind, text = candidate
            current = await self.sql(RECENT, (self.chat,))
            if why := reason(current):
                return await self.skip(why)
            if current[0][3] != window.latest:
                return await self.skip("changed")
            if self.busy(self.chat):
                return await self.skip("busy")
            if (social.active(self.chat) and social.mode() == "inject"
                    and await self.sql(social.PAUSE, (self.chat, None))):
                return await self.skip("pause")
            if kind == "case" and not await self.handler.director.allow(self.chat):
                return await self.skip("director")
            if kind == "case":
                payload = self.handler.case_payload(day)
            else:
                payload = dict(text=text, parse_mode=None, protect_content=True)
            reservation = await self.claim(self.chat, kind, day, window.latest)
            if reservation:
                sent = await self.deliver(reservation, self.bot.send_message(
                    self.chat, disable_notification=True, **payload))
                await life.remember_card(self.sql, self.chat, sent)
        except Exception:
            if not reservation:
                await self.skip("error")
            log.exception("Jarvis skipped autonomous event")
