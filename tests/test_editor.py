"""Visual paper editor (S8): parse, edit, save and compile the generated LaTeX paper."""
import json
import os
import time
from collections import Counter
from pathlib import Path

import pytest

from app import editor
from app.hooks import HookError
from app.ingest import Workspace, make_skeleton

FIXTURES = Path(__file__).parent / "fixtures" / "editor"
VENDOR_TEMPLATES = Path(__file__).resolve().parents[1] / "vendor" / "paper-orchestra" / "templates"
SPRINGER_KIT = "\\documentclass[pdflatex,sn-mathphys-num]{sn-jnl}\n\\usepackage{amsmath}\n\\begin{document}\nKit text.\n\\end{document}\n"


def _fixtures() -> dict[str, str]:
    synthetic = (FIXTURES / "synthetic_paper.tex").read_text()
    docs = {
        "synthetic": synthetic,
        "synthetic-crlf": synthetic.replace("\n", "\r\n"),
        "springer-skeleton": make_skeleton(SPRINGER_KIT, None),
    }
    for tpl in sorted(VENDOR_TEMPLATES.glob("*/template.tex")):
        original = tpl.read_text()
        docs[f"{tpl.parent.name}-template"] = original
        docs[f"{tpl.parent.name}-skeleton"] = make_skeleton(original, "plainnat")
    return docs


ALL = _fixtures()


def _payload(view: dict) -> dict:
    """What the browser sends back when the student changed nothing."""
    out = {}
    for item in view["items"]:
        if item["kind"] != "para":
            continue
        segs = []
        for s in item["segs"]:
            if s["t"] == "chip":
                segs.append({"t": "chip", "id": s["id"]})
            else:
                segs.append({"t": "text", "text": s["text"], "b": s["b"], "i": s["i"]})
        out[item["id"]] = segs
    return out


def _para(view: dict, contains: str) -> dict:
    for item in view["items"]:
        if item["kind"] == "para" and contains in "".join(s.get("text", "") for s in item["segs"]):
            return item
    raise AssertionError(f"no paragraph containing {contains!r}")


def _section(doc, title: str) -> int:
    return [s.title for s in doc.sections].index(title)


def _chips(text: str) -> Counter:
    return editor.chip_sources(editor.parse(text))


# ------------------------------------------------------------------ round trip


@pytest.mark.parametrize("name", sorted(ALL))
def test_parse_and_serialize_is_byte_identical(name):
    text = ALL[name]
    assert editor.parse(text).text == text


@pytest.mark.parametrize("name", sorted(ALL))
def test_saving_every_section_without_edits_is_byte_identical(name):
    text = ALL[name]
    doc = editor.parse(text)
    assert doc.sections, "every fixture has editable sections"
    for i in range(len(doc.sections)):
        assert editor.apply_edit(doc, i, _payload(editor.section_view(doc, i))) == text


def test_sections_are_found_with_friendly_titles():
    doc = editor.parse(ALL["synthetic"])
    assert [s.title for s in doc.sections] == [
        "Abstract", "Introduction", "Related Work", "Methodology", "Experiments", "Conclusion"]
    springer = editor.parse(ALL["springer-skeleton"])
    assert [s.title for s in springer.sections][0] == "Abstract"


def test_not_a_paper_is_a_clear_error():
    with pytest.raises(editor.EditorError, match="begin"):
        editor.parse("just some text")


# --------------------------------------------------------------------- the view


def test_view_shows_text_and_chips_and_hides_markers():
    doc = editor.parse(ALL["synthetic"])
    view = editor.section_view(doc, _section(doc, "Introduction"))
    para = _para(view, "Edge detection is a classic problem")
    chips = [s for s in para["segs"] if s["t"] == "chip"]
    assert chips[0]["label"] == "[Canny 1986]"
    assert chips[0]["src"] == "\\cite{canny1986}"
    texts = "".join(s["text"] for s in para["segs"] if s["t"] == "text")
    assert "R&D" in texts and "\\" not in texts
    bold = [s for s in para["segs"] if s["t"] == "text" and s["b"]]
    assert bold and bold[0]["text"] == "large"
    blocks = [it for it in view["items"] if it["kind"] == "block"]
    visible = [b["label"] for b in blocks if not b["hidden"]]
    assert "Figure: fig:overview" in visible
    assert any(lbl.startswith("List") for lbl in visible)
    hidden = [b["src"] for b in blocks if b["hidden"]]
    assert "\\label{sec:intro}" in hidden
    assert any(h.startswith("%%%%%%%%% INTRODUCTION") for h in hidden)


