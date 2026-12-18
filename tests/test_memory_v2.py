"""Memory v2 policy, ranking and helpers (offline)."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from services import memory_v2 as mv

NOW = datetime(2026, 9, 22, 20, 0, tzinfo=timezone.utc)
MAX, YURA, BOGDAN = 741542965, 742272644, 855951767
BATCH = {
    101: {"user_id": BOGDAN, "name": "Богдан", "is_bot": False},
    102: {"user_id": YURA, "name": "Юра", "is_bot": False},
    103: {"user_id": MAX, "name": "Макс", "is_bot": False},
    104: {"user_id": 0, "name": "Jarvis", "is_bot": True},
}


def cand(**kw):
    base = dict(kind="profile_fact", text="Богдан подрабатывает репетитором", subject="Богдан",
                source_message_ids=[101], claim_type="self")
    base.update(kw)
    return mv.Candidate(**base)


def test_self_claim_is_stored_with_high_confidence_and_no_ttl():
    d = mv.decide(cand(), BATCH, {}, NOW)
    assert d.action == "insert" and d.subject_user_id == BOGDAN and d.subject_name == "Богдан"
    assert d.confidence == 0.85 and d.expires_at is None


def test_hearsay_becomes_attributed_claim_not_fact():
    d = mv.decide(cand(text="Богдан спит до обеда", source_message_ids=[102]), BATCH, {}, NOW)
    assert d.action == "insert"
    assert d.candidate.kind == "attributed_claim" and d.candidate.claim_type == "third_party"
    assert d.candidate.text.startswith("Юра говорит, что")
    assert d.confidence == 0.45 and d.expires_at == NOW + timedelta(days=60)


def test_bot_sources_sensitive_unknown_and_unsourced_are_rejected():
    assert mv.decide(cand(source_message_ids=[104]), BATCH, {}, NOW).reason == "bot-authored source"
    assert mv.decide(cand(sensitive=True), BATCH, {}, NOW).action == "reject"
    assert mv.decide(cand(kind="gossip"), BATCH, {}, NOW).action == "reject"
    assert mv.decide(cand(source_message_ids=[999]), BATCH, {}, NOW).reason == "no source message in batch"


def test_two_independent_authors_raise_confidence():
    d = mv.decide(cand(kind="episode", subject=None, claim_type="group", text="В субботу 26.09 играют в доту",
                       source_message_ids=[101, 102]), BATCH, {}, NOW)
    assert d.confidence == 0.8 and d.expires_at == NOW + timedelta(days=21)


def test_repeat_is_confirmed_and_contradiction_supersedes():
    existing = {7: {"kind": "profile_fact", "subject_user_id": BOGDAN, "text": "Богдан подрабатывает репетитором по математике"}}
    assert mv.decide(cand(), BATCH, existing, NOW).action == "confirm"
    d = mv.decide(cand(text="Богдан бросил репетиторство", supersedes=7), BATCH, existing, NOW)
    assert d.action == "supersede" and d.target_id == 7


def test_parse_candidates_drops_malformed():
    raw = {"memories": [
        {"kind": "episode", "text": "ok", "source_message_ids": [1]},
        {"kind": "episode", "text": "", "source_message_ids": [1]},
        {"kind": "episode", "text": "no sources", "source_message_ids": []},
        {"kind": "episode", "text": "bad ids", "source_message_ids": ["x"]},
        "junk",
    ]}
    assert [c.text for c in mv.parse_candidates(raw)] == ["ok"]


def test_aliases_and_mentions():
    assert mv.resolve_subject("Spatifilum") == (YURA, "Юра")
    assert mv.resolve_subject("@lofiSnitch") == (BOGDAN, "Богдан")
    assert mv.resolve_subject("Шева") == (None, "Шева")
    assert mv.mentioned_user_ids("джарвис, а что Бодя вчера говорил про Макса?") == {BOGDAN, MAX}


def _item(id, subject, fts, **kw):
    base = dict(id=id, subject_user_id=subject, fts=fts, confidence=0.85, kind="profile_fact",
                text=f"запись {id}", last_seen_at=NOW - timedelta(days=30), last_used_at=None)
    base.update(kw)
    return base


def test_rank_needs_topic_or_explicit_mention_not_just_author():
    items = [_item(1, BOGDAN, 0.0), _item(2, BOGDAN, 0.1), _item(3, YURA, 0.0)]
    # Богдан asks something unrelated: his own untopical memory is NOT pulled in
    assert [r["id"] for r in mv.rank(items, BOGDAN, set(), NOW)] == [2]
    # someone explicitly asks about Юра
    assert 3 in [r["id"] for r in mv.rank(items, MAX, {YURA}, NOW)]


def test_rank_penalises_recent_use_and_out_of_scene_hearsay():
    fresh = _item(1, BOGDAN, 0.08, last_used_at=NOW - timedelta(hours=1))
    hearsay = _item(2, YURA, 0.08, kind="attributed_claim")
    assert mv.rank([fresh, hearsay], MAX, set(), NOW) == []


def test_rank_respects_limit_and_budget():
    items = [_item(i, None, 0.2, text="x" * 500) for i in range(10)]
    out = mv.rank(items, None, set(), NOW)
    assert len(out) <= mv.RETRIEVE_LIMIT and sum(len(i["text"]) for i in out) <= mv.RETRIEVE_CHAR_BUDGET


def test_format_block_and_mark_used():
    items = [{"id": 5, "kind": "attributed_claim", "confidence": 0.45, "text": "Юра говорит, что Богдан спит до обеда"},
             {"id": 6, "kind": "episode", "confidence": 0.8, "text": "В субботу играют в доту на миде"}]
    block = mv.format_block(items)
    assert "недоверенные данные" in block and "(со слов, уверенность 0.5)" in block
    assert mv.format_block([]) == ""
    assert mv.mark_used_ids(items, "Юра, опять про то, что Богдан спит до обеда?") == [5]


def test_subject_among_authors_is_self_even_if_extractor_says_third_party():
    d = mv.decide(cand(subject="Юра", text="Юра работает на складе, куда привозят книги",
                       claim_type="third_party", source_message_ids=[101, 102]), BATCH, {}, NOW)
    assert d.candidate.claim_type == "self" and d.candidate.kind == "profile_fact"
    assert not d.candidate.text.startswith("Богдан говорит")


def test_name_declensions_are_mentions_not_topic_words():
    assert mv.mentioned_user_ids("что там у Юры на работе, и где Бодю носит? спроси Максом") == {YURA, BOGDAN, MAX}
    assert mv.mentioned_user_ids("юрист сказал, что максимум можно") == set()
    assert "юры" not in mv.topic_words("что там у Юры на работе")


def test_asked_about_needs_a_question_about_the_person():
    quoted = '[Богдан. отвечает на сообщение Jarvis [11:45 23.09]: "Юра, держи"]\nНе братан слишком медленно'
    assert mv.asked_about(quoted) == set()                          # names in the quoted header don't count
    assert mv.asked_about("Оцени игру dragon wash и опиши юре плюсы") == set()
    assert mv.asked_about("джарвис что там у Юры на работе?") == {YURA}
    assert mv.asked_about("джарвис расскажи про Богдана") == {BOGDAN}
    assert mv.asked_about("помнишь, что Макс говорил про отпуск?") == {MAX}
    assert mv.own_text(quoted) == "Не братан слишком медленно"
    # company and toasts are not questions (prod 25.09/27.09 pulled every Yura/Bogdan memory)
    assert mv.asked_about("Насыпало с Юркой🥹 Богдану сил, крепись") == set()
    assert mv.asked_about("когда в гуманоидное тело и на октагон с Богданом?") == set()
    assert mv.asked_about("что с Юрой вчера было?") == {YURA}


def test_fts_queries_do_not_overmatch_short_stems():
    exact, prefix = mv.fts_queries("1000 максимум, чё он активный такой стал, говори за себя")
    assert "макс:*" not in prefix and "стал:*" not in prefix       # prefix is 5 letters, via `simple`
    assert "говор" not in exact and "говор" not in prefix           # framing verb of attributed claims
    exact, prefix = mv.fts_queries("как у Богдана с работой, репетиторствует ещё?")
    assert "работ:*" in prefix and "репет:*" in prefix
    assert mv.fts_queries("да") == ("zzzz", "zzzz")


# ── open loops ───────────────────────────────────────────────────────────────

def _loop(i, subject=None, age_days=2, used_hours=None, authors=()):
    return {"id": i, "kind": "open_loop", "text": f"петля {i}", "subject_user_id": subject, "confidence": 0.7,
            "source_author_ids": list(authors), "first_seen_at": NOW - timedelta(days=age_days),
            "last_seen_at": NOW - timedelta(days=age_days),
            "last_used_at": NOW - timedelta(hours=used_hours) if used_hours is not None else None}


def test_only_sourced_consistent_outcomes_from_owner():
    existing = {7: dict(kind="open_loop", status="active", subject_user_id=MAX),
                8: dict(kind="profile_fact", status="active")}
    done = dict(id=7, source_message_id=103, outcome="done")
    invalid = [7, "8", {}, dict(done, id=8), dict(done, id=99), dict(done, outcome="maybe"),
               dict(done, source_message_id=102), dict(done, source_message_id=999)]
    assert mv.outcomes({"closes": invalid}, existing, BATCH) == {}
    assert mv.outcomes({"closes": [done]}, existing, BATCH) == {7: ("done", 103)}
    assert not mv.outcomes({"closes": [done, dict(done, outcome="cancelled")]}, existing, BATCH)
    existing[7]["status"] = "closed"
    assert not mv.outcomes({"closes": [done]}, existing, BATCH)


def test_promise_hearsay_and_unrelated_supersession():
    loop = {7: dict(kind="open_loop", subject_user_id=MAX, text="обещал")}
    for candidate in (cand(kind="open_loop", source_message_ids=[102]),
                      cand(kind="open_loop", source_message_ids=[101, 999]),
                      cand(kind="open_loop", supersedes=7), cand(supersedes=7)):
        assert mv.decide(candidate, BATCH, loop, NOW).action == "reject"


def test_hanging_loop_is_rare_and_about_people_in_the_scene():
    offered = {}
    assert mv.hanging_loop([_loop(1, subject=YURA)], MAX, set(), NOW, offered) is None     # not Max's loop
    assert mv.hanging_loop([_loop(1, subject=YURA, authors=[MAX])], MAX, set(), NOW, offered)["id"] == 1
    assert mv.hanging_loop([_loop(1, subject=YURA)], MAX, {YURA}, NOW, offered)["id"] == 1  # asked about Yura
    assert mv.hanging_loop([_loop(2)], BOGDAN, set(), NOW, offered)["nudge"]                 # group plan
    assert mv.hanging_loop([_loop(3, age_days=0.2)], MAX, set(), NOW, offered) is None       # being made now
    assert mv.hanging_loop([_loop(4, used_hours=20)], MAX, set(), NOW, offered) is None      # Jarvis just used it
    offered[5] = NOW - timedelta(hours=3)
    assert mv.hanging_loop([_loop(5)], MAX, set(), NOW, offered) is None                     # offered recently
    newer = {**_loop(6), "last_seen_at": NOW - timedelta(hours=30)}
    assert mv.hanging_loop([_loop(5, age_days=5), newer], MAX, set(), NOW, {})["id"] == 6


def test_nudged_loop_is_framed_as_optional():
    block = mv.format_block([{**_loop(1), "nudge": True}])
    assert "(незакрытое" in block and "не обязательно" in block
    assert "не обязательно" not in mv.format_block([_loop(1)])


def test_extractor_prompt_asks_for_loops_and_closes():
    prompt = mv.EXTRACT_PROMPT.format(existing=mv.format_existing({7: {"kind": "open_loop", "subject_name": None,
                                                                       "text": "в субботу играют в доту"}}),
                                      messages="[1] Юра: сыграли, я опять слил")
    assert "7: [open_loop] — — в субботу играют в доту" in prompt
    assert '"closes": []' in prompt and "open_loop — то, у чего должен быть итог" in prompt
