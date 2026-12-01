import json
from pathlib import Path

import pytest

from app import llm


def test_register_gentle_shell_provider_merges_without_clobbering(tmp_path: Path):
    models = tmp_path / "models.json"
    models.write_text(json.dumps({"providers": {"ollama": {"baseUrl": "http://localhost:11434/v1"}}}))
    llm.register_gentle_shell_provider(
        {"ELM_BASE_URL": "https://elm.example/v1/", "ELM_MODEL": "gpt-4o"}, agent_dir=tmp_path
    )
    data = json.loads(models.read_text())
    assert data["providers"]["ollama"]["baseUrl"] == "http://localhost:11434/v1"
    elm = data["providers"]["elm"]
    assert elm["baseUrl"] == "https://elm.example/v1"
    assert elm["apiKey"] == "$ELM_API_KEY"
    assert elm["api"] == "openai-completions"
    assert [m["id"] for m in elm["models"]] == ["gpt-4o"]
    assert (tmp_path / "models.json.bak").exists()


def test_register_refuses_without_base_url(tmp_path: Path):
    with pytest.raises(llm.LLMError):
        llm.register_gentle_shell_provider({"ELM_MODEL": "gpt-4o"}, agent_dir=tmp_path)


def test_client_requires_key_and_url():
    with pytest.raises(llm.LLMError, match="ELM_API_KEY"):
        llm.ElmClient({"ELM_BASE_URL": "https://x"})
    with pytest.raises(llm.LLMError, match="ELM_BASE_URL"):
        llm.ElmClient({"ELM_API_KEY": "k"})


def test_gentle_shell_backend_builds_print_mode_command(monkeypatch):
    calls = {}

    def fake_run(argv, **kwargs):
        calls["argv"] = argv
        calls["env"] = kwargs["env"]
        calls["attached"] = Path(next(a for a in argv if a.startswith("@"))[1:]).read_text()

        class R:
            returncode = 0
            stdout = "synthesised text\n"
            stderr = ""

        return R()

    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/gentle-shell" if name == "gentle-shell" else None)
    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    client = llm.ElmClient({"ELM_API_KEY": "k", "ELM_BASE_URL": "https://x/v1", "ELM_MODEL": "gpt-4o"},
                           backend="gentle-shell")
    assert client.complete("hello", system="be brief") == "synthesised text"
    argv = calls["argv"]
    assert argv[:3] == ["/bin/gentle-shell", "--", "-p"]
    assert {"--no-tools", "--no-mcp", "--no-session", "--no-context-files"} <= set(argv)
    assert argv[argv.index("--provider") + 1] == "elm"
    assert argv[argv.index("--model") + 1] == "gpt-4o"
    assert "be brief" in calls["attached"] and "hello" in calls["attached"]
    assert calls["env"]["ELM_API_KEY"] == "k"


def test_gentle_shell_failure_falls_back_to_openai(monkeypatch):
    class R:
        returncode = 1
        stdout = ""
        stderr = "no provider"

    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/gentle-shell")
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: R())
    client = llm.ElmClient({"ELM_API_KEY": "k", "ELM_BASE_URL": "https://x/v1"}, backend="auto")
    monkeypatch.setattr(client, "_openai_complete", lambda prompt, system: "from openai")
    assert client.complete("q") == "from openai"
    assert client.last_backend == "openai"


def test_gentle_shell_prompt_stays_off_the_command_line(monkeypatch):
    calls = {}

    def fake_run(argv, **kwargs):
        calls["argv"] = argv
        attached = [a for a in argv if a.startswith("@")]
        calls["attached"] = Path(attached[0][1:]).read_text() if attached else None
        calls["mode"] = oct(Path(attached[0][1:]).stat().st_mode & 0o777) if attached else None

        class R:
            returncode, stdout, stderr = 0, "ok", ""

        return R()

    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/gentle-shell")
    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    client = llm.ElmClient({"ELM_API_KEY": "k", "ELM_BASE_URL": "https://x/v1"}, backend="gentle-shell")
    client.complete("SECRET-PDF-TEXT", system="sys")
    assert not any("SECRET-PDF-TEXT" in a for a in calls["argv"])
    assert "SECRET-PDF-TEXT" in calls["attached"] and calls["mode"] == "0o600"


def test_unwritable_temp_dir_falls_back_to_openai(monkeypatch):
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/gentle-shell")

    real_open = llm.os.open

    def broken_open(path, *a, **k):
        if str(path).endswith("prompt.md"):
            raise OSError("disk full")
        return real_open(path, *a, **k)

    monkeypatch.setattr(llm.os, "open", broken_open)
    client = llm.ElmClient({"ELM_API_KEY": "k", "ELM_BASE_URL": "https://x/v1"}, backend="auto")
    monkeypatch.setattr(client, "_openai_complete", lambda prompt, system: "fallback")
    assert client.complete("q") == "fallback"


def test_bundled_gentle_shell_is_used_when_not_on_path(tmp_path, monkeypatch):
    bundled = tmp_path / ".tools" / "node_modules" / ".bin"
    bundled.mkdir(parents=True)
    exe = bundled / "gentle-shell"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(llm, "BUNDLED_BIN", bundled)
    monkeypatch.setattr(llm.shutil, "which", lambda name, path=None: None if path is None else str(exe))
    assert llm.gentle_shell_exe() == str(exe)
    env = llm.gentle_shell_env({"PATH": "/usr/bin"})
    assert env["PATH"].split(":")[0] == str(bundled)


def test_gentle_shell_on_path_wins_over_bundled(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "BUNDLED_BIN", tmp_path)
    monkeypatch.setattr(llm.shutil, "which", lambda name, path=None: "/usr/local/bin/gentle-shell" if path is None else None)
    assert llm.gentle_shell_exe() == "/usr/local/bin/gentle-shell"
