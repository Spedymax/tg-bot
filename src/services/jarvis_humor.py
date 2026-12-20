"""One week of explicit feedback. Only fixed labels may reach the prompt."""
import re
from collections import defaultdict
from dataclasses import dataclass

RECENT = """(SELECT e.target,e.actor,
    CASE WHEN e.signal='stop' AND e.at_time<=now()-interval '24 hours'
         THEN 'cool' ELSE e.signal END,left(m.message_text,500)
    FROM jarvis_social_events e JOIN messages m
      ON m.id=e.source_row AND m.chat_id=e.chat_id AND m.message_id=e.target
    WHERE e.chat_id=%s AND e.owner_id=0 AND m.user_id=0 AND m.name='Jarvis'
      AND e.at_time>now()-interval '7 days' AND e.signal IN ('laugh','liked','cool','stop')
      AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=e.chat_id
                  AND t.reply_message_id=e.target AND t.kind='persona')
    ORDER BY e.at_time DESC LIMIT 600)
    UNION ALL
    (SELECT m.message_id,NULL::bigint,'recent',left(m.message_text,500)
     FROM messages m WHERE m.chat_id=%s AND m.user_id=0 AND m.name='Jarvis'
       AND m.timestamp>localtimestamp-interval '7 days'
       AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=m.chat_id
                   AND t.reply_message_id=m.message_id AND t.kind='persona')
     ORDER BY m.timestamp DESC,m.id DESC LIMIT 3)"""

STYLES = {
    "самоирония про ИИ": r"\b(?:мои процессоры|мои алгоритмы|моя нейросеть|я (?:же )?(?:бот|ии)|мой код)\b",
    "отсылка к прошлому": r"\b(?:помнишь|помните|как в прошлый раз|снова в эфире|в предыдущих сериях)\b",
    "псевдоновости": r"\b(?:срочные новости|источники сообщают|сенсация|спецвыпуск)\b",
    "шуточный вердикт": r"\b(?:вердикт|суд постановил|приговор|объявляю виновным)\b",
}


@dataclass(frozen=True)
class Review:
    replies: int
    shared: int
    repeats: int
    rest: tuple
    favorite: str
    vary: tuple
    stopped: bool

    def hint(self):
        if self.stopped and not self.rest:
            return "Попросили прекратить шутку. Не продолжай её и не возвращайся к ней."
        if self.rest:
            return "Дай отдохнуть этим приёмам юмора — " + ", ".join(self.rest) + "."
        if self.repeats:
            return "Повторный заход не зашёл. Избегай прежних формулировок и концовок."
        if self.vary:
            return "Три ответа подряд с одним приёмом. Сейчас пропусти его — " + ", ".join(self.vary) + "."
        if self.favorite:
            return "Если уже шутят, иногда уместен приём «" + self.favorite + "». Не повторяй старую шутку."
        return ""

    def report(self):
        return (f"Юмор за 7 дней · ответов с явным сигналом {self.replies}\n"
                f"Поддержали хотя бы двое — {self.shared}\n"
                f"Повторы с негативом — {self.repeats}\n"
                f"Стоп за 24 часа — {'да' if self.stopped else 'нет'}\n"
                f"Трижды подряд — {', '.join(self.vary) or 'нет'}\n"
                f"На паузе — {', '.join(self.rest) or 'пока ничего'}\n"
                f"Подхватили — {self.favorite or 'мало данных'}\n"
                "Приёмы определяю по словам. Молчание не учитываю.")


def vote_result(voters):
    """Combine channels per person. A negative signal vetoes a shared win."""
    bad = any(s & {"cool", "stop"} for s in voters.values())
    shared = not bad and sum(bool(s & {"laugh", "liked"}) for s in voters.values()) >= 2
    return bad, shared


def techniques(text):
    return tuple(label for label, pattern in STYLES.items() if re.search(pattern, text, re.I))


