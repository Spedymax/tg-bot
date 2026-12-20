"""V40. Replay a bounded writing change locally. No generated replies, no writes."""
from dataclasses import dataclass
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

    @property
    def enough(self):
        return self.authors >= 2 and self.days >= 2 and self.changed >= 5

    def report(self):
        lines = ["🧪 V40 · длина шутки за 30 дней",
                 f"Реплик участников — {self.samples}. Сцен с изменением подсказки — {self.changed} "
                 f"(авторов — {self.authors}, дней — {self.days}).",
                 f"Медиана у участников — {self.typical:g} слов. Ответов длиннее семи слов — {self.long}."]
        if voice.compact_enabled():
            lines.append("Включён compact. Для отката убрать JARVIS_VOICE_VARIANT и перезапустить.")
        elif not self.enough:
            lines.append("Мало данных. Нужны ответы двум участникам, минимум пять сцен за два разных дня.")
        elif self.typical <= 4 and self.long * 2 > self.changed:
            lines.append("Предлагаю проверить compact. Для коротких разговоров попросить отвечать "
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
        long += int(len(style.WORDS.findall(text)) > 7)
    return Review(len(lengths), len(users), len(days), changed, long, median(lengths) if lengths else 0)
