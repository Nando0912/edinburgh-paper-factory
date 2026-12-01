"""app/runner.py starts the pipeline in the background; a short fake command stands in for it."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import runner
from app.ingest import Workspace

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "ws").ensure()


def fake(monkeypatch, code: str) -> None:
    monkeypatch.setattr(runner, "command", lambda ws: [sys.executable, "-c", code])


def wait_until(pred, timeout: float = 10) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_command_runs_the_orchestrator_on_the_workspace(ws):
    assert runner.command(ws) == [sys.executable, "-m", "app.orchestrator", "run", "--workspace", str(ws.root)]


def test_start_writes_lock_and_refuses_a_second_run(ws, monkeypatch):
    fake(monkeypatch, "import time; time.sleep(30)")
    pid = runner.start(ws, {})
    try:
        assert int((ws.state_dir / "run.lock").read_text().strip()) == pid
        assert runner.is_running(ws)
        with pytest.raises(runner.RunError):
            runner.start(ws, {})
    finally:
        runner.cancel(ws)
    assert not runner.is_running(ws)
    assert not (ws.state_dir / "run.lock").exists()


def test_cancel_stops_the_whole_process_group_and_marks_the_board(ws, monkeypatch, tmp_path):
    marker = tmp_path / "grandchild.pid"
    fake(monkeypatch, "import subprocess,sys,time;"
                      f"p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']);"
                      f"open({str(marker)!r},'w').write(str(p.pid)); time.sleep(30)")
    runner.start(ws, {})
    assert wait_until(marker.exists)
    grandchild = int(marker.read_text())
    runner.cancel(ws)

    def gone() -> bool:
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            return True
        return Path(f"/proc/{grandchild}/stat").read_text().split()[2] == "Z"

    assert wait_until(gone)
    assert json.loads((ws.state_dir / "stages.json").read_text())["root"]["state"] == "error"
    assert "Cancelled" in json.loads((ws.state_dir / "stages.json").read_text())["root"]["msg"]


def test_finished_run_is_not_running_and_clears_lock(ws, monkeypatch):
    fake(monkeypatch, "print('hello from the pipeline')")
    runner.start(ws, {})
    assert wait_until(lambda: not runner.is_running(ws))
    assert not (ws.state_dir / "run.lock").exists()
    assert "hello from the pipeline" in runner.log_tail(ws, 5)


def test_stale_lock_from_a_dead_process_is_cleared(ws, monkeypatch):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    (ws.state_dir / "run.lock").write_text(str(dead.pid))
    assert not runner.is_running(ws)
    fake(monkeypatch, "pass")
    assert runner.start(ws, {}) > 0


def test_run_is_non_interactive_from_repo_root_with_pythonpath(ws, monkeypatch):
    fake(monkeypatch, "import os,sys; print('CWD', os.getcwd()); print('PP', os.environ.get('PYTHONPATH'));"
                      "print('STDIN', repr(sys.stdin.read()))")
    runner.start(ws, {})
    assert wait_until(lambda: not runner.is_running(ws))
    log = (ws.state_dir / "run.log").read_text()
    assert f"CWD {REPO}" in log
    assert f"PP {REPO}" in log
    assert "STDIN ''" in log


def test_log_tail_returns_last_lines(ws):
    (ws.state_dir / "run.log").write_text("".join(f"line {i}\n" for i in range(50)))
    assert runner.log_tail(ws, 3) == "line 47\nline 48\nline 49"
    assert runner.log_tail(Workspace(ws.root / "empty"), 3) == ""


def test_read_stages_reads_only_the_stages_file(ws):
    assert runner.read_stages(ws) == {}
    (ws.state_dir / "stages.json").write_text(json.dumps({"root": {"state": "working"}, "stages": {}}))
    assert runner.read_stages(ws)["root"]["state"] == "working"
    (ws.state_dir / "stages.json").write_text("{broken")
    assert runner.read_stages(ws) == {}


def test_edited_paper_is_only_replaced_when_confirmed(ws, monkeypatch):
    fake(monkeypatch, "pass")
    edits = ws.state_dir / "edited.json"
    edits.write_text('{"sections": 1}')
    assert runner.has_edits(ws)
    with pytest.raises(runner.EditsExistError):
        runner.start(ws, {})
    assert edits.exists()
    runner.start(ws, {}, replace_edits=True)
    assert not edits.exists()
    assert (ws.state_dir / "edited.json.bak").read_text() == '{"sections": 1}'
    assert not runner.has_edits(ws)


def test_start_resets_the_board_from_the_last_run(ws, monkeypatch):
    (ws.state_dir / "stages.json").write_text(json.dumps(
        {"root": {"state": "error", "msg": "Cancelled by you"}, "stages": {"outline": {"state": "done"}}}))
    fake(monkeypatch, "import time; time.sleep(30)")
    runner.start(ws, {})
    try:
        data = runner.read_stages(ws)
        assert data["root"]["state"] == "working"
        assert data["stages"]["outline"]["state"] == "idle"
    finally:
        runner.cancel(ws)


def test_log_tail_hides_secrets_and_terminal_codes(ws):
    (ws.state_dir / "run.log").write_text("key=sk-SECRET-1 url=https://git:olp_TOK@git.overleaf.com/x\n"
                                          "\x1b]7501;state=working\x07plain\x1b[31m red\x1b[0m\n")
    tail = runner.log_tail(ws, 5, secrets=["sk-SECRET-1", "https://git:olp_TOK@git.overleaf.com/x", ""])
    assert "sk-SECRET-1" not in tail and "olp_TOK" not in tail
    assert "\x1b" not in tail and "\x07" not in tail
    assert "plain red" in tail


def test_a_lock_still_being_written_is_not_cleared(ws):
    (ws.state_dir / "run.lock").write_text("")
    assert runner.is_running(ws)
    assert (ws.state_dir / "run.lock").exists()


def test_edits_are_kept_when_the_run_cannot_start(ws, monkeypatch):
    monkeypatch.setattr(runner, "command", lambda w: ["/nonexistent/python-for-test"])
    (ws.state_dir / "edited.json").write_text("{}")
    with pytest.raises(runner.RunError):
        runner.start(ws, {}, replace_edits=True)
    assert (ws.state_dir / "edited.json").exists()
    assert not (ws.state_dir / "run.lock").exists()


def test_new_run_keeps_a_copy_of_the_last_saved_edits(ws, monkeypatch):
    """The Refinement stage deletes the final folder, so the edited paper must be copied first."""
    import shutil

    from app import editor
    from app.orchestrator import RunContext

    w = ws
    final_dir = RunContext(w, {}, writer_model="m", reflection_model="m").final_dir
    final_dir.mkdir(parents=True)
    tex = final_dir / "final_refined_paper.tex"
    tex.write_text("\\documentclass{article}\n\\begin{document}\nOriginal.\n\\end{document}\n")
    edited = "\\documentclass{article}\n\\begin{document}\nMy careful edit.\n\\end{document}\n"
    assert editor.save_tex(w, tex, edited, expected_sha=editor.file_sha(tex))
    monkeypatch.setattr(runner, "command", lambda _ws: ["true"])
    runner.start(w, replace_edits=True)
    shutil.rmtree(final_dir)  # what the next run's Refinement stage does
    kept = [p for p in w.state_dir.rglob("*.tex") if p.read_text() == edited]
    assert kept, "the last saved edits were lost"
    assert "before-new-run" in kept[0].name
