"""V40. Replay a bounded writing change locally. No generated replies or automatic activation."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
import asyncio
from datetime import timedelta
from statistics import median

from services import jarvis_voice as voice, jarvis_style as style


@dataclass(frozen=True)
class Review:
    samples: int
    authors: int
    days: int
    changed: int
    long: int
    typical: float
    targets: tuple = field(default=(), repr=False)

    prompt_version: int | None = None

    @property
    def enough(self):
        return self.authors >= 2 and self.days >= 2 and self.changed >= 5

    @property
    def propose(self):
        return self.enough and self.typical <= 4 and self.long * 2 > self.changed

    def report(self):
        scope = f"V{self.prompt_version}" if self.prompt_version else "версия неизвестна"
        lines = [f"🧪 {scope} · длина шутки за время работы версии, до 30 дней",
                 f"Реплик участников — {self.samples}. Сцен с изменением подсказки — {self.changed} "
                 f"(авторов — {self.authors}, дней — {self.days}).",
                 (f"Медиана у участников — {self.typical:g} слов. Ответов длиннее семи слов — {self.long}."
                  if self.samples else "После обновления подходящих реплик пока нет.")]
        if voice.compact_enabled():
            lines.append("Включён compact. Для отката убрать JARVIS_VOICE_VARIANT и перезапустить.")
        elif not self.enough:
            lines.append("Мало данных. Нужны ответы двум участникам, минимум пять сцен за два разных дня.")
        elif self.propose:
            lines.append("Предлагаю проверить compact. В коротких разговорах просить "
                         "до семи слов, без эмодзи и точки в конце. Нужна оценка владельца.")
        else:
            lines.append("Оснований сокращать шутки пока нет.")
        lines.append("Сравнение касается только подсказок. Новых ответов не генерировал. Настройки не менял.")
        return "\n".join(lines)


def replay(rows, allowed):
    """WINDOW is newest first. Pair only the first direct reply with each sample."""
    messages = {}
    seen = set()
    lengths = []
    users, days = set(), set()
    targets = []
    changed = long = 0
    for uid, sent, mid, reply, text in reversed(rows):
        if uid > 0 and style.usable(text):
            words = style.WORDS.findall(text)
            if words:
                lengths.append(len(words))
                messages[mid] = (uid, sent, text)
        if uid or not text or reply not in messages or reply in seen:
            continue
        actor, start, prompt = messages[reply]
        if not timedelta() <= sent - start <= timedelta(minutes=10):
            continue
        seen.add(reply)
        recent = []
        # Never join across gaps left by other speakers, opt-outs or missing messages.
        for n in range(reply-1, reply-8, -1):
            if n not in messages or not timedelta() <= start - messages[n][1] <= timedelta(minutes=3):
                break
            recent.append(messages[n][2])
        move = voice.select(prompt, allowed, recent)
        pickup = bool(recent and voice.PICKUP.search(prompt))
        if voice.wording(move, pickup) == voice.wording(move, pickup, compact=True):
            continue
        changed += 1
        users.add(actor)
        days.add(start.date())
        is_long = len(style.WORDS.findall(text)) > 7
        targets.append((mid, is_long))
        long += int(is_long)
    return Review(len(lengths), len(users), len(days), changed, long, median(lengths) if lengths else 0, tuple(targets))


# Aggregate traces before joining multiple feedback channels. Never count a
# user who left, or feedback recorded before their current membership began.
FEEDBACK = """WITH costs AS (
    SELECT chat_id,reply_message_id AS mid,
           CASE WHEN count(cost_usd)=count(*) THEN sum(cost_usd) END AS cost
    FROM llm_traces WHERE chat_id=%s AND kind='persona' AND reply_message_id=ANY(%s)
    GROUP BY chat_id,reply_message_id
), feedback AS (
    SELECT e.chat_id,e.target,e.actor,e.signal
    FROM jarvis_social_events e
    JOIN jarvis_style_members s ON s.chat_id=e.chat_id AND s.user_id=e.actor
    JOIN messages m ON m.id=e.source_row AND m.chat_id=e.chat_id AND m.message_id=e.target
    WHERE e.owner_id=0 AND m.user_id=0 AND m.name='Jarvis'
      AND e.at_time>=s.since AND e.at_time<=now()
      AND e.signal IN ('liked','laugh','cool','stop')
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
          WHERE p.chat_id=e.chat_id AND p.user_id=e.actor AND disabled)
)
SELECT c.mid,c.cost,f.actor,f.signal FROM costs c LEFT JOIN feedback f
ON f.chat_id=c.chat_id AND f.target=c.mid"""


def quality(review, rows, window):
    from services.jarvis_humor import vote_result, continued_targets
    costs = {}
    votes = defaultdict(lambda: defaultdict(set))
    for mid, cost, actor, signal in rows:
        costs[mid] = cost
        if actor is not None:
            votes[mid][actor].add(signal)
    replies = {mid: (sent, text) for uid, sent, mid, _, text in window if not uid}
    echoes = set()
    seen = set()
    continued = []
    for uid, sent, mid, reply, text in reversed(window):
        if not uid and text:
            line = " ".join(text.casefold().split())
            if line in seen:
                echoes.add(mid)
            seen.add(line)
        if uid > 0 and reply in replies and timedelta() <= sent-replies[reply][0] <= timedelta(minutes=10):
            continued.append((reply, replies[reply][1], uid, text, True))
    pickups = continued_targets(continued)[1]
    lines = ["Ответы текущей версии по фактической длине. Без оценки — отдельно."]
    for large, label in ((False, "До 7 слов"), (True, "Длиннее")):
        ids = {mid for mid, size in review.targets if size == large}
        if not ids:
            lines.append(label + " · нет сцен")
            continue
        rated = ids.intersection(votes)
        results = [vote_result(votes[mid]) for mid in rated]
        stopped = sum(any("stop" in signals for signals in votes[mid].values()) for mid in rated)
        known = [costs[mid] for mid in ids if costs.get(mid) is not None]
        price = f"${sum(known):.5f} за {len(known)}/{len(ids)}" if known else "нет данных"
        lines.append(f"{label} · всего {len(ids)}, без оценки {len(ids)-len(rated)}, "
                     f"поддержали минимум двое {sum(win for _,win in results)}, "
                     f"негатив {sum(bad for bad,_ in results)} (стоп {stopped}), "
                     f"возможных продолжений {len(ids & pickups)}, повторов {len(ids & echoes)}, "
                     f"расходы {price}.")
    return "\n".join(lines)


# messages.timestamp is a local timestamp. Match the database session used by WINDOW.
VERSIONS = """SELECT id, created_at::timestamp AS started
    FROM prompt_versions ORDER BY created_at DESC LIMIT 2"""
# Ignore missing or conflicting labels rather than attributing them to the new persona.
LABELS = """SELECT reply_message_id, min(prompt_version) FROM llm_traces
    WHERE chat_id=%s AND kind='persona' AND reply_message_id=ANY(%s)
    GROUP BY reply_message_id HAVING count(prompt_version)=count(*)
    AND min(prompt_version)=max(prompt_version)"""


def version_report(versions, window, labels, feedback):
    from services.jarvis_humor import vote_result
    votes = defaultdict(lambda: defaultdict(set))
    costs = {}
    for mid, cost, actor, signal in feedback:
        costs[mid] = cost
        if actor is not None:
            votes[mid][actor].add(signal)
    replies = {mid: len(text.strip()) for uid, _, mid, _, text in window if uid == 0 and text}
    lines = ["Версии личности · доставленные ответы за последние 30 дней в выборке"]
    for version, _ in versions:
        ids = [mid for mid in replies if labels.get(mid) == version]
        if not ids:
            lines.append(f"V{version} · пока нет ответов")
            continue
        rated = [vote_result(votes[mid]) for mid in ids if mid in votes]
        stops = sum(any("stop" in signals for signals in votes[mid].values()) for mid in ids)
        prices = [costs[mid] for mid in ids if costs.get(mid) is not None]
        price = f"${sum(prices)/len(prices):.5f} за ответ ({len(prices)}/{len(ids)})" if prices else "цена неизвестна"
        lines.append(f"V{version} · ответов {len(ids)}, медиана {median(replies[mid] for mid in ids):g} зн., "
                     f"оценили {len(rated)}, поддержали двое или больше {sum(win for _, win in rated)}, "
                     f"негатив {sum(bad for bad, _ in rated)} (стоп {stops}), {price}.")
    lines.append("Учитываю до 500 знаков на ответ. Длина сама по себе не измеряет юмор.")
    return "\n".join(lines)


async def evaluate(sql, chat):
    from services import jarvis_ballot
    versions = await sql(VERSIONS)
    window = await sql(voice.WINDOW, (chat,))
    ids = [row[2] for row in window if row[0] == 0]
    labels = dict(await sql(LABELS, (chat, ids))) if ids else {}
    version_ids = {v for v, _ in versions}
    selected = [mid for mid, label in labels.items() if label in version_ids]
    feedback = await sql(FEEDBACK, (chat, selected)) if selected else []
    version, start = versions[0] if versions else (None, None)
    current = [row for row in window if start and row[1] >= start
               and (row[0] > 0 or labels.get(row[2]) == version)]
    review = replace(await asyncio.to_thread(replay, current, voice.approved()), prompt_version=version)
    ballots = await sql(jarvis_ballot.RESULTS, (chat, jarvis_ballot.EDITION, len(jarvis_ballot.SCENES)))
    summary = await asyncio.to_thread(quality, review, feedback, current)
    comparison = version_report(versions, window, labels, feedback)
    return review, comparison + "\n\n" + summary, jarvis_ballot.report(ballots)


async def overview(sql, chat):
    review, summary, ballot = await evaluate(sql, chat)
    return "\n\n".join((review.report(), summary, ballot))


async def dashboard(sql, chat):
    from services import jarvis_trials, jarvis_ratings
    review, summary, ballot = await evaluate(sql, chat)
    marks = []
    if review.prompt_version and jarvis_ratings.active(chat):
        marks = await sql(jarvis_ratings.READ, (chat,))
    await jarvis_trials.refresh(sql, chat, review, rated=bool(marks))
    latest = await sql(jarvis_trials.LATEST, (chat,))
    buttons = []
    parts = [review.report(), summary, ballot]
    if review.prompt_version and jarvis_ratings.active(chat):
        parts.append(jarvis_ratings.summary(marks, review.prompt_version))
    if latest:
        text, actions = jarvis_trials.card(latest[0])
        if latest[0][1] == "pending" and latest[0][6] == "scene-v1":
            parts[0] = "🧪 Приоритет у прямых оценок друзей. Одновременно проводится только одна проба."
        if latest[0][1] == "active":
            parts[0] = "🧪 V40 · сравнение во время пробы. Статистика версии включает период до запуска."
        parts.append(text)
        if latest[0][1] == "active" or (latest[0][4] and latest[0][5]):
            parts.append(await jarvis_trials.comparison(sql, chat, latest[0][0]))
        if jarvis_trials.available(chat) or latest[0][1] == "active":
            buttons = actions
    return "\n\n".join(parts), buttons
