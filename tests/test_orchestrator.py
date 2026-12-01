import json
import subprocess
from pathlib import Path

import httpx
import pytest

from app import hooks, orchestrator
from app.ingest import Workspace
from app.osc import StageReporter


def make_inputs(ws: Workspace) -> None:
    ws.ensure()
    (ws.raw_materials / "idea_sparse.md").write_text("# Idea\n")
    (ws.raw_materials / "experimental_log.md").write_text("# Log\n")
    (ws.template_dir / "template.tex").write_text("\\documentclass{article}\n")
    (ws.template_dir / "guidelines.md").write_text("# Rules\n")


class RecordingRunner:
    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def run_stage(self, stage: str, ctx: orchestrator.RunContext) -> str | None:
        self.calls.append(stage)
        if stage == self.fail:
            raise RuntimeError("boom")
        if stage == "refinement":
            ctx.final_pdf.parent.mkdir(parents=True, exist_ok=True)
            ctx.final_pdf.write_bytes(b"%PDF-1.4")
        return None


VALUES = {"ELM_API_KEY": "k", "ELM_BASE_URL": "https://elm.example/v1", "ELM_MODEL": "gpt-4o"}


def pipeline(tmp_path: Path, runner, values=VALUES, out=None):
    ws = Workspace(tmp_path)
    make_inputs(ws)
    reporter = StageReporter(ws.state_dir / "stages.json", write=(out if out is not None else []).append)
    return ws, orchestrator.Pipeline(ws, values, runner=runner, reporter=reporter, interactive=False,
                                     post_hooks=[])


def test_stages_execute_in_dependency_order_and_report_done(tmp_path: Path):
    out: list[str] = []
    runner = RecordingRunner()
    ws, pipe = pipeline(tmp_path, runner, out=out)
    assert pipe.run() == 0
    assert runner.calls == ["outline", "literature", "plotting", "sections", "refinement"]
    data = json.loads((ws.state_dir / "stages.json").read_text())
    assert {s: v["state"] for s, v in data["stages"].items()} == {s: "done" for s in orchestrator.STAGE_IDS}
    assert data["root"]["state"] == "done"
    working = [i for i, s in enumerate(out) if "id=stage/outline" in s and "state=working" in s]
    done = [i for i, s in enumerate(out) if "id=stage/outline" in s and "state=done" in s]
    assert working and done and working[0] < done[0]


def test_display_order_matches_user_spec():
    assert [label for _, label in orchestrator.STAGES] == [
        "Outline", "Literature Review", "Section Writing", "Plotting", "Content Refinement"]


def test_stage_failure_reports_error_and_stops(tmp_path: Path):
    runner = RecordingRunner(fail="literature")
    ws, pipe = pipeline(tmp_path, runner)
    assert pipe.run() == 1
    assert runner.calls == ["outline", "literature"]
    data = json.loads((ws.state_dir / "stages.json").read_text())
    assert data["stages"]["literature"]["state"] == "error"
    assert "boom" in data["stages"]["literature"]["msg"]
    assert data["root"]["state"] == "error"


def test_missing_key_blocks_with_auth(tmp_path: Path):
    ws, pipe = pipeline(tmp_path, RecordingRunner(), values={"ELM_BASE_URL": "https://x"})
    assert pipe.run() == 2
    root = json.loads((ws.state_dir / "stages.json").read_text())["root"]
    assert root == {**root, "state": "blocked", "kind": "auth"}


def test_missing_inputs_block_with_question(tmp_path: Path):
    ws, pipe = pipeline(tmp_path, RecordingRunner())
    (ws.template_dir / "guidelines.md").unlink()
    assert pipe.run() == 2
    root = json.loads((ws.state_dir / "stages.json").read_text())["root"]
    assert root["kind"] == "question" and "guidelines" in root["msg"].lower()


def test_any_elm_model_is_accepted(tmp_path: Path):
    _, pipe = pipeline(tmp_path, RecordingRunner(), values={**VALUES, "ELM_MODEL": "claude-sonnet"})
    assert pipe.run() == 0


