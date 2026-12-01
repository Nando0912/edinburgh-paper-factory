"""The "Edit my paper" page: Word-like editing of the generated paper, inside the Streamlit app.

``render(ws, values)`` is the only entry point. The editable surface is a small build-free
Streamlit component; it builds its DOM from data with ``textContent`` (the paper and ELM output
are untrusted, so they never go through ``innerHTML``).
"""
from __future__ import annotations

import streamlit as st

from app import editor
from app.ingest import Workspace
from app.llm import ElmClient, LLMError
from app.orchestrator import RunContext

CSS = """
.pfe-root { font-family: Georgia, 'Times New Roman', serif; color: var(--st-text-color, #1f2328); }
.pfe-toolbar { display: flex; gap: 6px; align-items: center; padding: 6px 0 10px; flex-wrap: wrap;
  font-family: system-ui, sans-serif; }
.pfe-toolbar button { border: 1px solid #c9ced6; background: #fff; color: #1f2328; border-radius: 6px;
  padding: 4px 12px; font-size: 14px; cursor: pointer; }
.pfe-toolbar button:hover { background: #f1f3f6; }
.pfe-toolbar .pfe-save { background: #0b6bcb; border-color: #0b6bcb; color: #fff; font-weight: 600; }
.pfe-toolbar .pfe-save:hover { background: #0a5aab; }
.pfe-status { font-size: 13px; color: #6a737d; margin-left: 6px; }
.pfe-page { background: #fff; color: #1f2328; border: 1px solid #d8dde3; border-radius: 8px;
  padding: 18px 22px; box-shadow: 0 1px 3px rgba(0,0,0,.06); }
.pfe-para { white-space: pre-wrap; line-height: 1.6; font-size: 16px; padding: 4px 6px; margin: 0 0 10px;
  border-radius: 4px; outline: none; min-height: 1.6em; }
.pfe-para:focus { background: #f7fafd; box-shadow: inset 0 0 0 1px #b6d4f2; }
.pfe-chip { display: inline-block; font-family: system-ui, sans-serif; font-size: 12.5px; line-height: 1.4;
  padding: 0 7px; margin: 0 1px; border-radius: 999px; background: #e8f0fe; color: #174ea6;
  border: 1px solid #c6dafc; user-select: all; cursor: default; vertical-align: baseline; white-space: nowrap; }
.pfe-chip[data-kind="math"], .pfe-chip[data-kind="displaymath"] { background: #f3e8fd; color: #6b21a8; border-color: #e0c8fa; }
.pfe-chip[data-kind="comment"] { background: #f1f3f5; color: #6a737d; border-color: #e1e4e8; }
.pfe-block { font-family: system-ui, sans-serif; font-size: 13.5px; color: #3d4451; background: #f6f8fa;
  border: 1px dashed #c9ced6; border-radius: 8px; padding: 8px 12px; margin: 6px 0 12px; cursor: default; }
.pfe-block::before { content: "🔒 "; }
.pfe-empty { color: #6a737d; font-style: italic; font-family: system-ui, sans-serif; }
"""

