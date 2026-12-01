"""Runs PaperOrchestra's five agents on ELM and reports each stage to Herdr.

Usage::

    python -m app.orchestrator run --workspace ~/paper-factory [--from-stage sections] [--dry-run]
    python -m app.orchestrator check-vendor

Stages are driven through paper-orchestra's own agent classes (pinned commit, see install.sh),
wired exactly like ``methods/paper_writer_with_plotting.py::write_single_paper``.
Exit codes: 0 done, 1 a stage failed, 2 blocked (needs the user).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

from app import config, hooks, plugins, tools
from app.ingest import Workspace
from app.llm import ElmClient, LLMError
from app.osc import StageReporter

# Display order (what the board shows, as specified).
STAGES: list[tuple[str, str]] = [
    ("outline", "Outline"),
    ("literature", "Literature Review"),
    ("sections", "Section Writing"),
    ("plotting", "Plotting"),
    ("refinement", "Content Refinement"),
]
STAGE_IDS = [s for s, _ in STAGES]
LABELS = dict(STAGES)
# Execution order: SectionWritingAgent reads figures/info.json, which Plotting writes,
# so Plotting runs before Section Writing (as in paper-orchestra itself).
EXECUTION_ORDER = ["outline", "literature", "plotting", "sections", "refinement"]

EXPECTED_AGENTS = {
    "methods.agents.outline_agent": "OutlineAgent",
    "methods.agents.literature_review_agent": "HybridLiteratureAgent",
    "methods.agents.plotting_agent": "PlottingAgent",
    "methods.agents.section_writing_agent": "SectionWritingAgent",
    "methods.agents.content_refinement_agent": "ContentRefinementAgent",
}


@dataclass
class RunContext:
    ws: Workspace
    values: dict[str, str]
    writer_model: str
    reflection_model: str
    research_cutoff: str = field(default_factory=lambda: date.today().strftime("%Y-%m"))

    @property
    def base_dir(self) -> Path:
        return self.ws.root

    @property
    def latex_dir(self) -> Path:
        return self.ws.output / "latex_writeup"

    @property
    def figures_dir(self) -> Path:
        return self.latex_dir / "figures"

    @property
    def outline(self) -> Path:
        return self.ws.output / "outline.json"

    @property
    def literature_dir(self) -> Path:
        return self.ws.output / "literature_agent_output"

    @property
    def citation_map(self) -> Path:
        return self.literature_dir / "citation_map.json"

    @property
    def raw_draft(self) -> Path:
        return self.latex_dir / "raw_draft_paper.tex"

    @property
    def final_dir(self) -> Path:
        return self.ws.output / "content_refinement_workdir"

    @property
    def final_pdf(self) -> Path:
        return self.ws.output / "final_paper.pdf"

    @property
    def idea(self) -> Path:
        return self.ws.raw_materials / "idea_sparse.md"

    @property
    def experimental_log(self) -> Path:
        return self.ws.raw_materials / "experimental_log.md"

    @property
    def guidelines(self) -> Path:
        return self.latex_dir / "guidelines.md"

    @property
    def template(self) -> Path:
        return self.latex_dir / "template.tex"


class StageRunner(Protocol):
    def run_stage(self, stage: str, ctx: RunContext) -> str | None:
        """Run one stage. Returns an optional note for the board."""


@contextlib.contextmanager
def _cwd(path: Path) -> Iterator[None]:
    old = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


def _import_vendor() -> None:
    vendor = config.vendor_dir()
    if not (vendor / "methods" / "agents").is_dir():
        raise RuntimeError(f"paper-orchestra not found at {vendor}; re-run install.sh")
    if str(vendor) not in sys.path:
        sys.path.insert(0, str(vendor))


def check_vendor() -> list[str]:
    """Return problems with the vendored paper-orchestra (empty list means compatible)."""
    import importlib

    _import_vendor()
    problems = []
    for module, cls in EXPECTED_AGENTS.items():
        try:
            if not hasattr(importlib.import_module(module), cls):
                problems.append(f"{module}.{cls} missing")
        except Exception as exc:  # import errors from upstream dependencies
            problems.append(f"{module}: {exc}")
    return problems


class PaperOrchestraRunner:
    """Calls paper-orchestra's agents with ELM routed through the OpenAI SDK env vars."""

    def __init__(self, values: dict[str, str]) -> None:
        os.environ.update(config.paper_orchestra_env(values))
        _import_vendor()
        from app import elm_shim

        # Rebind paper-orchestra's direct Gemini calls so every text call goes to ELM.
        elm_shim.install(values)
        self.values = values

    def run_stage(self, stage: str, ctx: RunContext) -> str | None:
        with _cwd(ctx.base_dir):
            return getattr(self, f"_{stage}")(ctx)

    def _outline(self, ctx: RunContext) -> str | None:
        from methods.agents.outline_agent import OutlineAgent

        if ctx.latex_dir.exists():
            shutil.rmtree(ctx.latex_dir)
        shutil.copytree(ctx.ws.template_dir, ctx.latex_dir)
        ctx.figures_dir.mkdir(parents=True, exist_ok=True)
        user_figures = ctx.ws.raw_materials / "figures"
        if user_figures.is_dir():
            shutil.copytree(user_figures, ctx.figures_dir, dirs_exist_ok=True)
        OutlineAgent(model_name=ctx.writer_model, cutoff_date=ctx.research_cutoff).run(
            idea_file=str(ctx.idea), experimental_log_file=str(ctx.experimental_log),
            latex_template_file=str(ctx.template), conference_guidelines_file=str(ctx.guidelines),
            output_filepath=str(ctx.outline))
        return None

    def _literature(self, ctx: RunContext) -> str | None:
        from methods.agents.literature_review_agent import HybridLiteratureAgent

        HybridLiteratureAgent(
            idea_path=str(ctx.idea), experimental_log_path=str(ctx.experimental_log),
            latex_template_path=str(ctx.template), conference_guidelines_path=str(ctx.guidelines),
            output_dir=str(ctx.literature_dir), model_name=ctx.writer_model, max_workers=3,
        ).run(outline_path=str(ctx.outline), cutoff_date=ctx.research_cutoff)
        shutil.copy(ctx.literature_dir / "outline_v1.json", ctx.outline)
        shutil.copy(ctx.literature_dir / "updated_template.tex", ctx.template)
        shutil.copy(ctx.literature_dir / "references.bib", ctx.latex_dir / "references.bib")
        return None

    def _plotting(self, ctx: RunContext) -> str | None:
        info_path = ctx.figures_dir / "info.json"
        figures: list[dict] = json.loads(info_path.read_text()) if info_path.exists() else []
        known = {f["name"] for f in figures}
        for img in sorted(ctx.figures_dir.glob("*")):
            if img.suffix.lower() in {".png", ".jpg", ".jpeg", ".pdf"} and img.name not in known:
                figures.append({"name": img.name, "caption": img.stem.replace("_", " ")})
        from methods.agents.plotting_agent import PlottingAgent

        # Data plots: matplotlib code written by the ELM model. Diagrams: Gemini image model
        # when GEMINI_API_KEY is set (the ELM adapter raises otherwise; the agent skips them).
        results = PlottingAgent(model_name=ctx.writer_model, max_critic_rounds=3).run(
            outline_json_path=str(ctx.outline), raw_materials_dir=str(ctx.ws.raw_materials),
            output_filepath=str(ctx.base_dir / "plotting_results.json")) or []
        for plot in results:
            src = ctx.base_dir / plot.get("image_path", "")
            if plot.get("image_path") and src.exists():
                shutil.copy(src, ctx.figures_dir / src.name)
                figures.append({"name": src.name, "caption": plot.get("caption", "")})
        notes = [f"{len(results)} PaperOrchestra figures"]
        if not self.values.get("GEMINI_API_KEY"):
            notes.append("diagrams need GEMINI_API_KEY or FigureLabs")
        figurelabs_key = self.values.get("FIGURELABS_API_KEY")
        if not self.values.get("GEMINI_API_KEY") and (figurelabs_key or plugins.is_connected("figurelabs")):
            added = figurelabs_figures(ctx, figurelabs_key)
            figures += added
            notes.append(f"{len(added)} FigureLabs diagrams")
        info_path.write_text(json.dumps(figures, indent=4))
        return f"{len(figures)} figures; " + "; ".join(notes)

    def _sections(self, ctx: RunContext) -> str | None:
        from methods.agents.section_writing_agent import SectionWritingAgent

        SectionWritingAgent(
            outline_path=str(ctx.outline), template_path=str(ctx.template), idea_path=str(ctx.idea),
            experimental_log_path=str(ctx.experimental_log), citation_map_path=str(ctx.citation_map),
            figures_info_path=str(ctx.figures_dir / "info.json"), guidelines_path=str(ctx.guidelines),
            model_name=ctx.writer_model,
        ).run(output_path=str(ctx.raw_draft))
        return None

    def _refinement(self, ctx: RunContext) -> str | None:
        from methods.agents.content_refinement_agent import ContentRefinementAgent

        if ctx.final_dir.exists():
            shutil.rmtree(ctx.final_dir)
        shutil.copytree(ctx.latex_dir, ctx.final_dir)
        pdf = ContentRefinementAgent(
            experimental_log_path=str(ctx.experimental_log), citation_map_path=str(ctx.citation_map),
            guidelines_path=str(ctx.guidelines), model_name=ctx.reflection_model, max_reflections=3,
            work_dir=str(ctx.final_dir),
        ).run(texfile_path=str(ctx.raw_draft))
        if not pdf or not Path(pdf).exists():
            raise RuntimeError("Content refinement produced no PDF (LaTeX compilation failed); "
                               f"see {ctx.final_dir}")
        shutil.copy(pdf, ctx.final_pdf)
        return None


