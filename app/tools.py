"""Bundled tools (uv, Node.js, TinyTeX) installed by bin/install-tools.sh.

Every entry point calls :func:`activate` so bundled tools come first on PATH: the UI, the
pipeline (and the PaperOrchestra agents inside it) and the processes they start. Versions are
read from bin/install-tools.sh, the single place they are written.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "install-tools.sh"


@lru_cache(maxsize=1)
def versions() -> dict[str, str]:
    text = SCRIPT.read_text()
    found = {key: re.search(rf"^{var}=(\S+)$", text, re.M) for key, var in
             (("uv", "UV_VERSION"), ("node", "NODE_VERSION"), ("tinytex", "TINYTEX_VERSION"))}
    return {key: m.group(1) for key, m in found.items() if m}


def tools_home() -> Path:
    if os.environ.get("PF_TOOLS_HOME"):
        return Path(os.environ["PF_TOOLS_HOME"])
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "edinburgh-paper-factory" / "tools"


def bin_dirs() -> list[Path]:
    """Bundled tool folders that exist; TinyTeX only once its install finished."""
    home, v = tools_home(), versions()
    dirs = [home / f"uv-{v['uv']}", home / f"node-v{v['node']}" / "bin"]
    tex = home / f"tinytex-{v['tinytex']}"
    if (tex / ".complete").exists() and (tex / "bin").is_dir():
        dirs += sorted(p for p in (tex / "bin").iterdir() if p.is_dir())[:1]
    return [d for d in dirs if d.is_dir()]


def with_tools(env: dict[str, str]) -> dict[str, str]:
    """A copy of ``env`` whose PATH starts with the bundled tools (no duplicates)."""
    first = [str(d) for d in bin_dirs()]
    rest = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in first]
    return {**env, "PATH": os.pathsep.join(first + rest)}


def activate() -> None:
    os.environ["PATH"] = with_tools(dict(os.environ))["PATH"]


# ------------------------------------------------------------------ "Check my computer"

INSTALL_TOOLS = "sh bin/paper-factory tools"


def _which(name: str) -> str | None:
    import shutil
    return shutil.which(name, path=with_tools(dict(os.environ))["PATH"])


def _source(path: str | None) -> str:
    if not path:
        return ""
    return "bundled" if Path(path).resolve().is_relative_to(tools_home().resolve()) else "your own"


def _node_version(path: str) -> tuple[int, int, str]:
    import subprocess
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 0, 0, "?"
    m = re.match(r"v?(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2)), out.lstrip("v")) if m else (0, 0, out or "?")


def report() -> list[dict]:
    """One row per tool: name, ok, detail, source (bundled / your own) and the command that fixes it."""
    from app import llm

    rows = []

    def row(name: str, path: str | None, fix: str, ok: bool | None = None, detail: str | None = None) -> None:
        rows.append({"name": name, "ok": bool(path) if ok is None else ok,
                     "detail": detail or path or "not found", "source": _source(path), "fix": fix})

    row("git", _which("git"), "Linux: sudo apt install git · Mac: xcode-select --install")
    herdr = _which("herdr") or next((str(p) for p in [Path.home() / ".local" / "bin" / "herdr"] if p.exists()), None)
    row("Herdr", herdr, "curl -fsSL https://herdr.dev/install.sh | sh")
    venv = SCRIPT.parent.parent / ".venv" / "bin" / "python"
    row("Python environment", str(venv) if venv.exists() else None, "sh install.sh")
    node = _which("node")
    if node:
        major, minor, text = _node_version(node)
        row("Node.js 22.19+", node, INSTALL_TOOLS, ok=(major, minor) >= (22, 19), detail=f"{text} ({node})")
    else:
        row("Node.js 22.19+", None, INSTALL_TOOLS)
    row("Gentle Shell", llm.gentle_shell_exe(), "sh install.sh (needs Node.js)")
    row("LaTeX (latexmk)", _which("latexmk"), INSTALL_TOOLS)
    try:
        import pypdfium2  # noqa: F401
        rows.append({"name": "PDF previews", "ok": True, "detail": "pypdfium2", "source": "bundled",
                     "fix": "sh install.sh"})
    except ImportError:
        row("PDF previews", None, "sh install.sh")
    return rows
