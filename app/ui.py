"""Edinburgh Paper Factory: Streamlit UI on http://localhost:8501.

A four-step wizard for students (Connect ELM, Upload your results, Choose your venue,
Generate & download), plus Edit my paper, Settings (connectors and API keys) and Help.
It opens on step 1 while no ELM key is saved.

Run: ``streamlit run app/ui.py --server.port 8501`` (``bin/paper-factory ui`` does this).
"""

from __future__ import annotations

import io
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402

from app import config, connectors, ingest, plugins, runner, tools  # noqa: E402
from app.hooks import HookError, validate_git_url  # noqa: E402
from app.llm import ElmClient, LLMError, register_gentle_shell_provider  # noqa: E402
from app.orchestrator import EXECUTION_ORDER, LABELS, RunContext  # noqa: E402

STEPS: list[tuple[str, str]] = [
    ("connect", "1. Connect ELM"),
    ("upload", "2. Upload your results"),
    ("venue", "3. Choose your venue"),
    ("generate", "4. Generate & download"),
]
STEP_TITLES = dict(STEPS)
RESULT_TYPES = sorted(ext.lstrip(".") for ext in ingest.EXPERIMENT_EXTENSIONS)
FIGURE_TYPES = ["png", "jpg", "jpeg", "pdf"]
SAME_AS_WRITER = "Same as writer model"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
GENTLE_SHELL_MISSING = (
    "Connectors need **Gentle Shell**, which `install.sh` installs for you. It needs "
    "**Node.js 22.19 or newer**: install Node.js, then run `sh install.sh` again."
)
SIGN_IN_HERE = (
    "Finish the sign-in in a browser **on the computer running the app**: the sign-in "
    "page sends you back to 127.0.0.1, which only works there."
)

# Filled by main(); lets buttons jump to another page.
PAGES: dict[str, st.Page] = {}


# ------------------------------------------------------------------ helpers


def values() -> dict[str, str]:
    return config.load_env()


def workspace(vals: dict[str, str]) -> ingest.Workspace:
    return ingest.Workspace(config.default_workspace(vals)).ensure()


def run_paths(ws: ingest.Workspace) -> RunContext:
    """Where the pipeline writes its results (only the paths are used)."""
    return RunContext(ws, {}, writer_model="", reflection_model="")


def secret_field(vals: dict[str, str], key: str) -> dict:
    """Secrets are never sent back to the browser: the field starts empty."""
    saved = bool(vals.get(key))
    return {"value": "", "type": "password",
            "placeholder": "saved: leave empty to keep" if saved else "", "key": f"secret-{key}"}


def current(updates: dict[str, str], vals: dict[str, str], key: str) -> str:
    return (updates.get(key) or "").strip() or vals.get(key, "")


def show(ok: bool, msg: str) -> None:
    (st.success if ok else st.error)(msg)


def flash(kind: str, msg: str) -> None:
    """A message that survives the rerun after an action."""
    st.session_state.setdefault("flash", []).append((kind, msg))


def show_flash() -> None:
    for kind, msg in st.session_state.pop("flash", []):
        getattr(st, kind)(msg)


