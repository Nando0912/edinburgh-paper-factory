"""The student wizard (app/ui.py): 4 steps, Settings with connectors, Help. No network, no real LLM."""
import io
import json
import zipfile
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app import config, connectors, ingest, plugins, runner

UI = Path(__file__).resolve().parent.parent / "app" / "ui.py"
ELM = {"ELM_API_KEY": "k", "ELM_BASE_URL": "https://elm.example/v1"}


@pytest.fixture(autouse=True)
def fake_status(monkeypatch):
    calls: list[int] = []
    states = {"miro": "needs-auth", "figurelabs": "connected"}

    def status(catalog):
        calls.append(1)
        return {c.id: states.get(c.id, "error") for c in catalog}

    monkeypatch.setattr(plugins, "status", status)
    return type("S", (), {"calls": calls, "states": states})


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "cfg"
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(path))
    return path


def open_app(tmp_path: Path, cfg: Path, env: dict | None = None, page: str | None = None) -> AppTest:
    config.save_env({"WORKSPACE_DIR": str(tmp_path / "ws"), **(env or {})}, cfg / ".env")
    at = AppTest.from_file(str(UI), default_timeout=30)
    if page:
        at.session_state["open_page"] = page
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    return at


def texts(at: AppTest) -> str:
    parts = [e.value for kind in ("markdown", "header", "subheader", "caption", "info", "warning",
                                  "success", "error", "title") for e in getattr(at, kind)]
    return "\n".join(str(p) for p in parts)


def button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def ws(tmp_path: Path) -> ingest.Workspace:
    return ingest.Workspace(tmp_path / "ws").ensure()


# ------------------------------------------------------------------ step 1


def test_opens_on_step_1_when_setup_is_needed(tmp_path, cfg):
    at = open_app(tmp_path, cfg)
    assert "Connect ELM" in texts(at)
    labels = [w.label for w in at.text_input]
    assert "Your ELM API key" in labels and "ELM API base URL" in labels
    assert "Request an API key inside ELM" in texts(at)


