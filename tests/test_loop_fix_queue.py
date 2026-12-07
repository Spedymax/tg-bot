"""Self-improve loop proposals: a queue applied by «ок» / «ок 2», append or REPLACE/WITH."""
import sys, os, types, asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import importlib.util
_src = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, _src)
_spec = importlib.util.spec_from_file_location("prompt_handlers_under_test",
                                               os.path.join(_src, "handlers", "prompt_handlers.py"))
ph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ph)

QUEUE = "# 2026-12-01\nНе начинай с имени.\n---\n# 2026-12-02\nREPLACE: - Мат — для акцента.\nWITH: - Мат — редко.\n"
PERSONA = "Ты Джарвис.\n- Мат — для акцента.\n"


def test_parse_and_format_roundtrip():
    items = ph.parse_fix_queue(QUEUE)
    assert [i["date"] for i in items] == ["2026-12-01", "2026-12-02"]
    assert ph.parse_fix_queue(ph.format_fix_queue(items)) == items


def test_apply_append_and_replace():
    assert ph.apply_fix(PERSONA, "Не начинай с имени.") == ("Ты Джарвис.\n- Мат — для акцента.\nНе начинай с имени.", None)
    assert ph.apply_fix(PERSONA, "REPLACE: - Мат — для акцента.\nWITH: - Мат — редко.") == ("Ты Джарвис.\n- Мат — редко.\n", None)
    assert ph.apply_fix(PERSONA, "REPLACE: нет такой\nWITH: x")[1]


def _approve(tmp_path, text):
    path = tmp_path / "loop_pending_fix.txt"
    path.write_text(QUEUE, encoding="utf-8")
    ps = NS(is_admin=AsyncMock(return_value=True), get_current_identity=AsyncMock(return_value=PERSONA),
            set_identity=AsyncMock(return_value=31))
    msg = NS(text=text, from_user=NS(id=1), reply=AsyncMock())
    with patch.object(ph, "_PENDING_FIX_PATH", str(path)), patch.object(ph, "get_prompt_service", lambda: ps):
        asyncio.run(ph.loop_fix_approve(msg))
    return ps, msg, path


def test_ok_applies_whole_queue(tmp_path):
    ps, msg, path = _approve(tmp_path, "ок")
    assert ps.set_identity.call_args.args[0] == "Ты Джарвис.\n- Мат — редко.\nНе начинай с имени."
    assert not path.exists()


def test_ok_with_number_applies_one_and_keeps_rest(tmp_path):
    ps, msg, path = _approve(tmp_path, "ок 2")
    assert ps.set_identity.call_args.args[0] == "Ты Джарвис.\n- Мат — редко.\n"
    assert ph.parse_fix_queue(path.read_text(encoding="utf-8"))[0]["body"] == "Не начинай с имени."


def test_ok_with_bad_number_changes_nothing(tmp_path):
    ps, msg, path = _approve(tmp_path, "ок 5")
    ps.set_identity.assert_not_called()
    assert path.read_text(encoding="utf-8") == QUEUE