def _figure_requests(outline: Path, limit: int = 4) -> list[str]:
    """Diagram descriptions from the outline's ``plotting_plan`` (data plots run on ELM)."""
    if not outline.exists():
        return []
    plan = json.loads(outline.read_text()).get("plotting_plan", [])
    requests = []
    for fig in plan:
        kind = str(fig.get("plot_type", "")).lower()
        if kind == "plot" or "chart" in kind:
            continue
        text = ". ".join(str(fig[k]) for k in ("title", "objective") if fig.get(k))
        if text:
            requests.append(text)
    return requests[:limit]


def figurelabs_figures(ctx: RunContext, api_key: str | None) -> list[dict]:
    """Diagrams from FigureLabs: with the API key, else through the student's connected account."""
    figures = []
    for i, request in enumerate(_figure_requests(ctx.outline), start=1):
        name = f"figurelabs_{i}.png"
        try:
            if api_key:
                hooks.figurelabs_generate(f"Publication-quality scientific figure: {request}",
                                          ctx.figures_dir / name, api_key=api_key)
            else:
                reply = plugins.run_task("figurelabs", hooks.FIGURELABS_MCP_PROMPT.format(request=request),
                                         ctx.values)
                url = plugins.first_url(reply)
                if not url:
                    raise hooks.HookError("FigureLabs replied without an image link.")
                hooks.download_image(url, ctx.figures_dir / name)
            figures.append({"name": name, "caption": request[:300]})
        except Exception as exc:  # one bad figure must not stop the Plotting stage
            print(f"  FigureLabs: {type(exc).__name__}: {exc}", flush=True)
    return figures


