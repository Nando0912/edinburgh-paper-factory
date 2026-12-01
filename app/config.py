"""Configuration: where secrets live and how they reach paper-orchestra.

Secrets are stored only in ``<config dir>/.env`` with mode 0600, never inside the repo.
The config dir is resolved in this order:

1. ``HERDR_PLUGIN_CONFIG_DIR`` (set by Herdr for plugin actions and panes);
2. ``herdr plugin config-dir edinburgh-paper-factory``;
3. ``$XDG_CONFIG_HOME/edinburgh-paper-factory`` (default ``~/.config``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from dotenv import dotenv_values

PLUGIN_ID = "edinburgh-paper-factory"
REPO_ROOT = Path(__file__).resolve().parent.parent

# Every key the Connectors tab manages, in display order.
SECRET_KEYS: tuple[str, ...] = (
    "ELM_API_KEY",
    "ELM_BASE_URL",
    "ELM_MODEL",
    "ELM_REFLECTION_MODEL",
    "SEMANTIC_SCHOLAR_API_KEY",
    "OPENALEX_API_KEY",
    "MIRO_ACCESS_TOKEN",
    "MIRO_BOARD_ID",
    "FIGURELABS_API_KEY",
    "OVERLEAF_GIT_URL",
    "GEMINI_API_KEY",
    "WORKSPACE_DIR",
)

# Never rendered back into the UI: an empty form field keeps the saved value.
SECRET_FIELDS: tuple[str, ...] = (
    "ELM_API_KEY",
    "SEMANTIC_SCHOLAR_API_KEY",
    "OPENALEX_API_KEY",
    "MIRO_ACCESS_TOKEN",
    "FIGURELABS_API_KEY",
    "GEMINI_API_KEY",
    "OVERLEAF_GIT_URL",
)


def _herdr_config_dir() -> Path | None:
    herdr = shutil.which("herdr")
    if not herdr:
        return None
    try:
        out = subprocess.run([herdr, "plugin", "config-dir", PLUGIN_ID], capture_output=True,
                             text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    path = out.stdout.strip()
    return Path(path) if out.returncode == 0 and path else None


def config_dir() -> Path:
    env = os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if env:
        path = Path(env)
    else:
        path = _herdr_config_dir() or (
            Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / PLUGIN_ID
        )
    path.mkdir(parents=True, exist_ok=True)
    return path


def env_path() -> Path:
    return config_dir() / ".env"


def load_env(path: Path | None = None) -> dict[str, str]:
    path = path or env_path()
    if not path.exists():
        return {}
    # interpolate=False: a value such as "${ELM_API_KEY}" must stay literal.
    return {k: v for k, v in dotenv_values(path, interpolate=False).items() if v is not None}


def _quote(value: str) -> str:
    if value and all(c.isalnum() or c in "-_./:@+" for c in value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def save_env(updates: dict[str, str], path: Path | None = None) -> Path:
    """Merge ``updates`` into the .env file. Empty values remove the key. Mode 0600."""
    path = path or env_path()
    current = load_env(path)
    for key, value in updates.items():
        value = (value or "").strip()
        if value:
            current[key] = value
        else:
            current.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env-")
    with os.fdopen(fd, "w") as fh:
        fh.write("# edinburgh-paper-factory secrets: never commit this file\n")
        for key, value in current.items():
            fh.write(f"{key}={_quote(value)}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def merge_form(form: dict[str, str], remove: list[str]) -> dict[str, str]:
    """Turn the Connectors form into ``save_env`` updates.

    Secret fields are shown empty; leaving one empty keeps the saved value, and only the
    explicit ``remove`` list deletes it. Other fields are saved as typed.
    """
    updates: dict[str, str] = {}
    for key, value in form.items():
        if key in SECRET_FIELDS and not (value or "").strip():
            continue
        updates[key] = value
    for key in remove:
        updates[key] = ""
    return updates


def needs_setup(path: Path | None = None) -> bool:
    return not load_env(path).get("ELM_API_KEY")


def paper_orchestra_env(values: dict[str, str]) -> dict[str, str]:
    """Environment variables that point paper-orchestra's OpenAI client at ELM."""
    env: dict[str, str] = {}
    if values.get("ELM_API_KEY"):
        env["OPENAI_API_KEY"] = values["ELM_API_KEY"]
    if values.get("ELM_BASE_URL"):
        env["OPENAI_BASE_URL"] = values["ELM_BASE_URL"].rstrip("/")
    for passthrough in ("SEMANTIC_SCHOLAR_API_KEY", "GEMINI_API_KEY"):
        if values.get(passthrough):
            env[passthrough] = values[passthrough]
    return env


def default_workspace(values: dict[str, str] | None = None) -> Path:
    values = values if values is not None else load_env()
    return Path(values.get("WORKSPACE_DIR") or Path.home() / "paper-factory").expanduser()


def vendor_dir() -> Path:
    """Where install.sh cloned paper-orchestra."""
    return Path(os.environ.get("PAPER_ORCHESTRA_DIR") or REPO_ROOT / "vendor" / "paper-orchestra")
