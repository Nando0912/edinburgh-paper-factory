"""LLM access through the University of Edinburgh ELM API.

Two backends, both pointed at ``ELM_BASE_URL`` with ``ELM_API_KEY``:

* ``gentle-shell``: ``gentle-shell -- -p --provider elm --model <m> "<prompt>"`` (pi print
  mode). The ``elm`` provider is registered in gentle-shell's agent ``models.json`` by
  :func:`register_gentle_shell_provider` when the user saves step 1 or Settings.
* ``openai``: the openai SDK with ``base_url=ELM_BASE_URL`` (ELM is OpenAI-compatible).

``backend="auto"`` tries gentle-shell first and falls back to the SDK.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal, Protocol

PROVIDER_ID = "elm"
# install.sh puts Gentle Shell here when it is not already on PATH (bin/install-gentle-shell.sh).
BUNDLED_BIN = Path(__file__).resolve().parent.parent / ".tools" / "node_modules" / ".bin"
DEFAULT_MODEL = "gpt-4o"

Backend = Literal["auto", "gentle-shell", "openai"]
ATTACHED_INSTRUCTION = "Follow the instructions in the attached file exactly; reply with only the requested output."
SAFE_PRINT_FLAGS = ("--no-tools", "--no-extensions", "--no-mcp", "--no-session", "--no-context-files",
                    "--no-skills")


class LLMError(RuntimeError):
    """Raised when no backend can answer, with a message meant for the user."""


class Completer(Protocol):
    def complete(self, prompt: str, system: str | None = None) -> str: ...


def gentle_shell_exe() -> str | None:
    """The gentle-shell to run: the user's own on PATH, else the copy install.sh bundled."""
    return shutil.which("gentle-shell") or shutil.which("gentle-shell", path=str(BUNDLED_BIN))