class DryRunRunner:
    """Exercises the reporting path without LLM calls (``--dry-run``)."""

    def __init__(self, delay: float = 1.5) -> None:
        self.delay = delay

    def run_stage(self, stage: str, ctx: RunContext) -> str | None:
        time.sleep(self.delay)
        if stage == "refinement":
            ctx.final_pdf.parent.mkdir(parents=True, exist_ok=True)
        return "dry run"


PostHook = Callable[[RunContext, StageReporter], None]


def miro_hook(ctx: RunContext, reporter: StageReporter) -> None:
    token, board = ctx.values.get("MIRO_ACCESS_TOKEN"), ctx.values.get("MIRO_BOARD_ID")
    use_token = bool(token and board)
    if not use_token and not plugins.is_connected("miro"):
        reporter.connector("miro", "off", "not configured")
        return
    reporter.connector("miro", "working", "exporting methodology")
    tex_files = sorted(ctx.final_dir.glob("*.tex")) or [ctx.raw_draft]
    tex = max(tex_files, key=lambda p: p.stat().st_mtime).read_text(errors="ignore")
    try:
        text = ElmClient(ctx.values).complete(
            hooks.FLOWCHART_PROMPT.format(method=hooks.extract_method_section(tex)[:12000]))
        graph = hooks.parse_flowchart(text)
        if use_token:
            url = hooks.export_flowchart_to_miro(graph, token=token, board_id=board)
        else:
            target = (f"Draw it on the board with id {board}." if board
                      else "Create a new board named 'Paper methodology' for it.")
            reply = plugins.run_task("miro", hooks.MIRO_MCP_PROMPT.format(target=target, graph=json.dumps(graph)),
                                     ctx.values)
            url = plugins.first_url(reply, "miro.com")
    except (LLMError, hooks.HookError, plugins.PluginError) as exc:
        reporter.connector("miro", "error", str(exc))
        return
    reporter.connector("miro", "done", "flowchart exported" if url else "flowchart drawn (see your Miro boards)",
                       url=url)


