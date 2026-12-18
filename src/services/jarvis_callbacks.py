"""Reconstruct possible running jokes from the consent-filtered style window."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from services.jarvis_style import COMMON, WORDS, usable

PICKUP = timedelta(minutes=10)
BREAK = timedelta(hours=1)
FILLERS = COMMON | set("братан братик блять бля сука давай может сейчас потом знаю нормально "
                       "будем так вот хорошо очень значит короче просто типа типо".split())


@dataclass(frozen=True)
class Hit:
    actor: int
    sent: datetime
    mid: int
    reply: int | None
    words: tuple


@dataclass(frozen=True)
class Chain:
    phrase: str
    origin: int
    pickup: int
    returns: tuple
    days: int
    authors: int
    last: datetime


def _context(words, phrase):
    return {word for word in words if len(word) >= 4 and word not in FILLERS and word not in phrase}


def _chain(phrase, hits):
    # A repeated phrase needs another speaker in the same conversation first.
    start = None
    for i, (a, b) in enumerate(zip(hits, hits[1:])):
        if (a.actor != b.actor and b.sent - a.sent <= PICKUP
                and (b.reply == a.mid or b.words != a.words)):
            start = i
            break
    if start is None:
        return None
    first, second = hits[start:start + 2]
    context = _context(first.words + second.words, phrase)
    evidence = [first, second]
    sources = {first.mid, second.mid}
    previous = second
    for item in hits[start + 2:]:
        # Midnight alone doesn't make a second episode. Nor does an echo
        # without either a reply link or a separate topical cue.
        if (item.sent - previous.sent >= BREAK and
                (item.reply in sources or
                 (item.words not in (first.words, second.words, previous.words)
                  and context.intersection(item.words)))):
            evidence.append(item)
            sources.add(item.mid)
        previous = item
    days = {hit.sent.astimezone(timezone.utc).date() for hit in evidence[1:]}
    return Chain(" ".join(phrase), first.mid, second.mid,
                 tuple(h.mid for h in evidence[2:]), len(days),
                 len({h.actor for h in evidence}), evidence[-1].sent)


def find(rows):
    by_phrase = defaultdict(list)
    for uid, sent, text, mid, reply in sorted(rows, key=lambda row: (row[1], row[3])):
        if uid <= 0 or not usable(text):
            continue
        words = tuple(WORDS.findall(text.casefold()))
        hit = Hit(uid, sent, mid, reply, words)
        for size in (2, 3):
            for phrase in set(zip(*(words[n:] for n in range(size)))):
                if any(len(w) >= 4 and w not in FILLERS for w in phrase):
                    by_phrase[phrase].append(hit)
    # Prefer the best-supported phrase when the same pair shares several n-grams.
    best = {}
    for phrase, hits in by_phrase.items():
        if len(hits) < 2:
            continue
        chain = _chain(phrase, hits)
        if chain:
            key = chain.origin, chain.pickup
            rank = (chain.days, len(chain.returns), len(phrase), chain.phrase)
            if key not in best or rank > best[key][0]:
                best[key] = rank, chain
    return sorted((entry[1] for entry in best.values()),
                  key=lambda c: (c.days, len(c.returns), c.last, c.phrase), reverse=True)


def report(chains):
    local = sum(not c.returns for c in chains)
    later = sum(bool(c.returns) and c.days == 1 for c in chains)
    shared = len(chains) - local - later
    lines = [f"Подхваты — {local} · вернулись в тот же день — {later} · в другие дни — {shared}"]
    for c in chains[:4]:
        label = "в разные дни" if c.days > 1 else "в тот же день" if c.returns else "один разговор"
        lines.append(f"«{c.phrase}» · {label} · авторов {c.authors} · возвратов {len(c.returns)}")
    if chains:
        lines.append("Это совпадения для проверки. Удачность шутки не оценивал.")
    return "\n".join(lines)