def test_figure_requests_take_only_diagrams_from_plotting_plan(tmp_path: Path):
    outline = tmp_path / "outline.json"
    outline.write_text(json.dumps({"plotting_plan": [
        {"plot_type": "plot", "title": "Accuracy", "objective": "bar chart"},
        {"plot_type": "diagram", "title": "Pipeline", "objective": "method overview"}]}))
    assert orchestrator._figure_requests(outline) == ["Pipeline. method overview"]


def test_from_stage_skips_earlier_stages(tmp_path: Path):
    runner = RecordingRunner()
    _, pipe = pipeline(tmp_path, runner)
    assert pipe.run(start="sections") == 0
    assert runner.calls == ["sections", "refinement"]


def test_latex_error_lines_are_extracted():
    log = "This is pdfTeX\n! Undefined control sequence.\nl.12 \\foo\n! Emergency stop.\n"
    assert hooks.latex_errors(log) == ["! Undefined control sequence.", "! Emergency stop."]


def test_miro_export_creates_shapes_before_connectors():
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append((request.url.path, body))
        assert request.headers["authorization"] == "Bearer tok"
        return httpx.Response(201, json={"id": f"item{len(calls)}"})

    graph = {"nodes": [{"id": "a", "label": "Collect"}, {"id": "b", "label": "Train"}],
             "edges": [{"from": "a", "to": "b", "label": "data"}]}
    client = httpx.Client(transport=httpx.MockTransport(handler))
    url = hooks.export_flowchart_to_miro(graph, token="tok", board_id="B1", client=client)
    paths = [p for p, _ in calls]
    assert paths == ["/v2/boards/B1/shapes", "/v2/boards/B1/shapes", "/v2/boards/B1/connectors"]
    assert calls[2][1]["startItem"]["id"] == "item1" and calls[2][1]["endItem"]["id"] == "item2"
    assert url == "https://miro.com/app/board/B1/"


def test_parse_flowchart_json_tolerates_code_fences():
    text = 'Here:\n```json\n{"nodes":[{"id":"a","label":"A"}],"edges":[]}\n```'
    assert hooks.parse_flowchart(text)["nodes"][0]["label"] == "A"
    with pytest.raises(hooks.HookError):
        hooks.parse_flowchart("no json here")


def test_figurelabs_generates_and_downloads(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == "/v1/tasks/t1":
            return httpx.Response(200, json={"status": "succeeded", "output": {"url": "https://cdn.example/f.png"}})
        return httpx.Response(200, content=b"PNG")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    out = hooks.figurelabs_generate("a diagram", tmp_path / "fig.png", api_key="K", client=client,
                                    poll_interval=0)
    assert out.read_bytes() == b"PNG"


def test_overleaf_push_commits_to_remote(tmp_path: Path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(remote)], check=True)
    final = tmp_path / "final"
    (final / "figures").mkdir(parents=True)
    (final / "paper.tex").write_text("tex")
    (final / "figures" / "f.png").write_bytes(b"png")
    hooks.push_to_overleaf(f"file://{remote}", final, tmp_path / "clone",
                           author=("Paper Factory", "paper-factory@localhost"))
    log = subprocess.run(["git", "--git-dir", str(remote), "log", "--name-only", "--format=%s", "master"],
                         capture_output=True, text=True, check=True).stdout
    assert "paper.tex" in log and "figures/f.png" in log


def test_mirror_preview_writes_unique_names_and_index(tmp_path: Path):
    src = tmp_path / "preview"
    src.mkdir()
    for n in ("page-01.png", "page-02.png"):
        (src / n).write_bytes(b"png")
    app_home = tmp_path / "herdr-app"
    (app_home / "mods" / "paper-factory").mkdir(parents=True)
    pdf = tmp_path / "final_paper.pdf"
    first = hooks.mirror_preview(sorted(src.glob("*.png")), pdf, app_home=app_home, stamp="111")
    second = hooks.mirror_preview(sorted(src.glob("*.png")), pdf, app_home=app_home, stamp="222")
    dest = app_home / "mods" / "paper-factory" / ".preview"
    assert first == ["111-page-01.png", "111-page-02.png"]
    assert sorted(p.name for p in dest.glob("*.png")) == ["222-page-01.png", "222-page-02.png"]
    index = json.loads((dest / "index.json").read_text())
    assert index == {"pages": second, "pdf": str(pdf)}