def overleaf_hook(ctx: RunContext, reporter: StageReporter) -> None:
    url = ctx.values.get("OVERLEAF_GIT_URL")
    if not url:
        reporter.connector("overleaf", "off", "not configured")
        return
    reporter.connector("overleaf", "working", "pushing")
    try:
        hooks.push_to_overleaf(url, ctx.final_dir, ctx.ws.state_dir / "overleaf")
    except hooks.HookError as exc:
        reporter.connector("overleaf", "error", str(exc))
        return
    project = hooks.public_url(url).removesuffix(".git").replace("git.overleaf.com", "www.overleaf.com/project")
    reporter.connector("overleaf", "done", "pushed", url=project)


def preview_hook(ctx: RunContext, reporter: StageReporter) -> None:
    if not ctx.final_pdf.exists():
        return
    try:
        pages = hooks.render_preview(ctx.final_pdf, ctx.ws.output / "preview")
        hooks.mirror_preview(pages, ctx.final_pdf)
    except (hooks.HookError, OSError) as exc:
        print(f"  Preview: {exc}", flush=True)


miro_hook.connector = "miro"  # type: ignore[attr-defined]
overleaf_hook.connector = "overleaf"  # type: ignore[attr-defined]
preview_hook.connector = "preview"  # type: ignore[attr-defined]
DEFAULT_POST_HOOKS: list[PostHook] = [preview_hook, miro_hook, overleaf_hook]


