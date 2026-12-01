"""Runs the paper pipeline in the background for the web UI.

One run per workspace at a time: ``<state>/run.lock`` holds the process id. The run is
non-interactive (stdin is closed), so a run blocked on missing inputs exits instead of
waiting for Enter. Its output goes to ``<state>/run.log``. Progress is read only from
``<state>/stages.json``, which the orchestrator's StageReporter writes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterable
from pathlib import Path

from app.ingest import Workspace
from app.orchestrator import STAGE_IDS
from app.osc import StageReporter

REPO_ROOT = Path(__file__).resolve().parent.parent

# A lock without a pid yet belongs to a run that is starting right now.
STARTING_GRACE_SECONDS = 10
# OSC records (ESC ] ... BEL or ESC \\) and colour codes (ESC [ ... letter).
TERMINAL_CODES = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]|[\x07\x1b]")

# Process handles we started, so finished runs are reaped (no zombie looks "alive").
_PROCS: dict[int, subprocess.Popen] = {}


class RunError(RuntimeError):
    """The run could not start (for example, another run is still going)."""


class EditsExistError(RunError):
    """The student edited the last paper; a new run would replace those edits."""


def lock_file(ws: Workspace) -> Path:
    return ws.state_dir / "run.lock"


def log_file(ws: Workspace) -> Path:
    return ws.state_dir / "run.log"


def stages_file(ws: Workspace) -> Path:
    return ws.state_dir / "stages.json"


def edits_file(ws: Workspace) -> Path:
    return ws.state_dir / "edited.json"


def command(ws: Workspace) -> list[str]:
    return [sys.executable, "-m", "app.orchestrator", "run", "--workspace", str(ws.root)]


def _alive(pid: int) -> bool:
    proc = _PROCS.get(pid)
    if proc is not None:
        if proc.poll() is None:
            return True
        _PROCS.pop(pid, None)
        return False
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done:
            return False  # our child that just finished; now reaped
    except ChildProcessError:
        pass  # not our child: fall back to a signal-0 probe
    except OSError:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except (OSError, IndexError):
        return True


def _lock_pid(ws: Workspace) -> int | None:
    try:
        return int(lock_file(ws).read_text().strip())
    except (OSError, ValueError):
        return None


def is_running(ws: Workspace) -> bool:
    """True while a run started for this workspace is alive. A stale lock is cleared."""
    if not lock_file(ws).exists():
        return False
    pid = _lock_pid(ws)
    if pid is None:
        try:
            if time.time() - lock_file(ws).stat().st_mtime < STARTING_GRACE_SECONDS:
                return True  # another session is starting a run and has not written the pid yet
        except OSError:
            return False
    elif _alive(pid):
        return True
    lock_file(ws).unlink(missing_ok=True)
    return False


def _keep_edited_paper(ws: Workspace) -> Path | None:
    """Copy the edited paper aside: the next run's Refinement stage deletes the final folder.

    Editor backups are taken *before* each save, so the last saved edits live only in the
    paper itself until this copy is made.
    """
    try:
        recorded = json.loads(edits_file(ws).read_text()).get("tex")
    except (json.JSONDecodeError, AttributeError):
        recorded = None
    tex = Path(recorded) if isinstance(recorded, str) and recorded else None
    if tex is None or not tex.is_file():
        return None  # no paper on record: nothing to keep
    dest_dir = ws.state_dir / "editor-backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-before-new-run-{tex.name}"
    shutil.copy2(tex, dest)
    return dest


def has_edits(ws: Workspace) -> bool:
    return edits_file(ws).exists()


def start(ws: Workspace, values: dict[str, str] | None = None, *, replace_edits: bool = False) -> int:
    """Start the pipeline in the background and return its process id.

    ``values`` is accepted for symmetry with the UI; the pipeline reads saved settings itself.
    """
    ws.ensure()
    if is_running(ws):
        raise RunError("A paper is already being generated. Wait for it to finish or press Cancel.")
    if has_edits(ws) and not replace_edits:
        raise EditsExistError("You edited your current paper; confirm that a new run may replace it.")
    try:
        fd = os.open(lock_file(ws), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RunError("Another run is starting right now.") from exc
    backup = ws.state_dir / "edited.json.bak"
    moved_edits = has_edits(ws)
    if moved_edits:
        try:
            _keep_edited_paper(ws)
        except (OSError, ValueError) as exc:
            os.close(fd)
            lock_file(ws).unlink(missing_ok=True)
            raise RunError(f"Could not keep a copy of your edited paper, so nothing was started: {exc}") from exc
        os.replace(edits_file(ws), backup)  # only once we hold the lock
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    # A fresh board, so the last run's result is not shown while this one starts.
    board = StageReporter(stages_file(ws), write=lambda _seq: None)
    board.reset(STAGE_IDS)
    board.root("working", progress=0, msg="Starting")
    try:
        with open(log_file(ws), "wb") as log:
            proc = subprocess.Popen(command(ws), cwd=REPO_ROOT, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        os.close(fd)
        lock_file(ws).unlink(missing_ok=True)
        if moved_edits:
            os.replace(backup, edits_file(ws))  # nothing ran, so the edits stay in place
        raise RunError(f"Could not start the pipeline: {exc}") from exc
    with os.fdopen(fd, "w") as fh:
        fh.write(str(proc.pid))
    _PROCS[proc.pid] = proc
    return proc.pid


def cancel(ws: Workspace) -> None:
    """Stop the run (and everything it started), clear the lock and mark the board."""
    pid = _lock_pid(ws)
    if pid is not None and _alive(pid):
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        proc = _PROCS.pop(pid, None)
        if proc is not None:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(pid, signal.SIGKILL)
                proc.wait(timeout=5)
    lock_file(ws).unlink(missing_ok=True)
    StageReporter(stages_file(ws), write=lambda _seq: None).root("error", msg="Cancelled by you")


def log_tail(ws: Workspace, n: int = 40, secrets: Iterable[str] = ()) -> str:
    """The last ``n`` log lines, without terminal codes and with every secret hidden."""
    try:
        text = log_file(ws).read_text(errors="replace")
    except OSError:
        return ""
    text = TERMINAL_CODES.sub("", text)
    for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(secret, "[hidden]")
    return "\n".join(text.splitlines()[-n:])


def read_stages(ws: Workspace) -> dict:
    """The pipeline's progress as written to ``stages.json``; empty when there is none yet."""
    try:
        data = json.loads(stages_file(ws).read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}
