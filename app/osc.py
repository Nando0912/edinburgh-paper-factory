"""Herdr desktop status reporting through OSC 7501.

Wire format (matches gentle-pi ``lib/herdr-desktop-status.ts``)::

    ESC ] 7501 ; state=<s>[:kind=<k>][:progress=<0-100>][:title=<b64>][:msg=<b64>][:id=<id>] ESC \\

``state`` is one of idle, working, blocked, done, error. ``kind`` is only sent with
``blocked``; ``progress`` only with ``working`` or ``blocked``. A record without an id
is the terminal's root status (what Herdr's agent cards show); records with an id are
sub-records such as one per pipeline stage.

Herdr-app mods only see the root status, so :class:`StageReporter` also mirrors every
record to a JSON file the ``paper-factory`` board mod watches.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

State = Literal["idle", "working", "blocked", "done", "error"]
Kind = Literal["permission", "question", "auth"]

STATES: tuple[str, ...] = ("idle", "working", "blocked", "done", "error")
KINDS: tuple[str, ...] = ("permission", "question", "auth")
TEXT_BYTES = 64
_ID = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _valid_id(record_id: str) -> bool:
    return len(record_id) <= 64 and bool(_ID.match(record_id))


def _encoded_text(text: str | None) -> str | None:
    if not text:
        return None
    clean = _CONTROLS.sub(" ", text).strip()
    out, size = "", 0
    for ch in clean:
        n = len(ch.encode("utf-8"))
        if size + n > TEXT_BYTES:
            break
        out += ch
        size += n
    return base64.b64encode(out.encode("utf-8")).decode("ascii") if out else None


def encode_record(
    record_id: str | None,
    *,
    state: str,
    kind: str | None = None,
    progress: float | None = None,
    title: str | None = None,
    msg: str | None = None,
) -> str:
    """Return one OSC 7501 sequence. Raises ``ValueError`` for an invalid state or id."""
    if state not in STATES:
        raise ValueError(f"invalid OSC 7501 state: {state!r}")
    if record_id is not None and not _valid_id(record_id):
        raise ValueError(f"invalid OSC 7501 id: {record_id!r}")
    fields = [f"state={state}"]
    if state == "blocked" and kind in KINDS:
        fields.append(f"kind={kind}")
    if state in ("working", "blocked") and progress is not None:
        fields.append(f"progress={round(max(0.0, min(100.0, float(progress))))}")
    if (t := _encoded_text(title)) is not None:
        fields.append(f"title={t}")
    if (m := _encoded_text(msg)) is not None:
        fields.append(f"msg={m}")
    if record_id is not None:
        fields.append(f"id={record_id}")
    return f"\x1b]7501;{':'.join(fields)}\x1b\\"


def encode_clear(record_id: str) -> str:
    if not _valid_id(record_id):
        raise ValueError(f"invalid OSC 7501 id: {record_id!r}")
    return f"\x1b]7501;state=clear:id={record_id}\x1b\\"


def _stdout_write(seq: str) -> None:
    # Only emit escapes to a terminal; piped logs stay readable.
    if sys.stdout.isatty():
        sys.stdout.write(seq)
        sys.stdout.flush()


class StageReporter:
    """Emits OSC 7501 records and mirrors them to ``state_file`` atomically."""

    def __init__(self, state_file: Path, write: Callable[[str], None] | None = None) -> None:
        self.state_file = Path(state_file)
        self._write = write or _stdout_write
        self._data: dict = {"root": {"state": "idle"}, "stages": {}, "connectors": {}, "updated": 0}
        if self.state_file.exists():
            try:
                self._data.update(json.loads(self.state_file.read_text()))
            except (OSError, json.JSONDecodeError):
                pass

    def root(self, state: State, *, kind: Kind | None = None, progress: float | None = None,
             msg: str | None = None) -> None:
        self._write(encode_record(None, state=state, kind=kind, progress=progress,
                                  title="Paper Factory", msg=msg))
        self._data["root"] = _entry(state, kind, progress, msg)
        self._flush()

    def stage(self, name: str, state: State, *, kind: Kind | None = None,
              progress: float | None = None, msg: str | None = None, title: str | None = None) -> None:
        self._write(encode_record(f"stage/{name}", state=state, kind=kind, progress=progress,
                                  title=title or name, msg=msg))
        self._data["stages"][name] = _entry(state, kind, progress, msg)
        self._flush()

    def connector(self, name: str, state: State | Literal["off"], msg: str | None = None,
                  url: str | None = None) -> None:
        if state != "off":
            self._write(encode_record(f"connector/{name}", state=state, title=name, msg=msg))
        entry = _entry(state, None, None, msg)
        if url:
            entry["url"] = url
        self._data["connectors"][name] = entry
        self._flush()

    def reset(self, stages: list[str]) -> None:
        self._data["stages"] = {s: _entry("idle", None, None, None) for s in stages}
        self._data["root"] = _entry("idle", None, None, None)
        self._flush()

    def _flush(self) -> None:
        self._data["updated"] = int(time.time() * 1000)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_file.parent, prefix=".stages-", suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(self._data, fh, indent=2)
        os.replace(tmp, self.state_file)


def _entry(state: str, kind: str | None, progress: float | None, msg: str | None) -> dict:
    entry: dict = {"state": state, "at": int(time.time() * 1000)}
    if kind:
        entry["kind"] = kind
    if progress is not None:
        entry["progress"] = round(progress)
    if msg:
        entry["msg"] = msg
    return entry