def test_mirror_preview_skips_when_mod_not_installed(tmp_path: Path):
    assert hooks.mirror_preview([], tmp_path / "x.pdf", app_home=tmp_path / "none") == []


def test_blocked_retry_reloads_values_through_loader(tmp_path: Path, monkeypatch):
    ws = Workspace(tmp_path)
    make_inputs(ws)
    (ws.template_dir / "guidelines.md").unlink()
    answers = iter([""])

    def fake_input():
        (ws.template_dir / "guidelines.md").write_text("# Rules\n")  # the user fixes it in the UI
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    reporter = StageReporter(ws.state_dir / "stages.json", write=[].append)
    pipe = orchestrator.Pipeline(ws, VALUES, runner=RecordingRunner(), reporter=reporter, interactive=True,
                                 post_hooks=[], values_loader=lambda: dict(VALUES))
    assert pipe.run() == 0
    assert pipe.values["ELM_API_KEY"] == "k"


def test_crashing_post_hook_does_not_abort_the_run(tmp_path: Path):
    ws = Workspace(tmp_path)
    make_inputs(ws)

    def overleaf_hook(ctx, reporter):
        reporter.connector("overleaf", "working", "pushing")
        raise FileNotFoundError("git")

    reporter = StageReporter(ws.state_dir / "stages.json", write=[].append)
    pipe = orchestrator.Pipeline(ws, VALUES, runner=RecordingRunner(), reporter=reporter, interactive=False,
                                 post_hooks=[overleaf_hook])
    assert pipe.run() == 0
    data = json.loads((ws.state_dir / "stages.json").read_text())
    assert data["root"]["state"] == "done"
    assert data["connectors"]["overleaf"]["state"] == "error"
    assert "overleaf_hook" not in data["connectors"]


def test_overleaf_git_times_out_instead_of_hanging(monkeypatch):
    seen = {}

    def slow(*args, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout"))

    monkeypatch.setattr(hooks.subprocess, "run", slow)
    with pytest.raises(hooks.HookError, match="timed out"):
        hooks._git(["ls-remote", "--", "https://git.overleaf.com/x"])
    assert seen["timeout"] and seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.parametrize("reply", [httpx.Response(200, text="<html>busy</html>"),
                                   httpx.Response(200, json=["not", "an", "object"]),
                                   httpx.Response(200, json={"url": "http://[::1"})])
def test_figurelabs_malformed_reply_is_a_hook_error(tmp_path: Path, reply):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: reply))
    with pytest.raises(hooks.HookError):
        hooks.figurelabs_generate("x", tmp_path / "f.png", api_key="K", client=client, poll_interval=0)


