"""One week of explicit feedback. Only fixed labels may reach the prompt."""
import re
from collections import defaultdict
from dataclasses import dataclass

RECENT = """SELECT e.target,e.actor,e.signal,left(m.message_text,500)
    FROM jarvis_social_events e JOIN messages m
      ON m.id=e.source_row AND m.chat_id=e.chat_id AND m.message_id=e.target
    WHERE e.chat_id=%s AND e.owner_id=0 AND m.user_id=0 AND m.name='Jarvis'
      AND e.at_time>now()-interval '7 days' AND e.signal IN ('laugh','cool','stop')
      AND EXISTS (SELECT 1 FROM llm_traces t WHERE t.chat_id=e.chat_id
                  AND t.reply_message_id=e.target AND t.kind='persona')
    ORDER BY e.at_time DESC LIMIT 600"""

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

    def hint(self):
        if self.rest:
            return "Дай отдохнуть этим приёмам юмора — " + ", ".join(self.rest) + "."
        if self.repeats:
            return "Повторный заход не зашёл. Избегай прежних формулировок и концовок."
        if self.favorite:
            return "Если уже шутят, иногда уместен приём «" + self.favorite + "». Не повторяй старую шутку."
        return ""

    def report(self):
        return (f"Юмор за 7 дней · ответов с явным сигналом {self.replies}\n"
                f"Рассмешили хотя бы двоих — {self.shared}\n"
                f"Повторы с негативом — {self.repeats}\n"
                f"На паузе — {', '.join(self.rest) or 'пока ничего'}\n"
                f"Подхватили — {self.favorite or 'мало данных'}\n"
                "Приёмы определяю по словам. Молчание не учитываю.")


def review(rows):
    votes = defaultdict(lambda: defaultdict(set))
    lines = {}
    for target, actor, signal, line in rows:
        votes[target][actor].add(signal)
        lines[target] = (line or "").casefold()
    rejected = defaultdict(set)
    wins = defaultdict(set)
    repeats = defaultdict(set)
    shared = 0
    for target, voters in votes.items():
        line = lines[target]
        bad = any(s & {"cool", "stop"} for s in voters.values())
        laughs = sum(s == {"laugh"} for s in voters.values())
        shared += laughs >= 2
        if bad:
            words = re.findall(r"[а-яёa-z]+", line)
            for triple in zip(words, words[1:], words[2:]):
                if sum(map(len, triple)) >= 14:
                    repeats[triple].add(target)
        for label, pattern in STYLES.items():
            if re.search(pattern, line):
                if bad:
                    rejected[label].add(target)
                elif laughs >= 2:
                    wins[label].add(target)
    rest = tuple(k for k in STYLES if len(rejected[k]) >= 2)
    favorite = max((k for k in STYLES if len(wins[k]) >= 2 and not rejected[k]),
                   key=lambda k: len(wins[k]), default="")
    recurring = set().union(*(ids for ids in repeats.values() if len(ids) >= 2))
    return Review(len(lines), shared, len(recurring), rest, favorite)


async def read(sql, chat):
    return review(await sql(RECENT, (chat,)))
