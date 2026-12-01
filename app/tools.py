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