JS = r"""
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function chipNode(seg) {
  const chip = el('span', 'pfe-chip', seg.label);
  chip.contentEditable = 'false';
  chip.dataset.chip = seg.id;
  chip.dataset.kind = seg.kind || '';
  chip.title = seg.src;  // tooltip shows the exact LaTeX
  return chip;
}

function textNode(seg) {
  let node = document.createTextNode(seg.text);
  if (seg.i) { const w = el('i'); w.appendChild(node); node = w; }
  if (seg.b) { const w = el('b'); w.appendChild(node); node = w; }
  return node;
}

function readPara(root) {
  const out = [];
  const push = (text, b, i) => {
    if (!text) return;
    const last = out[out.length - 1];
    if (last && last.t === 'text' && last.b === b && last.i === i) last.text += text;
    else out.push({ t: 'text', text, b, i });
  };
  const walk = (node, b, i) => {
    for (const child of node.childNodes) {
      if (child.nodeType === 3) { push(child.nodeValue, b, i); continue; }
      if (child.nodeType !== 1) continue;
      if (child.dataset && child.dataset.chip) { out.push({ t: 'chip', id: child.dataset.chip }); continue; }
      const tag = child.tagName;
      if (tag === 'BR') { push('\n', b, i); continue; }
      let nb = b, ni = i;
      if (tag === 'B' || tag === 'STRONG') nb = true;
      if (tag === 'I' || tag === 'EM') ni = true;
      const st = child.style;
      if (st) {
        if (st.fontWeight === 'bold' || parseInt(st.fontWeight, 10) >= 600) nb = true;
        if (st.fontWeight === 'normal' || st.fontWeight === '400') nb = false;
        if (st.fontStyle === 'italic') ni = true;
        if (st.fontStyle === 'normal') ni = false;
      }
      if ((tag === 'DIV' || tag === 'P') && out.length) push('\n', b, i);
      walk(child, nb, ni);
    }
  };
  walk(root, false, false);
  return out;
}

export default function (component) {
  const { data, parentElement, setTriggerValue } = component;
  if (!data) return;
  const old = parentElement.querySelector('.pfe-root');
  // Streamlit reruns (page arrows, Ask ELM) must not wipe unsaved typing.
  if (old && old.dataset.rev === data.rev) return;
  if (old) old.remove();

  const root = el('div', 'pfe-root');
  root.dataset.rev = data.rev;
  const bar = el('div', 'pfe-toolbar');
  const status = el('span', 'pfe-status', '');
  const button = (label, cls, title, action) => {
    const b = el('button', cls, label);
    b.type = 'button';
    b.title = title;
    b.addEventListener('mousedown', (e) => e.preventDefault());  // keep the text selection
    b.addEventListener('click', action);
    bar.appendChild(b);
    return b;
  };
  const exec = (cmd) => () => {
    try { document.execCommand('styleWithCSS', false, false); } catch (e) {}
    document.execCommand(cmd, false, null);
  };
  const bold = button('B', 'pfe-bold', 'Bold (Ctrl+B)', exec('bold'));
  bold.style.fontWeight = '700';
  const ital = button('I', 'pfe-italic', 'Italic (Ctrl+I)', exec('italic'));
  ital.style.fontStyle = 'italic';
  button('↶ Undo', 'pfe-undo', 'Undo (Ctrl+Z)', exec('undo'));
  const page = el('div', 'pfe-page');
  const paras = [];
  button('💾 Save and update PDF', 'pfe-save', 'Save your changes and rebuild the PDF', () => {
    const out = {};
    for (const p of paras) out[p.dataset.pid] = readPara(p);
    status.textContent = 'Saving…';
    setTriggerValue('save', { rev: data.rev, sha: data.sha, section: data.section, paras: out });
  });
  bar.appendChild(status);

  for (const item of data.items) {
    if (item.kind === 'block') {
      if (item.hidden) continue;
      const block = el('div', 'pfe-block', item.label);
      block.contentEditable = 'false';
      block.title = item.src;
      page.appendChild(block);
      continue;
    }
    const p = el('div', 'pfe-para');
    p.contentEditable = 'true';
    p.spellcheck = true;
    p.dataset.pid = item.id;
    for (const seg of item.segs) p.appendChild(seg.t === 'chip' ? chipNode(seg) : textNode(seg));
    p.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); document.execCommand('insertLineBreak'); }
    });
    p.addEventListener('paste', (e) => {
      e.preventDefault();
      const text = (e.clipboardData || window.clipboardData).getData('text/plain');
      document.execCommand('insertText', false, text);
    });
    p.addEventListener('input', () => { status.textContent = 'Unsaved changes'; });
    page.appendChild(p);
    paras.push(p);
  }
  if (!paras.length) page.appendChild(el('div', 'pfe-empty', 'This section has no text to edit.'));
  root.appendChild(bar);
  root.appendChild(page);
  parentElement.appendChild(root);
}
"""

_EDITOR = st.components.v2.component("paper_factory_editor", css=CSS, js=JS, isolate_styles=False)


def _flash(kind: str, msg: str) -> None:
    st.session_state.setdefault("pfe-flash", []).append((kind, msg))


def _show_flash() -> None:
    for kind, msg in st.session_state.pop("pfe-flash", []):
        getattr(st, kind)(msg)


def _report_compile(result: editor.CompileResult) -> None:
    if result.ok:
        _flash("success", "Done. The PDF on the right is up to date.")
        if result.warning:
            _flash("warning", result.warning)
    else:
        lines = "\n".join(f"- `{e}`" for e in result.errors[:5])
        _flash("error", "Your text is saved, but LaTeX could not build the PDF, so the last good PDF is "
                        f"still shown. LaTeX said:\n{lines}")


def _save(ws: Workspace, tex, text: str, sha: str) -> None:
    try:
        changed = editor.save_tex(ws, tex, text, expected_sha=sha)
    except editor.EditorError as exc:
        _flash("error", str(exc))
        return
    if not changed:
        _flash("info", "Nothing changed, so there was nothing to save.")
        return
    with st.spinner("Saving and rebuilding the PDF…"):
        _report_compile(editor.compile_paper(ws, tex))


def _handle_save(ws: Workspace, tex, doc: editor.Document, sha: str, payload: dict) -> None:
    if not isinstance(payload, dict) or payload.get("sha") != sha:
        _flash("error", "The paper changed since this editor was opened. It has been reloaded; please redo "
                        "your last change.")
        return
    try:
        new_text = editor.apply_edit(doc, int(payload.get("section", -1)), dict(payload.get("paras") or {}))
    except (editor.EditorError, TypeError, ValueError) as exc:
        _flash("error", str(exc))
        return
    _save(ws, tex, new_text, sha)