def test_cite_label_lists_every_key():
    doc = editor.parse(ALL["synthetic"])
    view = editor.section_view(doc, _section(doc, "Abstract"))
    para = _para(view, "We study")
    labels = [s["label"] for s in para["segs"] if s["t"] == "chip"]
    assert "[Smith 2020; Lee 2019]" in labels
    assert view["sha"] == editor.text_sha(ALL["synthetic"])


# ------------------------------------------------------------------- editing


def _edit(text: str, title: str, contains: str, change) -> str:
    doc = editor.parse(text)
    i = _section(doc, title)
    view = editor.section_view(doc, i)
    payload = _payload(view)
    para = _para(view, contains)
    payload[para["id"]] = change(payload[para["id"]])
    return editor.apply_edit(doc, i, payload)


def test_typed_text_is_escaped_for_latex():
    def change(segs):
        chips = [s for s in segs if s["t"] == "chip"]
        return [{"t": "text", "text": "50% & a_b #1 $5 {x} ~ ^ \\ end", "b": False, "i": False}] + chips

    out = _edit(ALL["synthetic"], "Conclusion", "Tiny networks", change)
    assert ("50\\% \\& a\\_b \\#1 \\$5 \\{x\\} \\textasciitilde{} \\textasciicircum{} "
            "\\textbackslash{} end") in out
    # Nothing was commented out: the closing marker and the rest survive.
    assert out.count("%%%%%%%%% CONCLUSION %%%%%%%%%") == 2
    assert out.endswith("\\end{document}\n")
    # The student sees exactly what they typed after reloading.
    doc = editor.parse(out)
    view = editor.section_view(doc, _section(doc, "Conclusion"))
    para = _para(view, "50%")
    assert "".join(s["text"] for s in para["segs"] if s["t"] == "text") == "50% & a_b #1 $5 {x} ~ ^ \\ end"


def test_editing_one_sentence_keeps_chips_and_everything_else_verbatim():
    original = ALL["synthetic"]

    def change(segs):
        first = segs[0]
        assert first["t"] == "text" and first["text"].startswith("Edge detection")
        new = first["text"].replace("Edge detection is a classic problem", "Edges matter a lot")
        return [{**first, "text": new}] + segs[1:]

    out = _edit(original, "Introduction", "Edge detection is a classic problem", change)
    assert out == original.replace("Edge detection is a classic problem in computer vision",
                                   "Edges matter a lot in computer vision")
    assert _chips(out) == _chips(original)


def test_bold_and_italic_runs_become_latex_commands():
    def change(segs):
        return [{"t": "text", "text": "Plain ", "b": False, "i": False},
                {"t": "text", "text": "strong", "b": True, "i": False},
                {"t": "text", "text": " and ", "b": False, "i": False},
                {"t": "text", "text": "slanted", "b": False, "i": True},
                {"t": "text", "text": " both", "b": True, "i": True},
                {"t": "text", "text": ".\nNew paragraph.", "b": False, "i": False}] + [
                    s for s in segs if s["t"] == "chip"]

    out = _edit(ALL["synthetic"], "Conclusion", "Tiny networks", change)
    assert "Plain \\textbf{strong} and \\emph{slanted}\\textbf{\\emph{ both}}.\n\nNew paragraph." in out


def test_unchanged_markup_keeps_its_original_spelling():
    # \textit stays \textit and line breaks inside the paragraph stay where they were.
    def change(segs):
        return [dict(s, text=s["text"].replace("short", "brief")) if s["t"] == "text" else s for s in segs]

    original = ALL["synthetic"]
    out = _edit(original, "Methodology", "source is", change)
    assert out == original.replace("\\emph{short}", "\\emph{brief}")


def test_text_after_a_command_cannot_merge_into_it():
    def change(segs):
        assert segs[0] == {"t": "chip", "id": segs[0]["id"]}
        return [segs[0], {"t": "text", "text": "Text", "b": False, "i": False}] + segs[2:]

    out = _edit(ALL["synthetic"], "Methodology", "source is", change)
    assert "\\noindent{}Text\\LaTeX{} source" in out


