import base64
import json
from pathlib import Path

import pytest

from app.osc import StageReporter, encode_clear, encode_record

ESC = "\x1b"
ST = "\x1b\\"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def test_encode_record_orders_fields_state_kind_progress_title_msg_id():
    seq = encode_record(
        "stage/outline", state="blocked", kind="auth", progress=42.6, title="Outline", msg="needs key"
    )
    assert seq == (
        f"{ESC}]7501;state=blocked:kind=auth:progress=43:title={b64('Outline')}:msg={b64('needs key')}"
        f":id=stage/outline{ST}"
    )


def test_encode_record_root_has_no_id():
    assert encode_record(None, state="working") == f"{ESC}]7501;state=working{ST}"


def test_kind_only_on_blocked_and_progress_only_on_working_or_blocked():
    seq = encode_record("s", state="done", kind="auth", progress=50)
    assert seq == f"{ESC}]7501;state=done:id=s{ST}"


def test_invalid_state_or_id_is_rejected():
    with pytest.raises(ValueError):
        encode_record("s", state="paused")
    with pytest.raises(ValueError):
        encode_record("bad id!", state="working")


def test_text_is_stripped_of_controls_and_capped_at_64_bytes():
    seq = encode_record("s", state="working", title="a\x07b" + "x" * 100)
    title = seq.split("title=")[1].split(":")[0]
    decoded = base64.b64decode(title).decode()
    assert "\x07" not in decoded
    assert len(decoded.encode()) <= 64


def test_encode_clear():
    assert encode_clear("stage/outline") == f"{ESC}]7501;state=clear:id=stage/outline{ST}"


def test_stage_reporter_writes_osc_and_mirrors_state_file(tmp_path: Path):
    out: list[str] = []
    reporter = StageReporter(tmp_path / ".paper-factory" / "stages.json", write=out.append)
    reporter.stage("outline", "working", progress=0, msg="drafting")
    reporter.stage("outline", "done")
    reporter.root("blocked", kind="question", msg="upload raw materials")

    assert any("id=stage/outline" in s and "state=working" in s for s in out)
    data = json.loads((tmp_path / ".paper-factory" / "stages.json").read_text())
    assert data["stages"]["outline"]["state"] == "done"
    assert data["root"]["state"] == "blocked"
    assert data["root"]["msg"] == "upload raw materials"