class Pipeline:
    def __init__(self, ws: Workspace, values: dict[str, str], *, runner: StageRunner | None = None,
                 reporter: StageReporter | None = None, interactive: bool | None = None,
                 post_hooks: list[PostHook] | None = None,
                 values_loader: Callable[[], dict[str, str]] | None = None,
                 require_inputs: bool = True) -> None:
        self.ws = ws.ensure()
        self.values = values
        self.reporter = reporter or StageReporter(ws.state_dir / "stages.json")
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.post_hooks = DEFAULT_POST_HOOKS if post_hooks is None else post_hooks
        self._runner = runner
        self._load_values = values_loader or config.load_env
        # A dry run only exercises the Herdr status path, so it needs no raw materials.
        self.require_inputs = require_inputs

    def preflight(self) -> tuple[str, str] | None:
        """Return (kind, message) when the user must act, else None."""
        missing = [k for k in ("ELM_API_KEY", "ELM_BASE_URL") if not self.values.get(k)]
        if missing:
            return "auth", f"Set {' and '.join(missing)} in step 1 (Connect ELM) of the Paper Factory app"
        labels = {"idea": "Idea summary", "experimental_log": "Experimental log",
                  "template": "LaTeX template", "guidelines": "Guidelines"}
        absent = [labels[k] for k, ok in self.ws.status().items() if not ok] if self.require_inputs else []
        if absent:
            return "question", "Missing inputs: " + ", ".join(absent)
        return None

    def _wait_for_user(self, prompt: str) -> bool:
        if not self.interactive:
            return False
        print(f"\n>>> {prompt}\n    Press Enter to retry, or type q then Enter to stop.", flush=True)
        try:
            return input().strip().lower() != "q"
        except EOFError:
            return False

    def run(self, start: str | None = None) -> int:
        order = EXECUTION_ORDER[EXECUTION_ORDER.index(start):] if start else EXECUTION_ORDER
        if not start:
            self.reporter.reset(STAGE_IDS)
        while (block := self.preflight()) is not None:
            kind, msg = block
            self.reporter.root("blocked", kind=kind, msg=msg)  # type: ignore[arg-type]
            print(f"Blocked: {msg}", flush=True)
            if not self._wait_for_user("Fix this in the Paper Factory UI (localhost:8501)."):
                return 2
            self.values = self._load_values() or self.values
        writer = self.values.get("ELM_MODEL") or "gpt-4o"
        ctx = RunContext(self.ws, self.values, writer_model=writer,
                         reflection_model=self.values.get("ELM_REFLECTION_MODEL") or writer)
        try:
            runner = self._runner or PaperOrchestraRunner(self.values)
        except RuntimeError as exc:
            self.reporter.root("error", msg=str(exc))
            print(f"Error: {exc}", flush=True)
            return 1
        for i, stage in enumerate(order):
            progress = 100 * EXECUTION_ORDER.index(stage) / len(EXECUTION_ORDER)
            while True:
                self.reporter.root("working", progress=progress, msg=LABELS[stage])
                self.reporter.stage(stage, "working", title=LABELS[stage], msg="running")
                print(f"\n=== [{i + 1}/{len(order)}] {LABELS[stage]} ===", flush=True)
                try:
                    note = runner.run_stage(stage, ctx)
                except Exception as exc:  # stage code is upstream; report everything
                    traceback.print_exc()
                    message = f"{type(exc).__name__}: {exc}"
                    self.reporter.stage(stage, "error", title=LABELS[stage], msg=message)
                    self.reporter.root("error", msg=f"{LABELS[stage]} failed")
                    if self._wait_for_user(f"{LABELS[stage]} failed: {message}"):
                        continue
                    return 1
                self.reporter.stage(stage, "done", title=LABELS[stage], msg=note or "done")
                break
        for hook in self.post_hooks:
            # Connectors are optional extras: one failing must not undo a finished paper.
            try:
                hook(ctx, self.reporter)
            except Exception as exc:  # hooks call third-party services and tools
                name = getattr(hook, "connector", None) or getattr(hook, "__name__", "hook").removesuffix("_hook")
                print(f"  {name} failed: {type(exc).__name__}: {exc}", flush=True)
                self.reporter.connector(name, "error", f"{type(exc).__name__}: {exc}")
        self.reporter.root("done", msg=f"Paper ready: {ctx.final_pdf}")
        print(f"\nDone. Final PDF: {ctx.final_pdf}", flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paper-factory")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the PaperOrchestra pipeline")
    run.add_argument("--workspace", type=Path)
    run.add_argument("--from-stage", choices=EXECUTION_ORDER)
    run.add_argument("--dry-run", action="store_true", help="exercise Herdr status without LLM calls")
    sub.add_parser("check-vendor", help="verify the vendored paper-orchestra agents")
    args = parser.parse_args(argv)
    tools.activate()  # LaTeX for the agents' and our compiles, Node for gentle-shell

    if args.cmd == "check-vendor":
        problems = check_vendor()
        print("\n".join(problems) or "paper-orchestra agents OK")
        return 1 if problems else 0

    values = config.load_env()
    ws = Workspace(args.workspace or config.default_workspace(values))
    if args.dry_run:
        def dry_values() -> dict[str, str]:
            return {**config.load_env(), "ELM_API_KEY": "dry", "ELM_BASE_URL": "dry"}

        return Pipeline(ws, dry_values(), runner=DryRunRunner(), post_hooks=[],
                        values_loader=dry_values, require_inputs=False).run(start=args.from_stage)
    return Pipeline(ws, values).run(start=args.from_stage)


if __name__ == "__main__":
    sys.exit(main())
