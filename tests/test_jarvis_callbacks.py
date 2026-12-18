from datetime import datetime, timedelta, timezone

import pytest

from services import jarvis_callbacks as callbacks

NOW = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)


def line(mid, uid, text, minutes=0, reply=None):
    return uid, NOW + timedelta(minutes=minutes), text, mid, reply


A = line(1, 10, "ранний доступ сегодня лобби")
B = line(2, 20, "опять ранний доступ", 2, 1)
C = line(3, 30, "открыли лобби ранний доступ", 150)
D = line(4, 20, "ранний доступ", 1440 * 8, 3)


def test_return_with_topic_then_direct_reply_and_revocation():
    chain, = callbacks.find([D, C, B, A])
    assert (chain.origin, chain.pickup, chain.returns) == (1, 2, (3, 4))
    assert (chain.phrase, chain.days, chain.authors) == ("ранний доступ", 2, 3)
    assert callbacks.find([A, B, D])[0].returns == ()
    assert not callbacks.find([A, C, D])
    assert callbacks.find([A, B, C])[0].days == 1
    assert "в разные дни" in callbacks.report([chain])


@pytest.mark.parametrize("other", [
    line(2, 10, "ещё ранний доступ", 1, 1),
    line(2, 0, "ещё ранний доступ", 1, 1),
    line(2, 20, "ранний доступ сегодня лобби", 1),
    line(2, 20, "хватит ранний доступ", 1, 1),
    line(2, 20, "ещё ранний доступ", 11, 1),
])
def test_no_pickup(other):
    assert not callbacks.find([A, other])


def test_midnight_and_unrelated_repetitions():
    a, b = [(u, t + timedelta(hours=13, minutes=59), *rest) for u, t, *rest in (A, B)]
    chain, = callbacks.find([a, b])
    assert chain.days == 1 and not chain.returns
    assert not callbacks.find([A, B, line(3, 30, "ранний доступ к игре", 2000)])[0].returns
    assert not callbacks.find([A, B, line(3, 30, "ранний доступ лобби", 40, 2)])[0].returns


def test_overlapping_phrases_count_once():
    chain, = callbacks.find([line(1, 10, "ну низкий ключ"), line(2, 20, "ну низкий ключ", 1, 1)])
    assert chain.phrase == "ну низкий ключ"