def save_uploads(files, dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in files or []:
        path = dest / Path(f.name).name
        path.write_bytes(f.getbuffer())
        paths.append(path)
    return paths


def llm_or_error(vals: dict[str, str]) -> ElmClient | None:
    try:
        return ElmClient(vals)
    except LLMError as exc:
        st.error(f"{exc} Finish step 1 (Connect ELM) first.")
        return None


def steps_done(ws: ingest.Workspace, vals: dict[str, str]) -> dict[str, bool]:
    status = ws.status()
    return {
        "connect": bool(vals.get("ELM_API_KEY") and vals.get("ELM_BASE_URL")),
        "upload": status["idea"] and status["experimental_log"],
        "venue": status["template"] and status["guidelines"],
        "generate": run_paths(ws).final_pdf.exists(),
    }


def is_remote_host(host: str | None) -> bool:
    """True when the page is opened from another computer (not localhost)."""
    if not host:
        return False
    host = host.strip().lower()
    if host.startswith("["):
        host = host[1:host.find("]")] if "]" in host else host[1:]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    return host not in LOCAL_HOSTS


def request_host() -> str | None:
    try:
        return st.context.headers.get("Host")
    except Exception:  # no browser request (tests, bare mode)
        return None


def zip_folder(folder: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(folder).as_posix())
    return buf.getvalue()


@st.cache_data(max_entries=2, show_spinner=False)
def latex_zip(folder: str, stamp: float) -> bytes:  # stamp: rebuild only when the folder changed
    return zip_folder(Path(folder))


def done_mark(done: bool) -> None:
    if done:
        st.success("This step is done.", icon=":material/check_circle:")


def hint_if_unfinished(done: dict[str, bool], step: str) -> None:
    keys = [k for k, _ in STEPS]
    missing = [STEP_TITLES[k] for k in keys[:keys.index(step)] if not done[k]]
    if missing:
        st.info("Tip: finish " + ", ".join(f"**{m}**" for m in missing) + " first for the best result.")


def elm_url_moved(updates: dict[str, str], vals: dict[str, str]) -> bool:
    return (updates.get("ELM_BASE_URL") or "").strip().rstrip("/") != (vals.get("ELM_BASE_URL") or "").rstrip("/")


def save_settings(vals: dict[str, str], updates: dict[str, str], remove: list[str]) -> bool:
    """Save a form (step 1 or Settings). Returns True when saved."""
    changes = config.merge_form(updates, remove)
    if ("ELM_BASE_URL" in updates and elm_url_moved(updates, vals) and vals.get("ELM_BASE_URL")
            and vals.get("ELM_API_KEY") and not (updates.get("ELM_API_KEY") or "").strip()):
        # The saved key belongs to the old address: a new address needs the key typed again.
        changes["ELM_API_KEY"] = ""
        flash("warning", "The ELM address changed, so the saved ELM key was removed: paste it again.")
    if changes.get("OVERLEAF_GIT_URL"):
        try:
            validate_git_url(changes["OVERLEAF_GIT_URL"])
        except HookError as exc:
            st.error(str(exc))
            return False
    path = config.save_env(changes)
    flash("success", f"Saved to {path}")
    merged = {**vals, **changes}
    if merged.get("ELM_BASE_URL"):
        try:
            models_json = register_gentle_shell_provider(merged)
            flash("info", f"Gentle Shell can now use ELM (provider `elm` in {models_json}).")
        except LLMError as exc:
            flash("warning", f"Gentle Shell could not be set up for ELM: {exc}")
    return True


def editable(path: Path, key: str) -> None:
    if not path.exists():
        return
    with st.expander(f"Review or edit {path.name}"):
        text = st.text_area(path.name, path.read_text(), height=260, key=f"edit-{key}",
                            label_visibility="collapsed")
        if st.button("Save changes", key=f"save-{key}"):
            path.write_text(text)
            st.success("Saved")


# ------------------------------------------------------------------ step 1


def connect_page() -> None:
    vals = values()
    done = steps_done(workspace(vals), vals)
    st.header("Step 1 · Connect ELM")
    show_flash()
    done_mark(done["connect"])
    st.markdown(
        "ELM is the University of Edinburgh's AI service. The Paper Factory writes your paper with it.\n\n"
        "1. Request an API key inside ELM; copy the API base URL shown with it.\n"
        "2. Paste the key and the base URL below.\n"
        "3. Press **Test connection**, choose a model, then press **Save**."
    )
    updates: dict[str, str] = {}
    updates["ELM_API_KEY"] = st.text_input("Your ELM API key", **secret_field(vals, "ELM_API_KEY"))
    updates["ELM_BASE_URL"] = st.text_input("ELM API base URL", vals.get("ELM_BASE_URL", ""),
                                            placeholder="Paste the base URL shown with your key",
                                            key="elm-base-url")
    if st.button("Test connection", key="test-elm"):
        if elm_url_moved(updates, vals) and not (updates["ELM_API_KEY"] or "").strip():
            # Never send the saved key to an address it was not saved for.
            st.error("The base URL changed: paste your ELM key again to test the new address.")
        else:
            ok, msg, found = connectors.check_elm({**vals, **config.merge_form(updates, [])})
            show(ok, msg)
            if found:
                st.session_state["elm_models"] = found
    models = st.session_state.get("elm_models") or ([vals["ELM_MODEL"]] if vals.get("ELM_MODEL") else [])
    if models:
        chosen = vals.get("ELM_MODEL") or models[0]
        updates["ELM_MODEL"] = st.selectbox("Model that writes your paper", models,
                                            index=models.index(chosen) if chosen in models else 0)
    else:
        st.caption("Press **Test connection** to see the models your key can use.")
    st.caption("A second model that checks the draft can be chosen in Settings (it uses this one by default).")
    if st.button("Save", type="primary", key="save-elm"):
        if save_settings(vals, updates, []):
            st.rerun()


# ------------------------------------------------------------------ step 2


def upload_page() -> None:
    vals = values()
    ws = workspace(vals)
    done = steps_done(ws, vals)
    st.header("Step 2 · Upload your results")
    show_flash()
    done_mark(done["upload"])
    hint_if_unfinished(done, "upload")
    st.markdown("Add every document that shows your results: slides, spreadsheets, notebooks, reports, "
                "data files. The app reads them and writes your **experimental log**.")
    files = st.file_uploader("Your result documents", type=RESULT_TYPES, accept_multiple_files=True, key="exp")
    notes = st.text_area("Describe your research idea in a few sentences", height=140, key="idea-notes",
                         placeholder="What problem do you study, what did you try, and what did you find?")
    with st.expander("Optional: keywords, seed papers, reference PDFs and ready-made figures"):
        keywords = st.text_input("Topic keywords (help find related papers)")
        dois = st.text_area("Seed DOIs (one per line)", height=80)
        pdfs = st.file_uploader("Reference PDFs", type=["pdf"], accept_multiple_files=True, key="idea-pdfs")
        figs = st.file_uploader("Ready-made figures", type=FIGURE_TYPES, accept_multiple_files=True, key="figs")
    if st.button("Build my paper inputs", type="primary", key="build-inputs"):
        build_inputs(ws, vals, files=files, notes=notes, keywords=keywords, dois=dois, pdfs=pdfs, figs=figs)
        st.rerun()
    editable(ws.raw_materials / "idea_sparse.md", "idea")
    editable(ws.raw_materials / "experimental_log.md", "log")


def build_inputs(ws: ingest.Workspace, vals: dict[str, str], *, files, notes: str, keywords: str, dois: str,
                 pdfs, figs) -> None:
    """Build the experimental log and the idea summary; each half reports on its own."""
    if figs:
        flash("success", f"Saved {len(save_uploads(figs, ws.raw_materials / 'figures'))} figures.")
    if files:
        with st.spinner("Reading your result documents..."):
            try:
                out, skipped = ingest.build_experimental_log(
                    ws, save_uploads(files, ws.raw_materials / "uploads" / "experiments"))
                flash("success", f"Experimental log ready ({out.name})."
                      + (f" Skipped: {', '.join(skipped)}." if skipped else ""))
            except ingest.IngestError as exc:
                flash("error", f"Experimental log: {exc}")
    elif not ws.status()["experimental_log"]:
        flash("warning", "Add at least one result document to build the experimental log.")
    dois_list = dois.splitlines()
    if notes.strip() or keywords.strip() or any(d.strip() for d in dois_list) or pdfs:
        if (llm := llm_or_error(vals)) is None:
            flash("error", "Idea summary: connect ELM in step 1 first.")
            return
        with st.spinner("Finding related papers and asking ELM to summarise your idea..."):
            try:
                out = ingest.build_idea(ws, llm, keywords=keywords, dois=dois_list, notes=notes,
                                        pdf_paths=save_uploads(pdfs, ws.raw_materials / "uploads" / "references"),
                                        openalex_key=vals.get("OPENALEX_API_KEY"))
                flash("success", f"Idea summary ready ({out.name}).")
            except ingest.IngestError as exc:
                flash("error", f"Idea summary: {exc}")
    elif not ws.status()["idea"]:
        flash("warning", "Describe your research idea in a few sentences to build the idea summary.")


# ------------------------------------------------------------------ step 3


def venue_page() -> None:
    vals = values()
    ws = workspace(vals)
    done = steps_done(ws, vals)
    st.header("Step 3 · Choose your venue")
    show_flash()
    done_mark(done["venue"])
    hint_if_unfinished(done, "venue")
    venues = ingest.load_venues()
    choice = st.selectbox("Where do you want to submit?", [v["name"] for v in venues], key="venue")
    venue = next(v for v in venues if v["name"] == choice)
    st.caption(f"Page limit: {venue.get('page_limit_hint', 'n/a')}. {venue.get('notes', '')}")
    if st.button("Prepare template and guidelines", type="primary", key="prepare-venue"):
        prepare_template(ws, venue=venue)
        prepare_guidelines(ws, vals, url=venue.get("cfp_url"), text="", venue_name=venue["name"],
                           hint=venue.get("page_limit_hint", ""))
        st.rerun()
    with st.expander("Other venue (my own template or guidelines)"):
        upload = st.file_uploader("LaTeX template (.zip)", type=["zip"], key="tpl-zip")
        name = st.text_input("Venue name", key="custom-venue-name")
        url = st.text_input("Author instructions or call-for-papers URL", key="custom-cfp")
        pasted = st.text_area("...or paste the instructions text", height=100, key="custom-guidelines")
        if st.button("Prepare from my files", key="prepare-custom"):
            if upload:
                prepare_template(ws, zip_path=save_uploads([upload], ws.state_dir / "uploads")[0])
            if url.strip() or pasted.strip():
                prepare_guidelines(ws, vals, url=url.strip() or None, text=pasted,
                                   venue_name=name.strip() or "the target venue", hint="")
            if not (upload or url.strip() or pasted.strip()):
                flash("warning", "Upload a template .zip, or give the instructions URL or text.")
            st.rerun()
    editable(ws.template_dir / "guidelines.md", "guidelines")


def prepare_template(ws: ingest.Workspace, *, venue: dict | None = None, zip_path: Path | None = None) -> None:
    with st.spinner("Downloading the LaTeX template..."):
        try:
            out = ingest.install_template(ws, venue=venue, zip_path=zip_path)
            flash("success", f"Template ready ({out.name}).")
        except ingest.IngestError as exc:
            flash("error", f"Template: {exc} You can upload the .zip under 'Other venue'.")


def prepare_guidelines(ws: ingest.Workspace, vals: dict[str, str], *, url: str | None, text: str,
                       venue_name: str, hint: str) -> None:
    if (llm := llm_or_error(vals)) is None:
        flash("error", "Guidelines: connect ELM in step 1 first.")
        return
    with st.spinner("Reading the author guidelines with ELM..."):
        try:
            out = ingest.build_guidelines(ws, llm, url=url, text=text, venue_name=venue_name, hint=hint)
            flash("success", f"Guidelines ready ({out.name}).")
        except ingest.IngestError as exc:
            flash("error", f"Guidelines: {exc} You can paste them under 'Other venue'.")


# ------------------------------------------------------------------ step 4

STATE_TEXT = {"done": ":green[done]", "working": ":blue[working...]", "error": ":red[stopped]",
              "blocked": ":orange[needs you]", "idle": ":gray[waiting]"}


def render_stages(data: dict, *, alive: bool = True) -> None:
    """``alive`` False: the run is over, so a stage still marked working actually stopped."""
    root = data.get("root", {})
    st.progress(min(max(float(root.get("progress") or 0), 0), 100) / 100, text=root.get("msg") or "")
    stages = data.get("stages", {})
    for stage in EXECUTION_ORDER:
        state = (stages.get(stage) or {}).get("state", "idle")
        if not alive and state == "working":
            state = "error"
        st.markdown(f"- {LABELS[stage]}: {STATE_TEXT.get(state, state)}")


def safe_log(ws: ingest.Workspace) -> str:
    """The run log for the page: saved secrets are hidden (the page may be viewed remotely)."""
    vals = values()
    return runner.log_tail(ws, 40, secrets=[vals.get(k, "") for k in config.SECRET_FIELDS])


@st.fragment(run_every=2)
def live_progress(ws: ingest.Workspace) -> None:
    """Refreshes on its own from stages.json while the run is alive."""
    if not runner.is_running(ws):
        st.rerun()  # the run ended: redraw the whole page (downloads, messages)
    st.info("Your paper is being written. This takes a while; you can leave this page open.")
    render_stages(runner.read_stages(ws))
    if st.button("Cancel", key="cancel-run"):
        runner.cancel(ws)
        flash("warning", "Generation cancelled.")
        st.rerun()
    with st.expander("Technical log"):
        st.code(safe_log(ws) or "(nothing yet)")


def generate_page() -> None:
    vals = values()
    ws = workspace(vals)
    done = steps_done(ws, vals)
    paths = run_paths(ws)
    st.header("Step 4 · Generate & download")
    show_flash()
    done_mark(done["generate"])
    hint_if_unfinished(done, "generate")
    if runner.is_running(ws):
        live_progress(ws)
        return
    last = runner.read_stages(ws)
    state = last.get("root", {}).get("state")
    if state in ("error", "blocked", "working"):
        # "working" here means the run ended without reporting (for example, it was killed).
        st.warning(f"The last run stopped: {last['root'].get('msg') or 'no details'}.")
        render_stages(last, alive=False)
        with st.expander("Technical log"):
            st.code(safe_log(ws) or "(empty)")
    confirmed = True
    if runner.has_edits(ws):
        st.warning("You edited your current paper. Generating a new one replaces it "
                   "(your edits are kept as a backup file).")
        confirmed = st.checkbox("Replace my edited paper with a new one", key="replace-edits")
    if st.button("Generate my paper", type="primary", disabled=not confirmed, key="generate"):
        try:
            runner.start(ws, vals, replace_edits=runner.has_edits(ws) and confirmed)
            st.rerun()
        except runner.RunError as exc:
            st.error(str(exc))
    if paths.final_pdf.exists():
        st.subheader("Your paper")
        col1, col2, col3 = st.columns(3)
        col1.download_button("Download PDF", paths.final_pdf.read_bytes(), file_name="final_paper.pdf",
                             mime="application/pdf", key="dl-pdf")
        if paths.final_dir.is_dir():
            stamp = max((p.stat().st_mtime for p in paths.final_dir.rglob("*")), default=0.0)
            col2.download_button("Download LaTeX (.zip)", latex_zip(str(paths.final_dir), stamp),
                                 file_name="paper_latex.zip", mime="application/zip", key="dl-zip")
        if col3.button("Edit my paper", key="open-editor"):
            st.switch_page(PAGES["edit"])


# ------------------------------------------------------------------ editor (stub)


def edit_page(ws: ingest.Workspace, vals: dict[str, str]) -> None:
    """The visual paper editor (app/editor_page.py): Word-like sections, locked chips, live PDF."""
    from app import editor_page

    editor_page.render(ws, vals)


def editor_page() -> None:
    vals = values()
    st.header("Edit my paper")
    edit_page(workspace(vals), vals)


# ------------------------------------------------------------------ settings


def connectors_section() -> None:
    st.subheader("Connectors")
    st.markdown("Connect your accounts so the Paper Factory can use them. Gentle Shell does the work.")
    if is_remote_host(request_host()):
        st.warning("You are viewing this page from another computer. " + SIGN_IN_HERE)
    catalog = plugins.load_catalog()
    if st.button("Refresh", key="refresh-connectors") or "connector_status" not in st.session_state:
        with st.spinner("Checking your connectors..."):
            st.session_state["connector_status"] = plugins.status(catalog)
    statuses: dict[str, str] = st.session_state["connector_status"]
    if any(statuses.get(c.id) == "unavailable" for c in catalog):
        st.info(GENTLE_SHELL_MISSING)
    badges = {"connected": ":green[connected]", "needs-auth": ":orange[sign-in needed]",
              "not-added": ":gray[not connected]", "conflict": ":red[name already used]",
              "error": ":red[problem]", "unavailable": ":gray[needs Gentle Shell]"}
    for c in catalog:
        state = statuses.get(c.id, "error")
        with st.container(border=True):
            st.markdown(f"**{c.name}** {badges.get(state, state)}")
            st.caption(c.purpose)
            if state == "conflict":
                st.caption(f"Gentle Shell already has another server called '{c.id}'; the app leaves it alone.")
            if state == "connected":
                if st.button(f"Disconnect {c.name}", key=f"disconnect-{c.id}"):
                    try:
                        plugins.disconnect(c)
                        st.session_state.pop("connector_status", None)
                        st.session_state.pop(f"signin-{c.id}", None)
                        flash("success", f"{c.name} disconnected.")
                        st.rerun()
                    except plugins.PluginError as exc:
                        st.error(str(exc))
            elif state != "unavailable":
                if st.button(f"Connect {c.name}", key=f"connect-{c.id}"):
                    try:
                        with st.spinner(f"Starting the {c.name} sign-in..."):
                            st.session_state[f"signin-{c.id}"] = plugins.connect(c) or ""
                    except plugins.PluginError as exc:
                        st.error(str(exc))
            if f"signin-{c.id}" in st.session_state and state != "connected":
                url = st.session_state[f"signin-{c.id}"]
                if url:
                    st.link_button("Finish sign-in", url)
                else:
                    st.caption("The sign-in started but no link appeared yet: press Connect again.")
                st.caption(SIGN_IN_HERE + " Then press **Refresh**.")
            if c.signup_url:
                st.markdown(f"No account yet? [Sign up for {c.name}]({c.signup_url})")


def settings_page() -> None:
    vals = values()
    st.header("Settings")
    show_flash()
    st.caption(f"Secrets are saved only in `{config.env_path()}` (readable only by you), never in the app folder.")
    updates: dict[str, str] = {}

    with st.container(border=True):
        st.subheader("ELM (advanced)")
        st.caption("The ELM key and the writer model are set in step 1.")
        models = list(dict.fromkeys(st.session_state.get("elm_models") or
                                    [m for m in (vals.get("ELM_MODEL"), vals.get("ELM_REFLECTION_MODEL")) if m]))
        options = [SAME_AS_WRITER] + models
        saved = vals.get("ELM_REFLECTION_MODEL") or SAME_AS_WRITER
        choice = st.selectbox("Reflection model (reviews and improves the draft)", options,
                              index=options.index(saved) if saved in options else 0)
        updates["ELM_REFLECTION_MODEL"] = "" if choice == SAME_AS_WRITER else choice

    with st.container(border=True):
        st.subheader("Literature")
        col1, col2 = st.columns(2)
        updates["SEMANTIC_SCHOLAR_API_KEY"] = col1.text_input(
            "SEMANTIC_SCHOLAR_API_KEY (optional, used by Literature Review)",
            **secret_field(vals, "SEMANTIC_SCHOLAR_API_KEY"))
        if col1.button("Test Semantic Scholar") and current(updates, vals, "SEMANTIC_SCHOLAR_API_KEY"):
            show(*connectors.check_semantic_scholar(current(updates, vals, "SEMANTIC_SCHOLAR_API_KEY")))
        updates["OPENALEX_API_KEY"] = col2.text_input(
            "OPENALEX_API_KEY (free at openalex.org/settings/api; keyless use is limited to 100 requests/day)",
            **secret_field(vals, "OPENALEX_API_KEY"))
        if col2.button("Test OpenAlex") and current(updates, vals, "OPENALEX_API_KEY"):
            show(*connectors.check_openalex(current(updates, vals, "OPENALEX_API_KEY")))

    with st.container(border=True):
        connectors_section()

    with st.expander("Advanced (API keys instead of sign-in)"):
        st.markdown("**Miro** (methodology flowchart)")
        col1, col2 = st.columns(2)
        updates["MIRO_ACCESS_TOKEN"] = col1.text_input("MIRO_ACCESS_TOKEN", **secret_field(vals, "MIRO_ACCESS_TOKEN"))
        updates["MIRO_BOARD_ID"] = col2.text_input("MIRO_BOARD_ID", vals.get("MIRO_BOARD_ID", ""),
                                                   help="The id after /board/ in the board URL")
        if st.button("Test Miro") and current(updates, vals, "MIRO_ACCESS_TOKEN") and updates["MIRO_BOARD_ID"]:
            show(*connectors.check_miro(current(updates, vals, "MIRO_ACCESS_TOKEN"), updates["MIRO_BOARD_ID"]))
        st.markdown("**Figures**")
        col1, col2 = st.columns(2)
        updates["FIGURELABS_API_KEY"] = col1.text_input("FIGURELABS_API_KEY",
                                                        **secret_field(vals, "FIGURELABS_API_KEY"))
        if col1.button("Test FigureLabs") and current(updates, vals, "FIGURELABS_API_KEY"):
            show(*connectors.check_figurelabs(current(updates, vals, "FIGURELABS_API_KEY")))
        updates["GEMINI_API_KEY"] = col2.text_input(
            "GEMINI_API_KEY (optional: diagram images and Google Search grounding)",
            **secret_field(vals, "GEMINI_API_KEY"))
        st.markdown("**Overleaf** (optional automatic upload)")
        updates["OVERLEAF_GIT_URL"] = st.text_input("OVERLEAF_GIT_URL (https://git.overleaf.com/<project-id>)",
                                                    **secret_field(vals, "OVERLEAF_GIT_URL"))
        if st.button("Test Overleaf") and current(updates, vals, "OVERLEAF_GIT_URL"):
            show(*connectors.check_overleaf(current(updates, vals, "OVERLEAF_GIT_URL")))
        st.markdown("**Workspace**")
        updates["WORKSPACE_DIR"] = st.text_input("Paper workspace folder", str(config.default_workspace(vals)))

    saved_secrets = [k for k in config.SECRET_FIELDS if vals.get(k)]
    remove = st.multiselect("Remove saved secrets", saved_secrets) if saved_secrets else []
    if st.button("Save settings", type="primary"):
        if save_settings(vals, updates, remove):
            st.rerun()


# ------------------------------------------------------------------ help

HELP = """
## How to install

Paste this into a terminal (Linux or Mac):

```
curl -fsSL https://raw.githubusercontent.com/Nando0912/edinburgh-paper-factory/v0.2.0/get.sh | sh
```

On Ubuntu without `curl`, use `wget -qO- <same address> | sh`. It installs git and Herdr if needed, then
this plugin; the plugin brings its own Python, Node.js and LaTeX. The first install downloads about
1.7 GB and takes 5-10 minutes, so do it before the seminar. **Check my computer** above shows what is
installed.

Then open the Paper Factory UI from Herdr, or run `sh bin/paper-factory ui --open` in the plugin folder.

## How to set up

1. Open **1. Connect ELM**.
2. Request an API key inside ELM and copy the API base URL shown with it.
3. Paste both, press **Test connection**, choose a model and press **Save**.
4. Optional: in **Settings**, connect Miro or FigureLabs, or add literature keys.

## How to use

1. **Upload your results**: add your result documents (slides, spreadsheets, notebooks, reports) and
   describe your research idea in a few sentences. Press **Build my paper inputs**.
2. **Choose your venue**: pick the conference or journal and press **Prepare template and guidelines**.
3. **Generate & download**: press **Generate my paper**. Watch the stages; it takes a while.
   When it is done, download the PDF or the LaTeX files, or press **Edit my paper**.

A green tick means a step is done. You can come back and redo any step.

## How to uninstall

In the plugin folder, run `sh bin/paper-factory uninstall`. It asks first, then removes the app, its
tools and the plugin. Your papers stay in `~/paper-factory`; your saved keys stay too unless you add `--all`.
"""


def tools_log() -> Path:
    return config.config_dir() / "tools-install.log"


def start_tools_install() -> None:
    """Run bin/install-tools.sh in the background; the Help page shows its log."""
    log = tools_log()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as fh:
        proc = subprocess.Popen(["sh", str(tools.SCRIPT)], stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    st.session_state["tools_install_pid"] = proc.pid
    st.session_state["tools_install_proc"] = proc


@st.fragment(run_every=3)
def tools_install_progress() -> None:
    proc = st.session_state.get("tools_install_proc")
    if proc is None:
        return
    lines = [ln for ln in tools_log().read_text(errors="ignore").splitlines() if ln.startswith(("==>", "warning", "error"))]
    if proc.poll() is None:
        st.info("Installing tools... " + (lines[-1].removeprefix("==> ") if lines else "starting"))
    else:
        st.session_state.pop("tools_install_proc", None)
        (st.success if proc.returncode == 0 else st.error)(
            "Tools installed. Press Refresh check." if proc.returncode == 0 else "The install stopped: " +
            (lines[-1] if lines else "see the technical log"))
    with st.expander("Technical log"):
        st.text("\n".join(lines[-20:]) or "(empty)")


def check_computer() -> None:
    st.subheader("Check my computer")
    if st.button("Refresh check", key="refresh-tools") or "tools_report" not in st.session_state:
        st.session_state["tools_report"] = tools.report()
    rows = st.session_state["tools_report"]
    for r in rows:
        col1, col2, col3 = st.columns([2, 4, 4])
        col1.markdown(("✅ " if r["ok"] else "❌ ") + f"**{r['name']}**")
        col2.caption(r["detail"] + (f" · {r['source']}" if r["source"] else ""))
        if not r["ok"]:
            col3.code(r["fix"], language="bash")
    fixable = [r for r in rows if not r["ok"] and r["fix"] == tools.INSTALL_TOOLS]
    if fixable and st.button("Install missing tools", type="primary", key="install-tools",
                             disabled="tools_install_proc" in st.session_state):
        start_tools_install()
    tools_install_progress()


def help_page() -> None:
    st.header("Help")
    check_computer()
    st.markdown(HELP)


# ------------------------------------------------------------------ layout


def sidebar(ws: ingest.Workspace, done: dict[str, bool]) -> None:
    st.sidebar.markdown("**Your progress**")
    for key, title in STEPS:
        st.sidebar.markdown(f"{':green[done]' if done[key] else ':gray[to do]'} · {title}")
    data = runner.read_stages(ws)
    if runner.is_running(ws):
        st.sidebar.markdown(f"**Pipeline:** working ({data.get('root', {}).get('msg') or 'starting'})")
    elif data.get("root", {}).get("state") not in (None, "idle"):
        st.sidebar.markdown(f"**Last run:** {data['root'].get('state')}")
    st.sidebar.caption(f"Workspace: `{ws.root}`")


def first_page(done: dict[str, bool]) -> str:
    if config.needs_setup():
        return "connect"
    return next((k for k, _ in STEPS if not done[k]), "generate")


def main() -> None:
    tools.activate()  # bundled uv, Node.js and LaTeX first on PATH (editor compiles, connectors)
    st.set_page_config(page_title="Edinburgh Paper Factory", page_icon=":scroll:", layout="wide")
    vals = values()
    ws = workspace(vals)
    done = steps_done(ws, vals)
    # Chosen once per visit, so finishing a step does not jump to another page.
    start = st.session_state.setdefault("open_page", first_page(done))
    builders = {"connect": connect_page, "upload": upload_page, "venue": venue_page,
                "generate": generate_page}
    for key, title in STEPS:
        icon = ":material/check_circle:" if done[key] else ":material/radio_button_unchecked:"
        PAGES[key] = st.Page(builders[key], title=title, icon=icon, url_path=key, default=start == key)
    PAGES["edit"] = st.Page(editor_page, title="Edit my paper", icon=":material/edit_document:",
                            url_path="edit", default=start == "edit")
    PAGES["settings"] = st.Page(settings_page, title="Settings", icon=":material/settings:",
                                url_path="settings", default=start == "settings")
    PAGES["help"] = st.Page(help_page, title="Help", icon=":material/help:", url_path="help",
                            default=start == "help")
    nav = st.navigation({
        "Make your paper": [PAGES[k] for k, _ in STEPS],
        "Your paper": [PAGES["edit"]],
        "More": [PAGES["settings"], PAGES["help"]],
    })
    st.sidebar.title("Edinburgh Paper Factory")
    sidebar(ws, done)
    nav.run()


if __name__ == "__main__":
    main()