def gentle_shell_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for gentle-shell: the bundled bin first, so it also finds the bundled pi."""
    env = dict(os.environ if base is None else base)
    env["PATH"] = os.pathsep.join([str(BUNDLED_BIN), env.get("PATH", "")])
    return env


def gentle_shell_agent_dir() -> Path:
    """The agent home gentle-shell uses (``gentle-shell home`` prints ``<mode> <path>``)."""
    override = os.environ.get("GENTLE_SHELL_AGENT_DIR")
    if override:
        return Path(override)
    exe = gentle_shell_exe()
    if exe:
        try:
            out = subprocess.run([exe, "home"], capture_output=True, text=True, timeout=15, check=False,
                                 env=gentle_shell_env())
            parts = (out.stdout or out.stderr).strip().split(maxsplit=1)
            if len(parts) == 2 and Path(parts[1]).is_absolute():
                return Path(parts[1])
        except (OSError, subprocess.SubprocessError):
            pass
    return Path.home() / ".gentle-shell" / "agent"


def register_gentle_shell_provider(values: dict[str, str], agent_dir: Path | None = None) -> Path:
    """Add or update only the ``elm`` provider in gentle-shell's ``models.json``.

    Other providers are preserved and the previous file is kept as ``models.json.bak``.
    The key is never written: pi resolves ``$ELM_API_KEY`` from the environment.
    """
    base_url = (values.get("ELM_BASE_URL") or "").strip().rstrip("/")
    if not base_url:
        raise LLMError("ELM_BASE_URL is required to register the ELM provider in gentle-shell.")
    models = [m for m in dict.fromkeys([values.get("ELM_MODEL") or DEFAULT_MODEL,
                                        values.get("ELM_REFLECTION_MODEL") or ""]) if m]
    agent_dir = agent_dir or gentle_shell_agent_dir()
    path = agent_dir / "models.json"
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            raise LLMError(f"{path} is not valid JSON; fix it before registering ELM ({exc}).") from exc
        shutil.copy2(path, path.with_name("models.json.bak"))
    data.setdefault("providers", {})[PROVIDER_ID] = {
        "name": "University of Edinburgh ELM",
        "baseUrl": base_url,
        "api": "openai-completions",
        "apiKey": "$ELM_API_KEY",
        "authHeader": True,
        "models": [{"id": m, "name": f"ELM {m}"} for m in models],
    }
    agent_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)
    return path


class ElmClient:
    def __init__(self, values: dict[str, str], *, backend: Backend = "auto",
                 model: str | None = None, timeout: float = 300.0) -> None:
        self.api_key = (values.get("ELM_API_KEY") or "").strip()
        self.base_url = (values.get("ELM_BASE_URL") or "").strip().rstrip("/")
        if not self.api_key:
            raise LLMError("ELM_API_KEY is missing. Add it in step 1 (Connect ELM) of the Paper Factory app.")
        if not self.base_url:
            raise LLMError("ELM_BASE_URL is missing. Copy the API base URL from your ELM API key page.")
        self.model = model or values.get("ELM_MODEL") or DEFAULT_MODEL
        self.backend = backend
        self.timeout = timeout
        self.last_backend: str | None = None

    def complete(self, prompt: str, system: str | None = None) -> str:
        errors: list[str] = []
        if self.backend in ("auto", "gentle-shell"):
            try:
                text = self._gentle_shell_complete(prompt, system)
                self.last_backend = "gentle-shell"
                return text
            except LLMError as exc:
                if self.backend == "gentle-shell":
                    raise
                errors.append(f"gentle-shell: {exc}")
        try:
            text = self._openai_complete(prompt, system)
            self.last_backend = "openai"
            return text
        except LLMError as exc:
            errors.append(f"openai: {exc}")
        raise LLMError("ELM request failed. " + " | ".join(errors))

    def complete_with_tools(self, prompt: str, tools: str) -> str:
        """Run one gentle-shell turn that may call only the MCP tools matching ``tools``.

        Used by connectors (Miro, FigureLabs): the student signed in through gentle-shell,
        so only gentle-shell holds the credentials. There is no SDK fallback.
        """
        text = self._gentle_shell_complete(prompt, None, mcp_tools=tools)
        self.last_backend = "gentle-shell"
        return text

    def _gentle_shell_complete(self, prompt: str, system: str | None, mcp_tools: str | None = None) -> str:
        exe = gentle_shell_exe()
        if not exe:
            raise LLMError("gentle-shell is not installed")
        message = f"{system}\n\n{prompt}" if system else prompt
        env = {**gentle_shell_env(), "ELM_API_KEY": self.api_key}
        # The prompt (PDF and web text) goes in a 0600 file inside a private temp folder,
        # attached with pi's @file syntax, so other local users cannot read it from `ps`.
        with tempfile.TemporaryDirectory(prefix="pf-llm-") as cwd:
            prompt_file = Path(cwd) / "prompt.md"
            try:
                fd = os.open(prompt_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(message)
            except OSError as exc:
                raise LLMError(f"could not write the prompt file: {exc}") from exc
            flags = list(SAFE_PRINT_FLAGS)
            if mcp_tools:
                # Built-in and extension tools stay off (--no-tools); the allowlist re-enables only this
                # connector's MCP tools. --no-extensions must go: it also unloads MCP support.
                flags = [f for f in flags if f not in ("--no-mcp", "--no-extensions")] + ["--tools", mcp_tools]
            argv = [exe, "--", "-p", *flags, "--provider", PROVIDER_ID, "--model", self.model,
                    f"@{prompt_file}", ATTACHED_INSTRUCTION]
            try:
                out = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout,
                                     env=env, stdin=subprocess.DEVNULL, cwd=cwd, check=False)
            except subprocess.TimeoutExpired as exc:
                raise LLMError(f"timed out after {self.timeout:.0f}s") from exc
            except OSError as exc:
                raise LLMError(str(exc)) from exc
        text = (out.stdout or "").strip()
        if out.returncode != 0 or not text:
            raise LLMError((out.stderr or "empty reply").strip()[-400:])
        return text

    def _openai_complete(self, prompt: str, system: str | None) -> str:
        try:
            from openai import OpenAI, OpenAIError
        except ImportError as exc:
            raise LLMError("the openai package is not installed (run install.sh)") from exc
        client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}
        ]
        try:
            resp = client.chat.completions.create(model=self.model, messages=messages)
        except OpenAIError as exc:
            raise LLMError(str(exc)) from exc
        text = (resp.choices[0].message.content or "").strip() if resp.choices else ""
        if not text:
            raise LLMError("ELM returned an empty reply")
        return text

    def list_models(self) -> list[str]:
        """Models the ELM key can use (used by the Test connection button)."""
        try:
            from openai import OpenAI, OpenAIError
        except ImportError as exc:
            raise LLMError("the openai package is not installed (run install.sh)") from exc
        try:
            client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=30)
            return sorted(m.id for m in client.models.list())
        except OpenAIError as exc:
            raise LLMError(f"Could not reach ELM at {self.base_url}: {exc}") from exc