def review(rows):
    recent = {}
    votes = defaultdict(lambda: defaultdict(set))
    lines = {}
    for target, actor, signal, line in rows:
        if signal == "recent":
            recent[target] = (line or "").casefold()
            continue
        if signal not in {"laugh", "liked", "cool", "stop"}:
            continue
        votes[target][actor].add(signal)
        lines[target] = (line or "").casefold()
    rejected = defaultdict(set)
    wins = defaultdict(set)
    repeats = defaultdict(set)
    shared = 0
    stopped = False
    paused = set()
    for target, voters in votes.items():
        line = lines[target]
        bad, won = vote_result(voters)
        stop = any("stop" in s for s in voters.values())
        stopped |= stop
        shared += won
        if bad:
            words = re.findall(r"[а-яёa-z]+", line)
            for triple in zip(words, words[1:], words[2:]):
                if sum(map(len, triple)) >= 14:
                    repeats[triple].add(target)
        for label in techniques(line):
            if stop:
                paused.add(label)
            if bad:
                rejected[label].add(target)
            elif won:
                wins[label].add(target)
    rest = tuple(k for k in STYLES if k in paused or len(rejected[k]) >= 2)
    favorite = max((k for k in STYLES if len(wins[k]) >= 2 and not rejected[k]),
                   key=lambda k: len(wins[k]), default="")
    recurring = set().union(*(ids for ids in repeats.values() if len(ids) >= 2))
    vary = tuple(label for label, pattern in STYLES.items()
                 if len(recent) == 3 and all(re.search(pattern, line) for line in recent.values()))
    return Review(len(lines), shared, len(recurring), rest, favorite, vary, stopped)


async def read(sql, chat, user=None):
    rows = await sql(RECENT, (chat, chat))
    # Keep the admin report complete. A personal stop must not instruct
    # another participant's model turn to stop joking for the whole day.
    if user is None:
        return review(rows)
    # Don't accidentally turn a stopped joke into a win by removing only
    # the negative vote and keeping the laughter on that same message.
    blocked = {target for target, actor, signal, _ in rows if signal == "stop" and actor != user}
    return review(row for row in rows if row[0] not in blocked or row[2] == "recent"
                  or (row[1] == user and row[2] == "stop"))


# Determine adjacency before filtering consent. An excluded message in between
# must not make a later laugh appear to be a response to the bot.
CONTEXT = """WITH ordered AS (
    SELECT id,chat_id,user_id,message_id,reply_to_message_id,timestamp,
           lag(message_id) OVER (ORDER BY timestamp,id) AS prev
    FROM messages WHERE chat_id=%s AND timestamp>localtimestamp-interval '7 days'
)
SELECT j.message_id, left(j.message_text,500), u.user_id, u.message_text,
       o.reply_to_message_id IS NOT NULL
FROM ordered o JOIN jarvis_style_samples s USING(chat_id,user_id,message_id)
JOIN messages u ON u.id=o.id
JOIN messages j ON j.chat_id=o.chat_id AND j.user_id=0 AND j.name='Jarvis'
    AND j.message_id=coalesce(o.reply_to_message_id,o.prev)
WHERE o.user_id>0 AND o.timestamp>=j.timestamp
  AND o.timestamp-j.timestamp<=CASE WHEN o.reply_to_message_id IS NULL
      THEN interval '45 seconds' ELSE interval '10 minutes' END
  AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p WHERE p.chat_id=o.chat_id
                  AND p.user_id=o.user_id AND p.disabled)
  AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=j.chat_id
              AND t.reply_message_id=j.message_id AND t.kind='persona')
ORDER BY o.timestamp DESC,o.id DESC LIMIT 600"""