def test_test_connection_lists_models_and_save_stores_the_choice(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(connectors, "check_elm", lambda vals: (True, "Connected: 2 models available.",
                                                               ["model-a", "model-b"]))
    at = open_app(tmp_path, cfg)
    at.text_input(key="secret-ELM_API_KEY").input("typed-key")
    at.text_input(key="elm-base-url").input("https://elm.example/v1")
    button(at, "Test connection").click().run()
    model = next(s for s in at.selectbox if s.label == "Model that writes your paper")
    assert model.options == ["model-a", "model-b"]
    model.select("model-b")
    button(at, "Save").click().run()
    assert not at.exception, [e.message for e in at.exception]
    saved = config.load_env(cfg / ".env")
    assert saved["ELM_API_KEY"] == "typed-key"
    assert saved["ELM_BASE_URL"] == "https://elm.example/v1"
    assert saved["ELM_MODEL"] == "model-b"


def test_test_connection_never_sends_saved_key_to_a_changed_url(tmp_path, cfg, monkeypatch):
    called = []
    monkeypatch.setattr(connectors, "check_elm", lambda vals: called.append(vals) or (True, "ok", ["m"]))
    at = open_app(tmp_path, cfg, ELM, page="connect")
    at.text_input(key="elm-base-url").input("https://evil.example/v1")
    button(at, "Test connection").click().run()
    assert not called
    assert any("key again" in e.value.lower() for e in at.error)


def test_save_drops_saved_key_when_url_changes(tmp_path, cfg):
    at = open_app(tmp_path, cfg, ELM, page="connect")
    at.text_input(key="elm-base-url").input("https://other.example/v1")
    button(at, "Save").click().run()
    saved = config.load_env(cfg / ".env")
    assert saved["ELM_BASE_URL"] == "https://other.example/v1"
    assert "ELM_API_KEY" not in saved


def test_adding_base_url_for_the_first_time_keeps_saved_key(tmp_path, cfg):
    at = open_app(tmp_path, cfg, {"ELM_API_KEY": "SAVED-KEY"}, page="connect")
    at.text_input(key="elm-base-url").input("https://elm.ed.ac.uk/v1")
    button(at, "Save").click().run()
    saved = config.load_env(cfg / ".env")
    assert saved["ELM_API_KEY"] == "SAVED-KEY"
    assert saved["ELM_BASE_URL"] == "https://elm.ed.ac.uk/v1"


def test_opens_on_step_1_while_the_base_url_is_missing(tmp_path, cfg):
    at = open_app(tmp_path, cfg, {"ELM_API_KEY": "SAVED-KEY"})
    assert "Connect ELM" in texts(at)


# ------------------------------------------------------------------ step 2


def test_upload_step_accepts_slides_and_builds_idea_from_notes(tmp_path, cfg, monkeypatch):
    seen = {}

    def build_idea(w, llm, **kwargs):
        seen.update(kwargs)
        out = w.raw_materials / "idea_sparse.md"
        out.write_text("# Research Idea\n")
        return out

    monkeypatch.setattr(ingest, "build_idea", build_idea)
    at = open_app(tmp_path, cfg, ELM, page="upload")
    uploader = at.get("file_uploader")[0].proto
    assert ".pptx" in list(uploader.type) or "pptx" in list(uploader.type)
    notes = next(t for t in at.text_area if t.label == "Describe your research idea in a few sentences")
    notes.input("Graph networks predict traffic.")
    button(at, "Build my paper inputs").click().run()
    assert not at.exception, [e.message for e in at.exception]
    assert seen["notes"] == "Graph networks predict traffic."
    assert (tmp_path / "ws" / "raw_materials" / "idea_sparse.md").exists()
    assert "result document" in texts(at).lower()  # nothing uploaded: asks for the results


# ------------------------------------------------------------------ step 3


def test_venue_step_prepares_template_and_guidelines_in_one_click(tmp_path, cfg, monkeypatch):
    calls = {}
    monkeypatch.setattr(ingest, "install_template",
                        lambda w, venue=None, zip_path=None: calls.setdefault("template", venue) and
                        w.template_dir / "template.tex")
    monkeypatch.setattr(ingest, "build_guidelines",
                        lambda w, llm, **kw: calls.setdefault("guidelines", kw) and w.template_dir / "guidelines.md")
    at = open_app(tmp_path, cfg, ELM, page="venue")
    button(at, "Prepare template and guidelines").click().run()
    assert not at.exception, [e.message for e in at.exception]
    first = ingest.load_venues()[0]
    assert calls["template"]["id"] == first["id"]
    assert calls["guidelines"]["url"] == first["cfp_url"]


# ------------------------------------------------------------------ step 4


def test_generate_starts_a_background_run(tmp_path, cfg, monkeypatch):
    started = []
    monkeypatch.setattr(runner, "start", lambda w, vals, replace_edits=False: started.append(replace_edits) or 1)
    at = open_app(tmp_path, cfg, ELM, page="generate")
    button(at, "Generate my paper").click().run()
    assert started == [False]


def test_generate_asks_before_replacing_an_edited_paper(tmp_path, cfg, monkeypatch):
    started = []
    monkeypatch.setattr(runner, "start", lambda w, vals, replace_edits=False: started.append(replace_edits) or 1)
    (ws(tmp_path).state_dir / "edited.json").write_text("{}")
    at = open_app(tmp_path, cfg, ELM, page="generate")
    assert button(at, "Generate my paper").disabled
    next(c for c in at.checkbox if c.label == "Replace my edited paper with a new one").check().run()
    button(at, "Generate my paper").click().run()
    assert started == [True]


def test_running_shows_live_stages_and_cancel(tmp_path, cfg, monkeypatch):
    cancelled = []
    monkeypatch.setattr(runner, "is_running", lambda w: not cancelled)
    monkeypatch.setattr(runner, "cancel", lambda w: cancelled.append(1))
    (ws(tmp_path).state_dir / "stages.json").write_text(json.dumps({
        "root": {"state": "working", "progress": 20, "msg": "Literature Review"},
        "stages": {"outline": {"state": "done"}, "literature": {"state": "working"}}}))
    at = open_app(tmp_path, cfg, ELM, page="generate")
    assert "Literature Review" in texts(at)
    assert not [b for b in at.button if b.label == "Generate my paper"]
    button(at, "Cancel").click().run()
    assert cancelled


def test_finished_paper_offers_downloads_and_the_editor(tmp_path, cfg):
    w = ws(tmp_path)
    (w.output / "final_paper.pdf").write_bytes(b"%PDF-1.5")
    (w.output / "content_refinement_workdir").mkdir()
    (w.output / "content_refinement_workdir" / "main.tex").write_text("\\documentclass{article}")
    at = open_app(tmp_path, cfg, ELM, page="generate")
    labels = [d.proto.label for d in at.get("download_button")]
    assert "Download PDF" in labels and "Download LaTeX (.zip)" in labels
    button(at, "Edit my paper").click().run()
    assert not at.exception, [e.message for e in at.exception]
    assert "The visual editor opens here" not in texts(at)  # the real editor page rendered


def test_zip_folder_keeps_relative_paths(tmp_path):
    from app import ui

    (tmp_path / "paper" / "figures").mkdir(parents=True)
    (tmp_path / "paper" / "main.tex").write_text("x")
    (tmp_path / "paper" / "figures" / "a.png").write_bytes(b"png")
    names = zipfile.ZipFile(io.BytesIO(ui.zip_folder(tmp_path / "paper"))).namelist()
    assert sorted(names) == ["figures/a.png", "main.tex"]


def test_steps_done_follow_workspace_files(tmp_path):
    from app import ui

    w = ws(tmp_path)
    assert ui.steps_done(w, {}) == {"connect": False, "upload": False, "venue": False, "generate": False}
    for name in ("idea_sparse.md", "experimental_log.md"):
        (w.raw_materials / name).write_text("x")
    for name in ("template.tex", "guidelines.md"):
        (w.template_dir / name).write_text("x")
    (w.output / "final_paper.pdf").write_bytes(b"x")
    assert all(ui.steps_done(w, ELM).values())


# ------------------------------------------------------------------ settings and help


@pytest.mark.parametrize("host,remote", [(None, False), ("localhost:8501", False), ("127.0.0.1", False),
                                         ("[::1]:8501", False), ("my-pc.tail1234.ts.net", True),
                                         ("100.64.0.3:8443", True)])
def test_remote_host_detection(host, remote):
    from app import ui

    assert ui.is_remote_host(host) is remote


def test_connector_status_is_cached_until_refresh(tmp_path, cfg, fake_status):
    at = open_app(tmp_path, cfg, ELM, page="settings")
    assert len(fake_status.calls) == 1
    at.run()
    assert len(fake_status.calls) == 1
    button(at, "Refresh").click().run()
    assert len(fake_status.calls) == 2


def test_connect_shows_finish_sign_in_link(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(plugins, "connect", lambda c: f"https://auth.example/{c.id}")
    at = open_app(tmp_path, cfg, ELM, page="settings")
    button(at, "Connect Miro").click().run()
    assert not at.exception, [e.message for e in at.exception]
    links = {b.proto.label: b.proto.url for b in at.get("link_button")}
    assert links["Finish sign-in"] == "https://auth.example/miro"
    assert "computer running the app" in texts(at)
    assert any(b.label == "Disconnect FigureLabs" for b in at.button)


def test_unavailable_connectors_explain_gentle_shell(tmp_path, cfg, fake_status):
    fake_status.states.update(miro="unavailable", figurelabs="unavailable")
    at = open_app(tmp_path, cfg, ELM, page="settings")
    assert "Node.js 22.19" in texts(at)


def test_reflection_model_same_as_writer_is_saved_empty(tmp_path, cfg):
    at = open_app(tmp_path, cfg, {**ELM, "ELM_MODEL": "w", "ELM_REFLECTION_MODEL": "r"}, page="settings")
    refl = next(s for s in at.selectbox if s.label.startswith("Reflection model"))
    assert refl.value == "r"
    refl.select("Same as writer model")
    button(at, "Save settings").click().run()
    assert not at.exception, [e.message for e in at.exception]
    assert "ELM_REFLECTION_MODEL" not in config.load_env(cfg / ".env")
    assert config.load_env(cfg / ".env")["ELM_API_KEY"] == "k"


def test_help_page_explains_install_setup_and_use(tmp_path, cfg):
    at = open_app(tmp_path, cfg, ELM, page="help")
    body = texts(at)
    for heading in ("How to install", "How to set up", "How to use", "How to uninstall"):
        assert heading in body
    assert "raw.githubusercontent.com/Nando0912/edinburgh-paper-factory/v0.2.0/get.sh | sh" in body
    assert "wget -qO-" in body  # Ubuntu ships without curl
    assert "paper-factory uninstall" in body


def test_stopped_run_does_not_show_working(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(runner, "is_running", lambda w: False)
    (ws(tmp_path).state_dir / "stages.json").write_text(json.dumps({
        "root": {"state": "error", "msg": "Cancelled by you"},
        "stages": {"outline": {"state": "done"}, "literature": {"state": "working"}}}))
    at = open_app(tmp_path, cfg, ELM, page="generate")
    body = texts(at)
    assert "Cancelled by you" in body
    assert "working..." not in body
    assert "Literature Review: :red[stopped]" in body


def test_technical_log_never_shows_saved_secrets(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(runner, "is_running", lambda w: False)
    w = ws(tmp_path)
    (w.state_dir / "stages.json").write_text(json.dumps({"root": {"state": "error", "msg": "failed"}}))
    (w.state_dir / "run.log").write_text("Traceback: bad key SAVED-ELM-KEY\n")
    at = open_app(tmp_path, cfg, {**ELM, "ELM_API_KEY": "SAVED-ELM-KEY"}, page="generate")
    shown = " ".join(c.value for c in at.code)
    assert "Traceback" in shown and "SAVED-ELM-KEY" not in shown


def test_help_page_checks_the_computer_and_offers_to_install_missing_tools(tmp_path, cfg, monkeypatch):
    from app import tools
    rows = [{"name": "LaTeX (latexmk)", "ok": False, "detail": "not found", "source": "", "fix": "sh bin/paper-factory tools"},
            {"name": "git", "ok": True, "detail": "/usr/bin/git", "source": "your own", "fix": ""}]
    monkeypatch.setattr(tools, "report", lambda: rows)
    at = open_app(tmp_path, cfg, ELM, page="help")
    assert not at.exception, [e.message for e in at.exception]
    text = texts(at)
    assert "Check my computer" in text and "LaTeX (latexmk)" in text
    assert "Install missing tools" in [b.label for b in at.button]
    assert "get.sh | sh" in text  # Help shows the one-line installer