def test_dry_run_does_not_need_the_four_inputs(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(orchestrator.DryRunRunner, "__init__", lambda self, delay=0.0: setattr(self, "delay", 0.0))
    rc = orchestrator.main(["run", "--dry-run", "--workspace", str(tmp_path / "empty-ws")])
    assert rc == 0
    data = json.loads((tmp_path / "empty-ws" / ".paper-factory" / "stages.json").read_text())
    assert data["root"]["state"] == "done"
    assert {v["state"] for v in data["stages"].values()} == {"done"}


def _ctx(tmp_path: Path, values=VALUES) -> orchestrator.RunContext:
    ws = Workspace(tmp_path)
    make_inputs(ws)
    ctx = orchestrator.RunContext(ws, dict(values), writer_model="m", reflection_model="m")
    ctx.raw_draft.parent.mkdir(parents=True, exist_ok=True)
    ctx.raw_draft.write_text("\\section{Methodology}\nWe collect data, then train.\n")
    return ctx


def test_miro_hook_uses_connected_account_without_a_token(tmp_path: Path, monkeypatch):
    from app import plugins
    ctx = _ctx(tmp_path)
    monkeypatch.setattr(plugins, "is_connected", lambda cid: cid == "miro")
    monkeypatch.setattr(orchestrator.ElmClient, "complete",
                        lambda self, prompt, system=None: '{"nodes":[{"id":"a","label":"Collect"}],"edges":[]}')
    asked = {}

    def run_task(cid, prompt, values, **kw):
        asked["cid"], asked["prompt"] = cid, prompt
        return "Created: https://miro.com/app/board/uXjV=/ done"

    monkeypatch.setattr(plugins, "run_task", run_task)
    reporter = StageReporter(ctx.ws.state_dir / "stages.json", write=[].append)
    orchestrator.miro_hook(ctx, reporter)
    entry = json.loads((ctx.ws.state_dir / "stages.json").read_text())["connectors"]["miro"]
    assert asked["cid"] == "miro" and "Collect" in asked["prompt"]
    assert entry["state"] == "done" and entry["url"] == "https://miro.com/app/board/uXjV=/"


def test_miro_hook_is_off_when_neither_token_nor_connection(tmp_path: Path, monkeypatch):
    from app import plugins
    ctx = _ctx(tmp_path)
    monkeypatch.setattr(plugins, "is_connected", lambda cid: False)
    reporter = StageReporter(ctx.ws.state_dir / "stages.json", write=[].append)
    orchestrator.miro_hook(ctx, reporter)
    entry = json.loads((ctx.ws.state_dir / "stages.json").read_text())["connectors"]["miro"]
    assert entry["state"] == "off"


def test_figurelabs_connected_account_downloads_returned_image(tmp_path: Path, monkeypatch):
    from app import plugins
    ctx = _ctx(tmp_path)
    ctx.outline.parent.mkdir(parents=True, exist_ok=True)
    ctx.outline.write_text(json.dumps({"plotting_plan": [{"plot_type": "diagram", "title": "Pipeline overview"}]}))
    monkeypatch.setattr(plugins, "run_task",
                        lambda cid, prompt, values, **kw: "Image: https://cdn.figurelabs.ai/x/fig.png")
    def fake_download(url, dest):
        assert url == "https://cdn.figurelabs.ai/x/fig.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\x89PNG")
        return dest

    monkeypatch.setattr(hooks, "download_image", fake_download)
    figs = orchestrator.figurelabs_figures(ctx, api_key=None)
    assert figs == [{"name": "figurelabs_1.png", "caption": "Pipeline overview"}]
    assert (ctx.figures_dir / "figurelabs_1.png").read_bytes() == b"\x89PNG"


def test_download_image_rejects_non_https_and_non_images(tmp_path: Path):
    with pytest.raises(hooks.HookError, match="non-https"):
        hooks.download_image("http://x.example/a.png", tmp_path / "a.png")
    client = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text="<html>")))
    with pytest.raises(hooks.HookError, match="not an image"):
        hooks.download_image("https://x.example/a.png", tmp_path / "a.png", client=client)
    assert not (tmp_path / "a.png").exists()


def test_download_image_refuses_redirect_away_from_https(tmp_path: Path):
    def handler(req):
        if req.url.scheme == "https":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret.png"})
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    with pytest.raises(hooks.HookError, match="https"):
        hooks.download_image("https://cdn.example/fig.png", tmp_path / "f.png", client=client)
    assert not (tmp_path / "f.png").exists()


def _pdf(path: Path, pages: int) -> Path:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(612, 792)
    doc.save(str(path))
    return path


def test_preview_renders_pages_without_poppler(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(hooks.shutil, "which", lambda name: None)  # no pdftoppm anywhere
    pages = hooks.render_preview(_pdf(tmp_path / "paper.pdf", 3), tmp_path / "preview")
    assert [p.name for p in pages] == ["page-001.png", "page-002.png", "page-003.png"]
    assert pages[0].read_bytes()[:4] == b"\x89PNG"
    index = json.loads((tmp_path / "preview" / "index.json").read_text())
    assert index["pages"] == ["page-001.png", "page-002.png", "page-003.png"]


def test_preview_respects_max_pages_and_replaces_old_pages(tmp_path: Path):
    out = tmp_path / "preview"
    out.mkdir()
    (out / "page-099.png").write_bytes(b"old")
    pages = hooks.render_preview(_pdf(tmp_path / "paper.pdf", 5), out, max_pages=2)
    assert [p.name for p in pages] == ["page-001.png", "page-002.png"]
    assert not (out / "page-099.png").exists()


def test_preview_of_a_broken_pdf_is_a_hook_error(tmp_path: Path):
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"not a pdf")
    with pytest.raises(hooks.HookError, match="preview"):
        hooks.render_preview(bad, tmp_path / "preview")
