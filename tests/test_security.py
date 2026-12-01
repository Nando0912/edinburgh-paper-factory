"""Regression tests for the independent verifier's findings (B1-B3, N2, N4, N5)."""

import io
import subprocess
import zipfile
from pathlib import Path

import pytest

from app import config, connectors, hooks, ingest, llm

INJECTION = "--upload-pack=touch {marker}; git-upload-pack"


def _repo_with_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    subprocess.run(["git", "-C", str(work), "remote", "add", "origin", str(remote)], check=True)
    return work


def test_b2_overleaf_check_does_not_run_injected_option(tmp_path: Path, monkeypatch):
    marker = tmp_path / "PWNED"
    monkeypatch.chdir(_repo_with_remote(tmp_path))
    ok, _ = connectors.check_overleaf(INJECTION.format(marker=marker))
    assert not marker.exists()
    assert not ok


def test_b2_overleaf_push_rejects_option_like_url(tmp_path: Path, monkeypatch):
    marker = tmp_path / "PWNED"
    monkeypatch.chdir(_repo_with_remote(tmp_path))
    with pytest.raises(hooks.HookError):
        hooks.push_to_overleaf(INJECTION.format(marker=marker), tmp_path, tmp_path / "clone")
    assert not marker.exists()


@pytest.mark.parametrize("url", ["-x", "ext::sh -c id", "git@overleaf:x", ""])
def test_b2_validate_git_url_rejects_non_urls(url):
    with pytest.raises(hooks.HookError):
        hooks.validate_git_url(url)


def test_b3_env_values_are_not_interpolated(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ELM_API_KEY", "real-secret")
    env = tmp_path / ".env"
    config.save_env({"D": "${HOME}", "P": "${ELM_API_KEY}", "Q": 'a"b#c$$d\\e'}, env)
    values = config.load_env(env)
    assert values["D"] == "${HOME}"
    assert values["P"] == "${ELM_API_KEY}"
    assert values["Q"] == 'a"b#c$$d\\e'


@pytest.mark.parametrize("page,expected", [
    ("connect", {"Your ELM API key"}),
    ("settings", {"SEMANTIC_SCHOLAR_API_KEY", "OPENALEX_API_KEY", "MIRO_ACCESS_TOKEN", "FIGURELABS_API_KEY",
                  "GEMINI_API_KEY", "OVERLEAF_GIT_URL"}),
])
def test_b1_ui_never_renders_saved_secrets(tmp_path: Path, monkeypatch, page, expected):
    from streamlit.testing.v1 import AppTest

    from app import plugins

    monkeypatch.setattr(plugins, "status", lambda catalog: {c.id: "not-added" for c in catalog})
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(cfg))
    secrets = {k: f"FAKESECRET_{k}" for k in config.SECRET_FIELDS}
    config.save_env({**secrets, "WORKSPACE_DIR": str(tmp_path / "ws"), "ELM_BASE_URL": "https://elm.example/v1"},
                    cfg / ".env")
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app" / "ui.py"), default_timeout=30)
    at.session_state["open_page"] = page
    at.run()
    assert not at.exception
    labels = {w.label.split(" (")[0] for w in at.text_input}
    assert expected <= labels, f"the {page} page did not render its secret fields: {labels}"
    rendered = " ".join(str(w.value) for w in at.text_input) + " " + " ".join(
        str(getattr(w, "value", "")) for w in at.text_area)
    for value in secrets.values():
        assert value not in rendered


def test_b1_empty_secret_field_keeps_saved_value(tmp_path: Path):
    env = tmp_path / ".env"
    config.save_env({"ELM_API_KEY": "kept"}, env)
    config.save_env(config.merge_form({"ELM_API_KEY": "", "MIRO_BOARD_ID": "b"}, remove=[]), env)
    assert config.load_env(env)["ELM_API_KEY"] == "kept"
    config.save_env(config.merge_form({"ELM_API_KEY": ""}, remove=["ELM_API_KEY"]), env)
    assert "ELM_API_KEY" not in config.load_env(env)


def test_n2_gentle_shell_runs_without_extensions():
    assert "--no-extensions" in llm.SAFE_PRINT_FLAGS


def test_n4_public_url_strips_credentials():
    assert hooks.public_url("https://git:olp_TOKEN@git.overleaf.com/abc123") == "https://git.overleaf.com/abc123"


def test_n5_odd_zip_layouts_raise_ingest_error(tmp_path: Path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("d")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "target")
        zf.writestr("d/x.tex", "\\documentclass{article}\\begin{document}\\end{document}")
    path = tmp_path / "odd.zip"
    path.write_bytes(buf.getvalue())
    with pytest.raises(ingest.IngestError):
        ingest.install_template(ingest.Workspace(tmp_path / "ws"), zip_path=path)


def test_ui_module_compiles():
    import py_compile

    py_compile.compile(str(Path(__file__).resolve().parent.parent / "app" / "ui.py"), doraise=True)


def test_connector_test_buttons_run_without_errors(tmp_path: Path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(cfg))
    config.save_env({"ELM_API_KEY": "k", "MIRO_ACCESS_TOKEN": "t", "MIRO_BOARD_ID": "b",
                     "WORKSPACE_DIR": str(tmp_path / "ws")}, cfg / ".env")
    monkeypatch.setattr(connectors, "check_miro", lambda token, board: (True, f"checked {token}/{board}"))
    from app import plugins

    monkeypatch.setattr(plugins, "status", lambda catalog: {c.id: "not-added" for c in catalog})
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app" / "ui.py"), default_timeout=30)
    at.session_state["open_page"] = "settings"
    at.run()
    next(b for b in at.button if b.label == "Test Miro").click().run()
    assert not at.exception, [e.message for e in at.exception]
    assert any("checked t/b" in s.value for s in at.success)