@pytest.mark.parametrize("mutation, message", [
    (lambda segs: [s for s in segs if s["t"] != "chip"], "delete"),
    (lambda segs: segs + [next(s for s in segs if s["t"] == "chip")], "copied"),
    (lambda segs: list(reversed(segs)), "moved"),
])
def test_edits_that_lose_or_move_a_chip_are_rejected(mutation, message):
    doc = editor.parse(ALL["synthetic"])
    i = _section(doc, "Introduction")
    view = editor.section_view(doc, i)
    payload = _payload(view)
    pid = _para(view, "Edge detection")["id"]
    payload[pid] = mutation(payload[pid])
    with pytest.raises(editor.EditorError, match=message):
        editor.apply_edit(doc, i, payload)


def test_unknown_paragraph_or_chip_is_rejected():
    doc = editor.parse(ALL["synthetic"])
    i = _section(doc, "Conclusion")
    with pytest.raises(editor.EditorError):
        editor.apply_edit(doc, i, {"p999": []})
    payload = _payload(editor.section_view(doc, i))
    pid = next(iter(payload))
    payload[pid] = payload[pid] + [{"t": "chip", "id": "c9999"}]
    with pytest.raises(editor.EditorError):
        editor.apply_edit(doc, i, payload)


# --------------------------------------------------------------- finding/saving


def _paper_ws(tmp_path) -> tuple[Workspace, Path]:
    ws = Workspace(tmp_path / "ws").ensure()
    final = ws.output / "content_refinement_workdir"
    final.mkdir(parents=True)
    (final / "preamble.tex").write_text("\\usepackage{x}\n")
    old = final / "template.tex"
    old.write_text(ALL["cvpr2025-skeleton"])
    os.utime(old, (time.time() - 100, time.time() - 100))
    tex = final / "final_refined_paper.tex"
    tex.write_text(ALL["synthetic"])
    return ws, tex


def test_find_paper_picks_the_newest_full_tex(tmp_path):
    ws, tex = _paper_ws(tmp_path)
    assert editor.find_paper(ws) == tex
    assert editor.find_paper(Workspace(tmp_path / "empty")) is None


def test_save_backs_up_writes_atomically_and_marks_edited(tmp_path):
    ws, tex = _paper_ws(tmp_path)
    sha = editor.file_sha(tex)
    new = ALL["synthetic"].replace("Future work: video.", "Future work: audio.")
    assert editor.save_tex(ws, tex, new, expected_sha=sha) is True
    assert tex.read_text() == new
    backups = list((ws.state_dir / "editor-backups").glob("*.tex"))
    assert len(backups) == 1 and backups[0].read_text() == ALL["synthetic"]
    marker = json.loads((ws.state_dir / "edited.json").read_text())
    assert set(marker) == {"tex", "saved_at"} and marker["tex"] == str(tex)
    assert not list(tex.parent.glob("*.tmp"))


def test_save_without_changes_writes_nothing(tmp_path):
    ws, tex = _paper_ws(tmp_path)
    before = tex.stat().st_mtime_ns
    assert editor.save_tex(ws, tex, ALL["synthetic"], expected_sha=editor.file_sha(tex)) is False
    assert tex.stat().st_mtime_ns == before
    assert not (ws.state_dir / "edited.json").exists()
    assert not (ws.state_dir / "editor-backups").exists()


def test_save_refuses_when_the_file_changed_meanwhile(tmp_path):
    ws, tex = _paper_ws(tmp_path)
    stale = editor.file_sha(tex)
    tex.write_text(ALL["synthetic"] + "% new run\n")
    with pytest.raises(editor.EditorError, match="changed"):
        editor.save_tex(ws, tex, "x", expected_sha=stale)
    assert tex.read_text().endswith("% new run\n")


# ------------------------------------------------------------------- compiling


def _fake_previewer(pdf: Path, preview_dir: Path) -> list[Path]:
    import shutil
    if preview_dir.exists():
        shutil.rmtree(preview_dir)
    preview_dir.mkdir(parents=True)
    page = preview_dir / "page-1.png"
    page.write_bytes(pdf.read_bytes())
    return [page]


