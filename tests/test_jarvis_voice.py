from datetime import datetime, timedelta, timezone
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from config.settings import Settings
from handlers import moltbot_handlers as molt
from services import jarvis_personality as social, jarvis_voice as voice

CHAT = Settings.CHAT_IDS["main"]
NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
TEXT = "пошути, мы выиграли файт с одним fps"
STATE = replace(social.derive([], 1, NOW), voice_mode="inject")


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for name, value in dict(PERSONALITY="inject", PERSONALITY_CHAT_ID=str(CHAT),
                            HUMOR="1", STYLE="shadow", VOICE="inject",
                            VOICE_MOVES="tech, mix, logistics, произвольный текст").items():
        monkeypatch.setenv("JARVIS_" + name, value)


@pytest.mark.parametrize("line,move", [
    (TEXT, "tech"), ("прикол, заказал стол и приехала ножка", "logistics"),
    ("патч прям game changer 😈", "mix"),
    ("короче там", None), ("подскажи, как поднять fps 😈", None),
    ("без рофлов, катка 😈", None), ("пошути про игру, стоп", None),
    ("купил стол", None), ("катка ХАХАХАХА", None),
])
def test_one_fixed_move(line, move):
    hint = voice.cue(STATE, line, [])
    assert [name for name, cue in voice.MOVES.items() if cue in hint] == ([move] if move else [])
    assert line not in hint and "произвольный текст" not in hint


def test_veto_and_preview(monkeypatch, caplog):
    with caplog.at_level("INFO"):
        assert not voice.cue(replace(STATE, voice_mode="shadow"), TEXT, [])
    assert "candidate: tech" in caplog.text and TEXT not in caplog.text
    for changes in (dict(tone="пауза"), dict(mood="тихое"), dict(humor="не повторяй")):
        assert not voice.cue(replace(STATE, **changes), TEXT, [])
    assert not voice.cue(STATE, TEXT, ["Друг: без рофлов"])
    assert not voice.cue(STATE, TEXT, [], blocked=True)
    monkeypatch.delenv("JARVIS_VOICE_MOVES")
    assert not voice.cue(STATE, TEXT, [])


@pytest.mark.asyncio
async def test_prompt_requires_consent_and_two_switches(monkeypatch):
    h = object.__new__(molt.MoltbotHandlers)
    h.db = AsyncMock()
    h.personality = social.PersonalityService(h.db)
    h._retrieve_memory = AsyncMock(return_value="")
    h._mark_memory_used = AsyncMock()
    h._persona_overlay = Mock(return_value="")
    h._vow_overlay = Mock(return_value="")
    monkeypatch.setattr(molt.llm_trace, "persist_in_background", Mock())

    async def simulate(sender, text, ctx, history, chat):
        snapshot = await h._build_context_snapshot(sender, text, ctx, history, chat)
        return snapshot.messages[-2]["content"]

    h._ask_moltbot_routed_untraced = simulate

    async def run(member):
        h.db.execute_query_strict.side_effect = [[], [], [], [(1,)] if member else []]
        return await h._ask_moltbot_routed("Автор", TEXT, "чат", [], CHAT, actor_id=1)

    base = await run(False)
    assert voice.MOVES["tech"] not in base
    assert voice.MOVES["tech"] in await run(True)
    monkeypatch.setenv("JARVIS_VOICE", "shadow")
    assert await run(True) == base
    monkeypatch.delenv("JARVIS_STYLE")
    assert await run(True) == base


def test_adoption_is_not_bot_repetition_or_a_preexisting_phrase():
    def row(actor, hour, reply=None):
        return actor, NOW + timedelta(hours=hour), hour + 10, reply, "турнирный картофельный режим"
    origin = row(0, 0)
    assert voice.adoption([row(0, 4), origin]) == (0, 0)
    assert voice.adoption([row(1, 4), row(0, 3.9), origin]) == (0, 0)
    assert voice.adoption([row(1, 4, 10), origin]) == (0, 0)
    assert voice.adoption([row(1, 4), origin, row(2, -1)]) == (0, 0)
    assert voice.adoption([row(1, 4), row(1, 3), origin]) == (1, 0)
    assert voice.adoption([row(2, 4), row(1, 3), origin]) == (1, 1)
    assert "картофельный" not in voice.report((1, 1))


def test_pickup_and_endings(monkeypatch):
    story = ["[11:00] А: заказал диван", "Б: приехала только инструкция"]
    ask = "Джарвис, продолжи прикол"
    hint = voice.cue(STATE, ask, story)
    assert voice.FOLLOW in hint and voice.MOVES["logistics"] in hint
    assert "инструкция" not in hint and "диван" not in hint
    assert not voice.cue(STATE, "прикол", story)
    for end in ("ахахах", "😂", "ща объясню", "проехали", "стоп", "не продолжай", "без шуток"):
        assert not voice.cue(STATE, ask, story + ["Б: " + end])
    assert not voice.cue(STATE, TEXT, ["[11:02] Jarvis: уже отвечал"])
    assert not voice.cue(STATE, TEXT, ["А: стоп", "Jarvis: понял", "Б: привет"])
    assert not voice.cue(STATE, ask, story + ["Jarvis: закончили", "Б: другая тема"])
    monkeypatch.setenv("JARVIS_VOICE_MOVES", "tech")
    assert not voice.cue(STATE, ask, story)
    assert voice.MOVES["tech"] in voice.cue(STATE, ask, ["А: катка на калькуляторе"])


def test_preset_switch_and_rollback(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_VARIANT", raising=False)
    base = voice.cue(STATE, TEXT, [])
    monkeypatch.setenv("JARVIS_VOICE_VARIANT", "compact")
    assert "семи слов" in voice.cue(STATE, TEXT, [])
    assert not voice.cue(STATE, TEXT, ["А: хватит"])
    assert not voice.cue(replace(STATE, voice_mode="shadow"), TEXT, [])
    monkeypatch.setenv("JARVIS_VOICE_VARIANT", "anything")
    assert voice.cue(STATE, TEXT, []) == base


@pytest.mark.parametrize("line", ["this is just bad bro", "кринж какой-то написал", "ну ты перегнул", "слишком токсично"])
def test_accept_feedback_without_a_comeback(line):
    assert social.text_signal(line) == "cool"
    assert "не продолжай" in replace(STATE, humor="продолжай предыдущую тему").hint(line)
    assert not voice.cue(STATE, TEXT, ["Друг: " + line])


@pytest.mark.parametrize("line", ["not bad bro", "кринж какой-то в лобби", "this is bad weather", "он перегнул палку"])
def test_no_false_negative_feedback(line):
    assert social.text_signal(line) is None


def test_scene_trial_respects_voice_vetoes():
    scene = replace(STATE, voice_trial="scene-v1")
    assert "предмет или обстоятельство" in voice.cue(scene, TEXT, [])
    assert "предмет или обстоятельство" not in voice.cue(STATE, TEXT, [])
    assert not voice.cue(scene, "помоги, упал fps 😈", [])
    assert not voice.cue(scene, TEXT, ["Друг: без шуток"])
    assert not voice.cue(replace(scene, voice_mode="shadow"), TEXT, [])
    assert not voice.cue(replace(scene, tone="пауза"), TEXT, [])
