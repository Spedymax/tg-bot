"""Small, reversible signals about Jarvis's interactions. No chat text or extra LLM calls."""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import asyncio
import logging
import os
import re

from config.settings import Settings
from services import jarvis_humor, jarvis_life, jarvis_style, jarvis_callbacks
from services.ai_budget import enabled
from services.social_decision import SocialDecisionService

log = logging.getLogger(__name__)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jarvis_social_prefs (
        chat_id bigint NOT NULL, user_id bigint NOT NULL, disabled boolean NOT NULL,
        PRIMARY KEY(chat_id,user_id))""",
    """CREATE TABLE IF NOT EXISTS jarvis_social_events (
        chat_id bigint NOT NULL, actor bigint NOT NULL, target bigint NOT NULL,
        source_row bigint NOT NULL, owner_id bigint NOT NULL, channel text NOT NULL,
        signal text NOT NULL, at_time timestamptz NOT NULL,
        PRIMARY KEY(chat_id,actor,target,channel))""",
    """CREATE INDEX IF NOT EXISTS jarvis_social_recent
        ON jarvis_social_events(chat_id,at_time DESC)""",
)

# Only genuine persona replies can affect a relationship. Human messages can
# collect applause for an existing memory episode, never for a profile fact.
WRITE = """INSERT INTO jarvis_social_events
    (chat_id,actor,target,source_row,owner_id,channel,signal,at_time)
    SELECT m.chat_id,%s,m.message_id,m.id,m.user_id,%s,%s,%s FROM messages m
    WHERE m.chat_id=%s AND m.message_id=%s AND m.user_id<>%s
      AND ((m.user_id=0 AND m.name='Jarvis') OR (m.user_id>0 AND %s='reaction'))
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p WHERE p.chat_id=m.chat_id
                      AND p.user_id IN (%s,m.user_id) AND p.disabled)
    ON CONFLICT(chat_id,actor,target,channel) DO UPDATE SET
      signal=excluded.signal,at_time=excluded.at_time
    WHERE excluded.at_time >= jarvis_social_events.at_time
      AND (jarvis_social_events.signal <> 'stop' OR excluded.signal='stop'
           OR excluded.at_time >= jarvis_social_events.at_time + interval '24 hours')
      AND (excluded.signal IS DISTINCT FROM jarvis_social_events.signal OR excluded.signal='stop')"""
RECENT = """(SELECT actor,target,source_row,owner_id,signal,at_time
    FROM jarvis_social_events WHERE chat_id=%s AND at_time>now()-interval '30 days'
    AND signal <> 'neutral' ORDER BY at_time DESC LIMIT 600)
    UNION
    (SELECT DISTINCT ON (actor) actor,target,source_row,owner_id,signal,at_time
     FROM jarvis_social_events WHERE chat_id=%s AND owner_id=0 AND signal='stop'
       AND at_time>now()-interval '24 hours' ORDER BY actor,at_time DESC)"""
PAUSE = """SELECT 1 FROM jarvis_social_events
    WHERE chat_id=%s AND owner_id=0 AND signal='stop' AND at_time>now()-interval '24 hours'
    HAVING bool_or(actor=%s) OR count(DISTINCT actor)
        FILTER (WHERE at_time>now()-interval '4 hours')>=2"""
PREF = """INSERT INTO jarvis_social_prefs VALUES (%s,%s,%s)
          ON CONFLICT(chat_id,user_id) DO UPDATE SET disabled=excluded.disabled"""
PURGE = """DELETE FROM jarvis_social_events WHERE chat_id=%s AND (actor=%s OR owner_id=%s)"""

STOP = re.compile(
    r"(?:^|[,.!?:]\s*)(?:ну |да |всё |все )?(?:хватит|стоп|завязывай)\b"
    r"(?=\s*(?:$|[,.!?]|уже|про |с |шут|это|эту|тролл))"
    r"|\b(?:отстань|заткнись|не шути|не смешно|не тащи|не подкалывай)\b", re.I)
DISLIKE = re.compile(
    r"^\s*(?:(?:бля|ну|вась|джарвис)[, ]+)*(?:this is (?:just )?bad(?: bro)?|bad bro|"
    r"кринж(?: какой-то)?(?: написал)?|cringe|(?:ты )?перегнул(?: с шуткой)?|"
    r"зачем ты на него наехал|слишком токсично)[.!?,… ]*$"
    r"|\b(?:шутка (?:мимо|так себе|не зашла)|не зашло|плохая шутка|тупая шутка|неудачная шутка)\b", re.I)
LIKE = re.compile(r"\b(?:шутка зашла|отличная шутка|хорошая шутка|удачная шутка|смешно пошутил)\b", re.I)
THANK = re.compile(r"\b(?:спасибо|красавчик|выручил|респект|благодарю|молодец)\b", re.I)
LAUGH = re.compile(r"(?:(?:ах|ха){2,}|\bору\b|[😂🤣😁])", re.I)
DUEL = re.compile(r"\b(?:спорим|реванш|слабо|вызываю на дуэль|давай поспорим)\b", re.I)
LABELS = {"stop": "просьба остановиться", "cool": "негативная реакция",
          "laugh": "общая шутка", "liked": "явная похвала шутке", "warm": "поддержка", "duel": "вызов"}
INTERESTS = ("шахматы", "нелепые изобретения", "дворовый футбол", "космические экспедиции",
             "детективы", "история видеоигр", "кулинарные эксперименты", "скандинавские мифы")


def mode():
    value = os.getenv("JARVIS_PERSONALITY", "off").lower()
    return value if value in ("shadow", "inject") else "off"


def group():
    raw = os.getenv("JARVIS_PERSONALITY_CHAT_ID", str(Settings.CHAT_IDS["main"]))
    return int(raw) if re.fullmatch(r"-[1-9][0-9]*", raw) else None


def active(chat_id):
    return chat_id is not None and chat_id == group() and mode() != "off"


def text_signal(text):
    if STOP.search(text):
        return "stop"
    if SocialDecisionService.quiet(text):
        return None
    if DISLIKE.search(text):
        return "cool"
    if LIKE.search(text) and not re.search(r"\bне\b", text, re.I):
        return "liked"
    for pattern, kind in ((THANK, "warm"), (DUEL, "duel"), (LAUGH, "laugh")):
        if pattern.search(text):
            return kind
    return None


def emoji_signal(emojis):
    values = {e.replace("\ufe0f", "") for e in emojis if e}
    if values & {"👎", "😡", "🤬", "🤮"}:
        return "cool"
    if values & {"🤣", "😂", "😁"}:
        return "laugh"
    if values & {"❤", "❤‍🔥", "👍", "👏", "🔥", "🥰", "💯"}:
        return "warm"
    return "neutral"


@dataclass(frozen=True)
class State:
    mood: str
    tone: str
    interest: str
    reason: str
    moments: frozenset[int]
    count: int
    reason_target: int | None = None
    humor: str = ""
    player_info: str = ""
    voice_mode: str = ""
    voice_trial: str = ""
    opinion: str = ""
    goal_info: str = ""

    def hint(self, text):
        if self.tone == "пауза" or STOP.search(text):
            return "Собеседник просил остановиться. Оставь подколы, не возвращайся к прошлым шуткам."
        if SocialDecisionService.quiet(text):
            return ""
        if DISLIKE.search(text):
            return "Шутка не зашла. Коротко прими замечание. Не огрызайся, не оправдывайся и не продолжай шутку."
        parts = [self.player_info] if self.player_info and (PLAYER_QUESTION.search(text) or WALLET_QUESTION.search(text)) else []
        if self.opinion:
            parts.append(self.opinion)
        if self.humor and not self.tone.startswith("сдержаннее") and not self.mood.startswith("тихое"):
            parts.append(self.humor.rstrip("."))
        if self.mood != "ровное":
            parts.append("Настроение — " + self.mood)
        if self.tone != "обычно" and not self.mood.startswith("тихое"):
            parts.append("С этим собеседником — " + self.tone)
        if re.search(r"\b(?:чем увлекаешься|твои увлечения|тво[её] хобби|чем занят)\b", text, re.I):
            parts.append("Твоё игровое увлечение на эти две недели — " + self.interest)
        if enabled("LIFE") and re.search(r"\b(?:кем работаешь|твоя работа|твоя профессия|кем ты работаешь|какая у тебя профессия)\b", text, re.I):
            day = datetime.now(jarvis_life.KYIV).date()
            role = jarvis_life.job(day)
            parts.append(f"В рамках игры твоя профессия недели — {role[0]}")
        if enabled("LIFE") and GOAL_QUESTION.search(text):
            parts.append(self.goal_info or "Цель месяца и прогресс доступны в /goal, не выдумывай их")
        if not parts:
            return ""
        return "Манера Джарвиса. " + ". ".join(parts) + ". Не объясняй механику, не выдумывай факты."


GOAL_QUESTION = re.compile(
    r"\b(?:тво(?:я|ю|ей) цел[ьи]|цел[ьи] (?:у тебя|на (?:этот )?месяц|прошлого месяца)|"
    r"осталось до цели|(?:выполнил|выполнил ли ты|продвигается) цель|goal)\b", re.I)


async def with_goal(state, text, chat, sql):
    if (not state or not opinions_active(chat) or state.tone == "пауза"
            or STOP.search(text) or SocialDecisionService.quiet(text)):
        return state
    from services import jarvis_goals, jarvis_timing, memory_v2
    own = memory_v2.own_text(text)
    if not GOAL_QUESTION.search(own) or jarvis_timing.hold_reason([own]):
        return state
    try:
        info = await asyncio.wait_for(jarvis_goals.read(sql, chat, facts=True), 0.15)
        return replace(state, goal_info="Твоя игровая цель по журналу. " + info)
    except Exception:
        log.warning("Goal context unavailable", exc_info=True)
        return state


WALLET_QUESTION = re.compile(
    r"\b(?:на что (?:ты )?копишь|что (?:ты )?(?:уже )?купил|что (?:ты )?хочешь купить|"
    r"сколько у тебя (?:игровых )?(?:btc|биткоинов|денег)|тво[её] снаряжение|твой игровой баланс)\b", re.I)


PLAYER_QUESTION = re.compile(
    r"\b(?:пиксел(?:ь|я|ю|ем|е)|тво(?:й|его|ему|им) питом(?:ец|ца|цу|цем)|"
    r"у тебя (?:есть )?питомец|сколько у тебя жетонов|сколько дел ты раскрыл|твой игровой профиль)\b", re.I)


def opinions_active(chat):
    return active(chat) and mode() == "inject" and enabled("LIFE") and enabled("PLAYER")


async def with_opinion(state, text, chat, sql):
    if (not state or not opinions_active(chat) or state.tone == "пауза"
            or state.mood.startswith("тихое") or state.tone.startswith("сдержаннее")):
        return state
    from services import jarvis_opinions, jarvis_timing, memory_v2
    own = memory_v2.own_text(text)
    key = jarvis_opinions.topic(own)
    if not key or jarvis_timing.hold_reason([own]) or (key == "raid" and not enabled("RAIDS")):
        return state
    try:
        views = await asyncio.wait_for(jarvis_opinions.read(sql, chat), 0.15)
        return replace(state, opinion=jarvis_opinions.cue(views, key))
    except Exception:
        log.warning("Game opinion unavailable", exc_info=True)
        return state


async def with_player(state, text, chat, sql):
    if (not state or state.tone == "пауза" or not active(chat) or mode() != "inject"
            or not enabled("LIFE") or not enabled("PLAYER") or SocialDecisionService.quiet(text)
            or STOP.search(text)):
        return state
    from services import memory_v2, jarvis_timing
    own = memory_v2.own_text(text)
    if enabled("ECONOMY") and WALLET_QUESTION.search(own) and not jarvis_timing.hold_reason([own]):
        from services.jarvis_economy import wallet_info
        try:
            info = await asyncio.wait_for(wallet_info(sql, chat), 0.15)
            return replace(state, player_info=info + " Только игра. Не обещай переводы и не изображай транзакции")
        except Exception:
            log.warning("Wallet context unavailable", exc_info=True)
            return replace(state, player_info="Предложи проверить /jarvis_wallet, не выдумывай баланс")
    if not PLAYER_QUESTION.search(own):
        return state
    try:
        from services.jarvis_player import Player, PETS
        profile = await asyncio.wait_for(Player(sql).profile(chat), 0.15)
        stage = PETS.get_stage_name(PETS.get_stage_from_xp(profile.xp))
        info = (f"Твой игровой питомец Пиксель, стадия «{stage}», {profile.xp} XP. "
                f"Вместе с чатом раскрыто дел — {profile.solved}. Баланс жетонов — {profile.balance}. "
                "Жетоны только для /jarvis_pet. Не обещай переводы и не изображай транзакции")
        return replace(state, player_info=info)
    except Exception:
        log.warning("Player context unavailable", exc_info=True)
        return state


def derive(rows, user_id, now):
    """Fold evidence as of now. At most one vote per person and target."""
    people = defaultdict(set)
    by_target = set()
    recent = {}
    counts = defaultdict(float)
    reason = "пока мало сигналов"
    pause = None
    stops = set()
    latest = None
    personal = 0
    for actor, target, source, owner, signal, when in sorted(rows, key=lambda r: r[5], reverse=True):
        age = (now - when).total_seconds() / 3600
        if not 0 <= age < 720 or signal not in LABELS:
            continue
        if owner:
            if owner != actor and signal in ("warm", "laugh") and age < 168:
                people[source].add(actor)
            continue
        if signal == "stop" and age < 4:
            stops.add(actor)
        if actor == user_id and signal == "stop" and age < 24:
            pause = pause or target
        if (actor, target) in by_target:
            continue
        by_target.add((actor, target))
        if age < 4:
            recent.setdefault(actor, signal)
        if actor != user_id:
            continue
        if not personal:
            reason = LABELS[signal]
            latest = target
        personal += 1
        counts[signal] += 2 ** (-age / (24 * 10))

    mood = "ровное"
    if len(stops) >= 2:
        mood = "тихое, отвечай спокойно и по делу"
    elif len(recent) >= 2:
        if sum(v in ("stop", "cool") for v in recent.values()) >= 2:
            mood = "тихое, отвечай спокойно и по делу"
        elif not (set(recent.values()) & {"stop", "cool"}):
            mood = "игривое" if "laugh" in recent.values() else "воодушевлённое"
    tone = "обычно"
    if pause:
        tone, reason = "пауза", LABELS["stop"]
    elif counts["cool"] + counts["stop"] >= 1.5:
        tone = "сдержаннее, без подколов"
    elif counts["duel"] >= 1.5:
        tone = "дружеское соперничество"
    elif counts["laugh"] + counts["liked"] >= 1.5:
        tone = "можно коротко подхватить его шутку"
    elif counts["warm"] + counts["laugh"] >= 1.5:
        tone = "по-дружески, чуть теплее"
    return State(mood, tone, INTERESTS[(now.date().toordinal() // 14) % len(INTERESTS)],
                 reason, frozenset(k for k, voters in people.items() if len(voters) >= 2), personal, pause or latest)


class PersonalityService:
    def __init__(self, db):
        self.db = db

    async def setup(self):
        if mode() != "off":
            from services import jarvis_trials
            for query in SCHEMA + jarvis_style.SCHEMA + jarvis_trials.SCHEMA:
                await self.db.execute_query_strict(query)
            await self.prune()

    async def prune(self):
        await self.db.execute_query_strict(
            "DELETE FROM jarvis_social_events WHERE at_time < now()-interval '30 days'")

        sql = self.db.execute_query_strict
        await sql(jarvis_style.PRUNE)
        if jarvis_style.active(group()):
            rows = await sql(jarvis_style.READ, (group(),))
            count, _, _, candidates = await asyncio.to_thread(jarvis_style.analyze, rows)
            chains = await asyncio.to_thread(jarvis_callbacks.find, rows)
            log.info("Style shadow: %d samples, %d candidates, %d chains, %d across days",
                     count, len(candidates), len(chains), sum(c.days > 1 for c in chains))

            from services import jarvis_voice, jarvis_growth
            if jarvis_voice.mode(group()) != "off":
                try:
                    report, _ = await jarvis_growth.dashboard(sql, group())
                    log.info("Jarvis V40: %s", report.replace("\n", " "))
                except Exception:
                    log.warning("Growth replay unavailable", exc_info=True)

    async def record(self, chat, user, target, channel, signal, when):
        if not active(chat) or not user or user <= 0 or not signal:
            return
        try:
            await self.db.execute_query_strict(WRITE, (user, channel, signal, when, chat, target,
                                                       user, channel, user))
        except Exception:
            log.warning("Personality event skipped", exc_info=True)

    async def paused(self, chat, user):
        if mode() != "inject" or not active(chat) or not user:
            return False
        return bool(await self.db.execute_query_strict(PAUSE, (chat, user)))

    async def state(self, chat, user):
        if not active(chat) or not user or user <= 0:
            return None
        sql = self.db.execute_query_strict
        if await sql("SELECT 1 FROM jarvis_social_prefs WHERE chat_id=%s AND user_id=%s AND disabled",
                     (chat, user)):
            return None
        state = derive(await sql(RECENT, (chat, chat)), user, datetime.now(timezone.utc))
        if enabled("HUMOR") and mode() == "inject" and state.tone != "пауза":
            try:
                result = await asyncio.wait_for(jarvis_humor.read(sql, chat, user), 0.15)
                state = replace(state, humor=result.hint())
                from services import jarvis_voice
                voice = jarvis_voice.mode(chat)
                if voice != "off" and not state.humor and jarvis_voice.approved():
                    from services import jarvis_trials, jarvis_ratings
                    membership = await sql(jarvis_trials.MEMBER, (chat, user))
                    if membership:
                        preset = membership[0][0]
                        if preset not in ("compact-v1", "scene-v1") or jarvis_voice.compact_enabled():
                            preset = ""
                        if preset == "scene-v1" and not jarvis_ratings.active(chat):
                            preset = ""
                        state = replace(state, voice_mode=voice, voice_trial=preset)
            except Exception:
                log.warning("Humor feedback unavailable", exc_info=True)
        return state

    async def preference(self, chat, user, action):
        if action not in ("on", "off", "reset"):
            raise ValueError("invalid action")
        async with self.db.connection() as conn:
            async with conn.transaction():
                if action != "reset":
                    await conn.execute(PREF, (chat, user, action == "off"))
                if action != "on":
                    await conn.execute(PURGE, (chat, user, user))
                    cursor = await conn.execute("SELECT 1 WHERE to_regclass('jarvis_style_members') IS NOT NULL")
                    if await cursor.fetchone():
                        await conn.execute(jarvis_style.LEAVE, (chat, user))

    async def clear(self, chat):
        if await self.db.execute_query_strict("SELECT 1 WHERE to_regclass('jarvis_style_samples') IS NOT NULL"):
            await self.db.execute_query_strict("DELETE FROM jarvis_style_samples WHERE chat_id=%s", (chat,))
        if await self.db.execute_query_strict("SELECT 1 WHERE to_regclass('jarvis_social_events') IS NOT NULL"):
            await self.db.execute_query_strict("DELETE FROM jarvis_social_events WHERE chat_id=%s", (chat,))