def _plain_preview(text: str, index: int) -> str:
    view = editor.section_view(editor.parse(text), index)
    out = []
    for item in view["items"]:
        if item["kind"] == "block":
            if not item["hidden"]:
                out.append(f"[{item['label']}]")
            continue
        out.append("".join(s["text"] if s["t"] == "text" else f"[{s['label']}]" for s in item["segs"]))
    return "\n\n".join(out)


def _ask_elm_box(doc: editor.Document, index: int, sha: str, values: dict[str, str]) -> None:
    st.markdown("##### Ask ELM to help with this section")
    instruction = st.text_input("What should ELM do?", key=f"pfe-ask-{index}",
                                placeholder="e.g. make this shorter, more formal, fix the grammar")
    if st.button("Ask ELM", key=f"pfe-ask-go-{index}"):
        try:
            with st.spinner("ELM is rewriting this section…"):
                new_text = editor.ask_elm(doc, index, instruction, ElmClient(values))
            st.session_state["pfe-suggestion"] = {"sha": sha, "section": index, "text": new_text}
        except (editor.EditorError, LLMError) as exc:
            st.error(str(exc))
    sug = st.session_state.get("pfe-suggestion")
    if not sug or sug["section"] != index:
        return
    if sug["sha"] != sha:
        st.session_state.pop("pfe-suggestion", None)
        return
    st.markdown("**ELM's suggestion** (locked items are shown in [brackets] and stay unchanged):")
    st.text(_plain_preview(sug["text"], index))
    accept, reject = st.columns(2)
    if accept.button("✅ Use this version", key="pfe-accept"):
        st.session_state.pop("pfe-suggestion", None)
        return "accept", sug["text"]
    if reject.button("✖ Keep mine", key="pfe-reject"):
        st.session_state.pop("pfe-suggestion", None)
        st.rerun()
    return None


def _pdf_panel(ws: Workspace) -> None:
    st.markdown("#### Your PDF")
    pages = editor.preview_pages(ws)
    pdf = RunContext(ws=ws, values={}, writer_model="", reflection_model="").final_pdf
    if pdf.exists():
        st.download_button("⬇ Download PDF", pdf.read_bytes(), file_name="paper.pdf", mime="application/pdf",
                           key="pfe-download", width="stretch")
    if not pages:
        st.info("The page pictures appear here after the PDF is built.")
        return
    n = len(pages)
    current = min(st.session_state.get("pfe-page", 0), n - 1)
    prev, label, nxt = st.columns([1, 2, 1])
    if prev.button("◀", key="pfe-prev", disabled=current == 0, width="stretch"):
        current -= 1
    if nxt.button("▶", key="pfe-next", disabled=current >= n - 1, width="stretch"):
        current += 1
    st.session_state["pfe-page"] = current
    label.markdown(f"<div style='text-align:center'>Page {current + 1} of {n}</div>", unsafe_allow_html=True)
    st.image(str(pages[current]), width="stretch")


def render(ws: Workspace, values: dict[str, str]) -> None:
    """Draw the visual editor for the newest generated paper in ``ws``."""
    _show_flash()
    tex = editor.find_paper(ws)
    if tex is None:
        st.info("Your paper will appear here after **Generate** has finished.")
        return
    text = editor.read_tex(tex)
    try:
        doc = editor.parse(text)
    except editor.EditorError as exc:
        st.error(str(exc))
        return
    if not doc.sections:
        st.warning("No sections were found in the paper, so there is nothing to edit here.")
        return
    sha = editor.text_sha(text)
    titles = [s.title for s in doc.sections]
    st.caption("Click into the text and type, like in Word. Blue pills (citations, maths, figures…) are "
               "locked so they cannot break; hover over one to see what it is. Press **Save** to update the PDF.")
    left, right = st.columns([3, 2], gap="large")
    with left:
        index = st.selectbox("Section", list(range(len(titles))), format_func=lambda k: titles[k],
                             key="pfe-section")
        index = min(index or 0, len(titles) - 1)
        view = editor.section_view(doc, index)
        view["rev"] = f"{sha[:16]}-{index}"
        result = _EDITOR(data=view, key=f"pfe-editor-{sha[:12]}-{index}", on_save_change=lambda: None)
        payload = getattr(result, "save", None) if result is not None else None
        if payload:
            _handle_save(ws, tex, doc, sha, payload)
            st.rerun()
        with st.container(border=True):
            choice = _ask_elm_box(doc, index, sha, values)
        if choice:
            _save(ws, tex, choice[1], sha)
            st.rerun()
        if st.button("Rebuild PDF without changes", key="pfe-rebuild"):
            with st.spinner("Rebuilding the PDF…"):
                _report_compile(editor.compile_paper(ws, tex))
            st.rerun()
    with right:
        _pdf_panel(ws)