def continued_targets(rows):
    from services import jarvis_personality as social, jarvis_style as style
    from services.jarvis_callbacks import FILLERS

    nearby, continued = set(), set()
    for target, joke, uid, text, direct in rows:
        if uid <= 0 or not style.usable(text) or social.STOP.search(text) or social.DISLIKE.search(text):
            continue
        if not direct:
            if social.LAUGH.search(text):
                nearby.add(target)
            continue
        # A reply needs a shared phrase and an added detail, not a verbatim echo.
        original = style.WORDS.findall((joke or "").casefold())
        reply = style.WORDS.findall(text.casefold())
        pairs = set(zip(original, original[1:])) & set(zip(reply, reply[1:]))
        if (any(len(w) >= 4 and w not in FILLERS for pair in pairs for w in pair)
                and any(len(w) >= 4 and w not in FILLERS and not social.LAUGH.search(w)
                        for w in set(reply) - set(original))):
            continued.add(target)
    return nearby, continued


def context_report(rows):
    nearby, continued = continued_targets(rows)
    return (f"Наблюдение за 7 дней · возможных продолжений — {len(continued)}\n"
            f"Смех рядом без ответа — {len(nearby)}. Оба показателя вне голосования.")


# Only the private admin report reads the full denominator. Limit complete
# replies before joining votes so multiple channels can't evict another reply.
BREAKDOWN = """WITH replies AS (
    SELECT m.id, m.chat_id, m.message_id, left(m.message_text,500) AS line,
           m.timestamp AT TIME ZONE 'UTC' AS sent
    FROM messages m
    WHERE m.chat_id=%s AND m.user_id=0 AND m.name='Jarvis'
      AND m.timestamp > (now() AT TIME ZONE 'UTC')-interval '7 days'
      AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=m.chat_id
                  AND t.reply_message_id=m.message_id AND t.kind='persona')
    ORDER BY m.timestamp DESC,m.id DESC LIMIT 600)
    SELECT r.message_id,r.sent,r.line,e.actor,e.signal,e.at_time
    FROM replies r LEFT JOIN jarvis_social_events e
      ON e.chat_id=r.chat_id AND e.target=r.message_id AND e.source_row=r.id
      AND e.owner_id=0 AND e.signal IN ('laugh','liked','cool','stop')
      AND e.at_time>now()-interval '7 days'
    ORDER BY r.sent,r.id"""


def breakdown(rows):
    sent, labels, negative_at = {}, {}, {}
    votes = defaultdict(lambda: defaultdict(set))
    for target, stamp, text, actor, signal, when in rows:
        if target not in sent:
            sent[target] = stamp
            labels[target] = techniques(text or "") or ("без метки",)
        if actor is None:
            continue
        votes[target][actor].add(signal)
        # Personal stops are not evidence of two separate failed jokes.
        if signal == "cool":
            negative_at[target] = min(negative_at.get(target, when), when)

    lines = [f"Ответы Джарвиса за неделю — {len(sent)}" + (" (последние 600)" if len(sent) == 600 else ""),
             "Всего / оценили / поддержали двое или больше / негатив"]
    for label in (*STYLES, "без метки"):
        matches = {mid for mid in sent if label in labels[mid]}
        rated = matches.intersection(votes)
        results = [vote_result(votes[mid]) for mid in rated]
        lines.append(f"{label} — {len(matches)} / {len(rated)} / "
                     f"{sum(win for _, win in results)} / {sum(bad for bad, _ in results)}")
        negatives = sorted(negative_at[mid] for mid in matches if mid in negative_at)
        if label == "без метки" or len(negatives) < 2:
            continue
        # Compare actual send times around the second negative vote, not the
        # time the second joke was posted. Late feedback must not move replies.
        cutoff = negatives[1]
        before = [mid for mid in sent if sent[mid] <= cutoff][-3:]
        after = [mid for mid in sent if sent[mid] > cutoff][:3]
        if before and after:
            lines.append(f"  До второго минуса — {len(matches.intersection(before))} из {len(before)}, "
                         f"после — {len(matches.intersection(after))} из {len(after)}.")
        else:
            lines.append("  Пока мало ответов для сравнения до и после второго минуса.")
    lines.append("Один ответ может содержать несколько приёмов. Без метки — приём не распознан.")
    return "\n".join(lines)
