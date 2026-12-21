"""One revisable reason per member and delivered persona reply. No copied chat text."""
from collections import Counter, defaultdict
import os


def active(chat):
    from services import jarvis_style
    from services.ai_budget import enabled
    return (enabled("HUMOR") and jarvis_style.active(chat)
            and os.getenv("JARVIS_RATINGS", "1").lower() in {"1", "true", "on", "yes"})


LABELS = {
    "hit": "😂 Зашло", "cringe": "🤡 Кринж", "long": "🥱 Затянул",
    "repeat": "🔁 Повтор", "personal": "😬 Наезд", "timing": "⏱ Не к месту",
    "fact": "🧠 Ошибка в фактах",
}
SUGGESTIONS = {
    "hit": "Посмотреть, какую деталь друзья подхватили. Не копировать саму шутку.",
    "cringe": "Проверить, не пришлось ли объяснять шутку или придумывать повод для неё.",
    "long": "Сравнить с вариантом без последней фразы.",
    "repeat": "Проверить, не вернулся ли Джарвис к уже закрытой теме.",
    "personal": "Перенести шутку с человека на ситуацию или на самого Джарвиса.",
    "timing": "Проверить, стоило ли просто помочь или промолчать.",
    "fact": "Сверить утверждение с источником. Голос сам по себе не доказывает ошибку.",
}

SCHEMA = """CREATE TABLE IF NOT EXISTS jarvis_reply_ratings (
    chat_id bigint, user_id bigint, target bigint, source bigint NOT NULL, reason text NOT NULL,
    changed timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(chat_id,user_id,target),
    FOREIGN KEY(chat_id,user_id) REFERENCES jarvis_style_members ON DELETE CASCADE,
    FOREIGN KEY(chat_id,source) REFERENCES jarvis_style_samples ON DELETE CASCADE)"""

# The source is the participant's original message, not the command or the voter.
ELIGIBLE = """SELECT m.chat_id,m.message_id AS target,s.message_id AS source,
       min(t.prompt_version) AS version
    FROM messages m
    JOIN jarvis_style_samples s ON s.chat_id=m.chat_id AND s.message_id=m.reply_to_message_id
    JOIN messages original ON original.chat_id=s.chat_id AND original.user_id=s.user_id
         AND original.message_id=s.message_id
    JOIN llm_traces t ON t.chat_id=m.chat_id AND t.reply_message_id=m.message_id AND t.kind='persona'
    WHERE m.chat_id=%s AND m.user_id=0 AND m.name='Jarvis'
      AND s.sent BETWEEN now()-interval '30 days' AND now()
      AND m.timestamp BETWEEN localtimestamp-interval '30 days' AND localtimestamp
      AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p WHERE p.chat_id=s.chat_id
                      AND p.user_id=s.user_id AND p.disabled)
    GROUP BY m.chat_id,m.message_id,s.message_id
    HAVING min(t.prompt_version)=max(t.prompt_version) AND count(t.prompt_version)=count(*)"""
ONE = f"""SELECT e.target,e.source,v.user_id FROM ({ELIGIBLE}) e
    JOIN jarvis_style_members v ON v.chat_id=e.chat_id AND v.user_id=%s
    WHERE e.target=%s AND NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
        WHERE p.chat_id=v.chat_id AND p.user_id=v.user_id AND p.disabled)"""
SAVE = f"""INSERT INTO jarvis_reply_ratings(chat_id,user_id,target,source,reason)
    SELECT %s,user_id,target,source,%s FROM ({ONE}) allowed
    ON CONFLICT(chat_id,user_id,target) DO UPDATE SET reason=excluded.reason,
    changed=CASE WHEN jarvis_reply_ratings.reason=excluded.reason THEN jarvis_reply_ratings.changed ELSE now() END
    RETURNING reason"""
REMOVE = "DELETE FROM jarvis_reply_ratings WHERE chat_id=%s AND user_id=%s AND target=%s RETURNING reason"
READ = f"""SELECT e.version,e.target,r.reason,count(*),max(r.changed)
    FROM jarvis_reply_ratings r JOIN ({ELIGIBLE}) e USING(chat_id,target,source)
    WHERE NOT EXISTS (SELECT 1 FROM jarvis_social_prefs p
        WHERE p.chat_id=r.chat_id AND p.user_id=r.user_id AND p.disabled)
    GROUP BY e.version,e.target,r.reason ORDER BY max(r.changed) DESC,e.target DESC,r.reason"""


async def rate(sql, chat, user, data):
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "jrate" or not parts[1].isascii() or not parts[1].isdigit() or len(parts[1]) > 18:
        return "Некорректная кнопка."
    target, reason = int(parts[1]), parts[2]
    if reason == "clear":
        removed = await sql(REMOVE, (chat, user, target))
        return "Твоя оценка снята." if removed else "У тебя нет оценки."
    if reason not in LABELS:
        return "Неизвестная оценка."
    if not await sql(SAVE, (chat, reason, chat, user, target)):
        return "Ответ недоступен или участие отключено."
    return "Твоя оценка — " + LABELS[reason]


def summary(rows, version):
    counts = Counter(reason for v, _, reason, _, _ in rows if v == version and reason in LABELS)
    if not counts:
        return f"V{version} · пока нет оценок через /rate."
    marks = " · ".join(f"{LABELS[key]} ×{n}" for key, n in counts.most_common())
    return f"V{version} · /rate по разным ответам\n{marks}\nПричины и ссылки — /humor review."


def report(rows, chat, page=1):
    grouped = defaultdict(Counter)
    totals = defaultdict(Counter)
    for version, mid, reason, count, _ in rows:
        if reason in LABELS:
            grouped[version, mid][reason] += count
            totals[version][reason] += 1
    if not grouped:
        return "Пока нет оценок. Ответьте /rate на реплику Джарвиса в группе."
    offset = (page-1)*6
    items = list(grouped.items())[offset:offset+6]
    if not items:
        return "Такой страницы нет. Открой /humor review."
    lines = ["Разбор за 30 дней · число голосов по каждому ответу"]
    for (version, mid), reasons in items:
        link = f"https://t.me/c/{str(chat)[4:]}/{mid}"
        marks = " · ".join(f"{LABELS[key]} ×{n}" for key, n in reasons.items())
        lines.append(f'<a href="{link}">V{version} · #{mid}</a> — {marks}')
    current = items[0][0][0]
    repeated = [(key, n) for key, n in totals[current].most_common() if n >= 2]
    if repeated:
        lines.append(f"V{current} · отмечено на разных ответах")
        for key, n in repeated:
            lines.append(f"{LABELS[key]} ×{n}. {SUGGESTIONS[key]}")
    if offset + len(items) < len(grouped):
        lines.append(f"Дальше — /humor review {page+1}")
    lines.append("Разбор не меняет настройки.")
    return "\n".join(lines)
