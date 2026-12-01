"""Connectors (Miro, FigureLabs, ...) added to and signed in through gentle-shell.

The Settings page lists the entries of ``connectors.json``. Connect runs
``gentle-shell -- mcp add <id> --url <url> --exposure direct`` and then
``gentle-shell -- mcp login <id>``, which prints a sign-in link and waits for the browser
to call back on ``127.0.0.1``. So sign-in must happen on the computer running the app.

Rules:
* A server the student already has under the same name with another URL is a conflict:
  the app never changes or removes it.
* Disconnect always signs out, but removes the server only if this app added it.
* :func:`run_task` lets the ELM model use only that connector's tools (``mcp__<id>__*``).
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from app import config, llm

CATALOG_PATH = Path(__file__).resolve().parent.parent / "connectors.json"
STATE_DIR = config.config_dir
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")


class PluginError(RuntimeError):
    """A connector action failed; the message is meant for the student."""


@dataclass(frozen=True)
class Connector:
    id: str
    name: str
    url: str
    purpose: str
    signup_url: str = ""
    docs_url: str = ""


def load_catalog(path: Path | None = None) -> list[Connector]:
    data = json.loads((path or CATALOG_PATH).read_text())
    return [Connector(**{k: v for k, v in entry.items() if k in Connector.__dataclass_fields__})
            for entry in data["connectors"]]


# ------------------------------------------------------------------ gentle-shell calls


def _shell(*args: str, timeout: float = 90) -> subprocess.CompletedProcess:
    exe = llm.gentle_shell_exe()
    if not exe:
        raise PluginError("Gentle Shell is not installed. Re-run install.sh (it needs Node.js 22.19+).")
    try:
        return subprocess.run([exe, "--", *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, env=llm.gentle_shell_env(), check=False)
    except subprocess.TimeoutExpired as exc:
        raise PluginError(f"gentle-shell did not answer within {timeout:.0f}s") from exc
    except OSError as exc:
        raise PluginError(str(exc)) from exc


def list_servers() -> dict[str, dict]:
    """gentle-shell's MCP servers by name (``mcp list --json`` exits 1 when one fails, still JSON)."""
    out = _shell("mcp", "list", "--json")
    try:
        data = json.loads(out.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise PluginError(f"Unexpected reply from gentle-shell: {(out.stderr or out.stdout)[-300:]}") from exc
    return {s.get("name"): s for s in data.get("servers", [])}


def _same_url(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def status(catalog: list[Connector]) -> dict[str, str]:
    """``unavailable`` | ``not-added`` | ``needs-auth`` | ``connected`` | ``conflict`` | ``error``."""
    if not llm.gentle_shell_exe():
        return {c.id: "unavailable" for c in catalog}
    try:
        servers = list_servers()
    except PluginError:
        return {c.id: "error" for c in catalog}
    result = {}
    for c in catalog:
        entry = servers.get(c.id)
        if entry is None:
            result[c.id] = "not-added"
        elif not _same_url(str(entry.get("transport", "")), c.url):
            result[c.id] = "conflict"
        else:
            state = entry.get("state", "error")
            result[c.id] = state if state in ("connected", "needs-auth") else "error"
    return result


def is_connected(cid: str) -> bool:
    """True when connector ``cid`` is signed in; any problem counts as not connected."""
    catalog = [c for c in load_catalog() if c.id == cid]
    return bool(catalog) and status(catalog).get(cid) == "connected"


# ------------------------------------------------------------------ app bookkeeping


def _state_file() -> Path:
    return STATE_DIR() / "connectors-state.json"


def _added() -> set[str]:
    try:
        return set(json.loads(_state_file().read_text()).get("added", []))
    except (OSError, json.JSONDecodeError):
        return set()


def _set_added(ids: set[str]) -> None:
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"added": sorted(ids)}) + "\n")


def _login_files(cid: str) -> tuple[Path, Path]:
    base = STATE_DIR() / "logins"
    return base / f"{cid}.log", base / f"{cid}.pid"


def cancel_login(cid: str) -> None:
    """Stop a sign-in still waiting for the browser."""
    _, pid_file = _login_files(cid)
    try:
        os.killpg(int(pid_file.read_text()), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    pid_file.unlink(missing_ok=True)


# ------------------------------------------------------------------ actions


def connect(c: Connector, *, wait: float = 15) -> str | None:
    """Add the server if needed and start the browser sign-in. Returns the sign-in link, if seen."""
    entry = list_servers().get(c.id)
    if entry is not None and not _same_url(str(entry.get("transport", "")), c.url):
        raise PluginError(f"gentle-shell already has a server named '{c.id}' ({entry.get('transport')}); "
                          "the app leaves it alone. Remove or rename it to use this button.")
    if entry is None:
        out = _shell("mcp", "add", c.id, "--url", c.url, "--exposure", "direct")
        if out.returncode != 0:
            raise PluginError(f"Could not add {c.name}: {(out.stderr or out.stdout).strip()[-300:]}")
        _set_added(_added() | {c.id})

    cancel_login(c.id)
    log, pid_file = _login_files(c.id)
    log.parent.mkdir(parents=True, exist_ok=True)
    exe = llm.gentle_shell_exe()
    with log.open("w") as fh:
        proc = subprocess.Popen([exe, "--", "mcp", "login", c.id, "--timeout", "600"], stdout=fh,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=llm.gentle_shell_env(), start_new_session=True)
    pid_file.write_text(str(proc.pid))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if (url := first_url(log.read_text(errors="ignore"))) is not None:
            return url
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    return first_url(log.read_text(errors="ignore"))


def disconnect(c: Connector) -> None:
    cancel_login(c.id)
    _shell("mcp", "logout", c.id)
    added = _added()
    if c.id in added:
        _shell("mcp", "remove", c.id)
        _set_added(added - {c.id})


def run_task(cid: str, prompt: str, values: dict[str, str], *, timeout: float = 600) -> str:
    """One ELM turn that may use only connector ``cid``'s tools."""
    try:
        client = llm.ElmClient(values, backend="gentle-shell", timeout=timeout)
        return client.complete_with_tools(prompt, f"mcp__{cid}__*")
    except llm.LLMError as exc:
        raise PluginError(str(exc)) from exc


def first_url(text: str, host: str | None = None) -> str | None:
    for match in URL_RE.finditer(text):
        url = match.group(0).rstrip(".,;:")
        if host is None or host in url:
            return url
    return None
