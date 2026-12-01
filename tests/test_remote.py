"""Regression tests for the remote (Tailscale) verifier findings."""

import re
import subprocess
from pathlib import Path

import pytest

from app import config, connectors

ROOT = Path(__file__).resolve().parent.parent
MAIN_JS = (ROOT / "herdr-app" / "mods" / "paper-factory" / "main.js").read_text()


def copy_script() -> str:
    return re.search(r"const script = '(.*)';", MAIN_JS).group(1)


@pytest.mark.parametrize("name", ["../../../../escaped.txt", "../x.png", ".hidden.png", "a/b.png", "x.png;id", ""])
def test_preview_copy_refuses_unsafe_page_names(tmp_path: Path, name):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "hc").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
    (fakebin / "hc").chmod(0o755)
    src = tmp_path / "src.png"
    src.write_bytes(b"PWNED")
    dest = tmp_path / "app" / "mods" / "paper-factory" / ".preview-remote"
    env = {"PATH": f"{fakebin}:/usr/bin:/bin"}
    out = subprocess.run(["sh", "-c", copy_script(), "sh", "pc", str(src), str(dest), name], env=env)
    assert out.returncode != 0
    written = [p for p in tmp_path.rglob("*") if p.is_file() and p.read_bytes() == b"PWNED" and p != src]
    assert written == []


def test_preview_copy_accepts_real_page_names(tmp_path: Path):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "hc").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
    (fakebin / "hc").chmod(0o755)
    src = tmp_path / "src.png"
    src.write_bytes(b"PNGDATA")
    dest = tmp_path / "dest"
    subprocess.run(["sh", "-c", copy_script(), "sh", "pc", str(src), str(dest), "1764000000-page-01.png"],
                   env={"PATH": f"{fakebin}:/usr/bin:/bin"}, check=True)
    assert (dest / "1764000000-page-01.png").read_bytes() == b"PNGDATA"


def test_mod_validates_page_names_and_only_opens_https():
    assert "SAFE_PAGE" in MAIN_JS and "SAFE_PAGE.test(" in MAIN_JS
    assert "safeUrl(" in MAIN_JS


def test_changed_base_url_needs_the_key_retyped(tmp_path: Path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(cfg))
    config.save_env({"ELM_API_KEY": "SAVED-KEY", "ELM_BASE_URL": "https://elm.ed.ac.uk/v1",
                     "WORKSPACE_DIR": str(tmp_path / "ws")}, cfg / ".env")
    sent = []
    monkeypatch.setattr(connectors, "check_elm", lambda values: sent.append(values) or (True, "ok", ["gpt-4o"]))
    at = AppTest.from_file(str(ROOT / "app" / "ui.py"), default_timeout=30)
    at.session_state["open_page"] = "connect"
    at.run()
    at.text_input(key="elm-base-url").input("https://attacker.example/v1").run()
    next(b for b in at.button if b.label == "Test connection").click().run()
    assert not any(v.get("ELM_API_KEY") == "SAVED-KEY" for v in sent)
    assert not at.exception


def test_saving_new_base_url_without_key_drops_saved_key(tmp_path: Path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(cfg))
    config.save_env({"ELM_API_KEY": "SAVED-KEY", "ELM_BASE_URL": "https://elm.ed.ac.uk/v1",
                     "WORKSPACE_DIR": str(tmp_path / "ws")}, cfg / ".env")
    monkeypatch.setattr("app.llm.register_gentle_shell_provider", lambda *a, **k: cfg / "models.json")
    at = AppTest.from_file(str(ROOT / "app" / "ui.py"), default_timeout=30)
    at.session_state["open_page"] = "connect"
    at.run()
    at.text_input(key="elm-base-url").input("https://attacker.example/v1").run()
    next(b for b in at.button if b.label == "Save").click().run()
    saved = config.load_env(cfg / ".env")
    assert saved["ELM_BASE_URL"] == "https://attacker.example/v1"
    assert "ELM_API_KEY" not in saved
    labels = [b.label for b in at.button]
    assert "Test connection" in labels  # the rest of step 1 still renders


def test_adding_base_url_for_the_first_time_keeps_saved_key(tmp_path: Path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(cfg))
    config.save_env({"ELM_API_KEY": "SAVED-KEY", "WORKSPACE_DIR": str(tmp_path / "ws")}, cfg / ".env")
    at = AppTest.from_file(str(ROOT / "app" / "ui.py"), default_timeout=30)
    at.session_state["open_page"] = "connect"
    at.run()
    at.text_input(key="elm-base-url").input("https://elm.ed.ac.uk/v1").run()
    next(b for b in at.button if b.label == "Save").click().run()
    assert config.load_env(cfg / ".env")["ELM_API_KEY"] == "SAVED-KEY"