def test_successful_compile_updates_pdf_and_preview(tmp_path):
    ws, tex = _paper_ws(tmp_path)

    def compiler(t: Path) -> Path:
        assert t.parent != tex.parent, "compile happens in a separate build folder"
        pdf = t.with_suffix(".pdf")
        pdf.write_bytes(b"NEW-PDF")
        return pdf

    result = editor.compile_paper(ws, tex, compiler=compiler, previewer=_fake_previewer)
    assert result.ok and result.errors == []
    assert (ws.output / "final_paper.pdf").read_bytes() == b"NEW-PDF"
    assert tex.with_suffix(".pdf").read_bytes() == b"NEW-PDF"
    assert [p.read_bytes() for p in result.pages] == [b"NEW-PDF"]
    assert result.pages[0].parent == ws.output / "preview"


def test_failed_compile_keeps_the_last_good_pdf_and_preview(tmp_path):
    ws, tex = _paper_ws(tmp_path)
    (ws.output / "final_paper.pdf").write_bytes(b"GOOD")
    preview = ws.output / "preview"
    preview.mkdir()
    (preview / "page-1.png").write_bytes(b"GOOD-PNG")

    def compiler(t: Path) -> Path:
        t.with_suffix(".log").write_text("This is pdfTeX\n! Undefined control sequence.\nl.42 \\foo\n")
        raise HookError("LaTeX compilation failed: ! Undefined control sequence.")

    result = editor.compile_paper(ws, tex, compiler=compiler, previewer=_fake_previewer)
    assert not result.ok
    assert result.errors == ["! Undefined control sequence."]
    assert (ws.output / "final_paper.pdf").read_bytes() == b"GOOD"
    assert (preview / "page-1.png").read_bytes() == b"GOOD-PNG"


# --------------------------------------------------------------------- Ask ELM


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def complete(self, prompt, system=None):
        self.calls.append((prompt, system))
        return self.reply(prompt) if callable(self.reply) else self.reply


def test_ask_elm_returns_a_validated_suggestion():
    doc = editor.parse(ALL["synthetic"])
    i = _section(doc, "Related Work")

    def reply(prompt):
        assert "make this shorter" in prompt
        assert "%%%%%%%%%" not in prompt and "\\label" not in prompt
        return ("```latex\nDetectors use gradients~\\cite{canny1986} or deep supervision~\\cite{xie2015hed}; "
                "see Section~\\ref{sec:method}.\n```")

    llm = FakeLLM(reply)
    new = editor.ask_elm(doc, i, "make this shorter", llm)
    assert llm.calls and llm.calls[0][1]
    assert "Detectors use gradients~\\cite{canny1986}" in new
    assert new.count("%%%%%%%%% RELATED WORK %%%%%%%%%") == 2
    assert "\\label{sec:related_work}" in new
    assert _chips(new) == _chips(ALL["synthetic"])
    other = [s.title for s in editor.parse(new).sections]
    assert other == [s.title for s in doc.sections]


@pytest.mark.parametrize("reply", [
    "Detectors use gradients or deep supervision.",                       # dropped citations
    "Detectors~\\cite{canny1986} \\cite{xie2015hed} \\cite{extra} Section~\\ref{sec:method}.",  # added one
    "Detectors~\\cite{canny1986}, \\cite{xie2015hed} Section~\\ref{sec:method}. \\input{/etc/passwd}",
])
def test_ask_elm_rejects_suggestions_that_change_chips(reply):
    doc = editor.parse(ALL["synthetic"])
    with pytest.raises(editor.EditorError, match="citation|kept"):
        editor.ask_elm(doc, _section(doc, "Related Work"), "rewrite", FakeLLM(reply))


def test_ask_elm_keeps_equations_between_paragraphs():
    doc = editor.parse(ALL["synthetic"])
    i = _section(doc, "Methodology")
    seen = {}

    def reply(prompt):
        import re
        seen["keeps"] = re.findall(r"\[\[KEEP-\d+\]\]", prompt)
        assert "\\begin{equation}" not in prompt and "\\subsection" not in prompt
        body = prompt.split("<<<SECTION", 1)[1].split("SECTION>>>", 1)[0]
        return body.replace("We minimise", "We minimize")

    new = editor.ask_elm(doc, i, "more formal", FakeLLM(reply))
    assert len(seen["keeps"]) == 3
    assert new == ALL["synthetic"].replace("We minimise", "We minimize")


def test_ask_elm_needs_an_instruction():
    doc = editor.parse(ALL["synthetic"])
    with pytest.raises(editor.EditorError):
        editor.ask_elm(doc, 0, "   ", FakeLLM("x"))
