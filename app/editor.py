"""Visual paper editor (S8): turn the generated LaTeX paper into editable sections and back.

The student edits plain text (with bold and italic). Everything else in the LaTeX source
(citations, references, maths, figures, tables, comments, unknown commands) becomes a locked
"chip" that always keeps its exact original source. Rules:

* Parsing then serialising without edits gives back the very same bytes.
* Text the student types is escaped for LaTeX, so "50%" never comments out a line.
* A chip can never be lost, copied or moved by an edit: such an edit is rejected.

No Streamlit here; ``app/editor_page.py`` draws the page.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app import hooks
from app.ingest import Workspace
from app.orchestrator import RunContext


class EditorError(RuntimeError):
    """A user-facing problem with an edit, a save or a suggestion."""


# ---------------------------------------------------------------------- tokens

# Escapes shown to the student as the plain character.
TEXT_ESCAPES = {"\\%": "%", "\\&": "&", "\\_": "_", "\\#": "#", "\\$": "$", "\\{": "{", "\\}": "}",
                "\\textbackslash{}": "\\", "\\textasciitilde{}": "~", "\\textasciicircum{}": "^"}
STYLE_COMMANDS = {"textbf": (True, False), "emph": (False, True), "textit": (False, True)}
NBSP = "\u00a0"
SECTIONING = {"part", "chapter", "subsection", "subsubsection", "paragraph", "subparagraph"}
# Commands that read as part of a sentence: never pulled out of a paragraph.
INLINE_COMMANDS = re.compile(
    r"^(?:[a-z]*cite[a-z]*|[a-z]*ref|footnote|url|href|text[a-z]*|emph|mbox|LaTeX|TeX|ldots|dots|"
    r"xspace|ie|eg|etal|\W)$", re.I)


@dataclass
class Text:
    src: str
    display: str
    bold: bool = False
    italic: bool = False


@dataclass
class Chip:
    src: str
    name: str = ""          # command or environment name, or "comment", "math", "group", "char"
    kind: str = "command"   # command | env | math | displaymath | comment | group | char
    id: str = ""
    block: bool = False


@dataclass
class Sep:
    src: str


@dataclass
class Para:
    tokens: list
    id: str = ""

    @property
    def src(self) -> str:
        return "".join(t.src for t in self.tokens)


@dataclass
class Block:
    chip: Chip

    @property
    def src(self) -> str:
        return self.chip.src


@dataclass
class Section:
    title: str
    items: list = field(default_factory=list)

    @property
    def src(self) -> str:
        return "".join(i.src for i in self.items)


@dataclass
class Document:
    parts: list  # str (locked) or Section, in file order

    @property
    def text(self) -> str:
        return "".join(p if isinstance(p, str) else p.src for p in self.parts)

    @property
    def sections(self) -> list[Section]:
        return [p for p in self.parts if isinstance(p, Section)]


def _skip_comment(s: str, i: int) -> int:
    j = s.find("\n", i)
    return len(s) if j < 0 else j + 1


def _match_group(s: str, i: int, open_: str = "{", close: str = "}") -> int | None:
    """Index just after the group opening at ``s[i]``; None when it never closes."""
    depth, j, n = 0, i, len(s)
    brace = 0
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "%":
            j = _skip_comment(s, j)
            continue
        if open_ == "[":
            if c == "{":
                brace += 1
            elif c == "}":
                brace -= 1
                if brace < 0:
                    return None
            elif brace == 0 and c == "[":
                depth += 1
            elif brace == 0 and c == "]":
                depth -= 1
                if depth == 0:
                    return j + 1
        elif c == open_:
            depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _find_unescaped(s: str, needle: str, start: int) -> int:
    j = start
    while True:
        j = s.find(needle, j)
        if j < 0:
            return -1
        k, slashes = j - 1, 0
        while k >= 0 and s[k] == "\\":
            slashes += 1
            k -= 1
        if slashes % 2 == 0:
            return j
        j += 1


def _find_env_end(s: str, name: str, start: int) -> int | None:
    begin, end = f"\\begin{{{name}}}", f"\\end{{{name}}}"
    depth, j = 1, start
    while j < len(s):
        if s[j] == "%":
            j = _skip_comment(s, j)
            continue
        if s.startswith(begin, j):
            depth += 1
            j += len(begin)
            continue
        if s.startswith(end, j):
            depth -= 1
            j += len(end)
            if depth == 0:
                return j
            continue
        j += 2 if s[j] == "\\" else 1
    return None


_PLAIN_STOP = set("\\%${}~&#^_")


def _plain_display(src: str) -> str | None:
    """Display text of plain LaTeX text, or None when it holds anything else."""
    out, i = [], 0
    while i < len(src):
        c = src[i]
        if src.startswith("{}", i):  # an empty group only ends a command name
            i += 2
            continue
        if c == "\\":
            for esc, ch in TEXT_ESCAPES.items():
                if src.startswith(esc, i):
                    out.append(ch)
                    i += len(esc)
                    break
            else:
                return None
            continue
        if c == "~":
            out.append(NBSP)
        elif c in _PLAIN_STOP:
            return None
        else:
            out.append(c)
        i += 1
    return _collapse("".join(out))


def _collapse(text: str) -> str:
    return re.sub(r"[ \t\r\n]+", " ", text)


_STYLE_RE = re.compile(r"\\(textbf|emph|textit)\{")


def _styled(s: str, i: int) -> tuple[int, str, bool, bool] | None:
    """``\\textbf{plain}``, ``\\emph{plain}`` (or one nested in the other) as styled text."""
    m = _STYLE_RE.match(s, i)
    if not m:
        return None
    end = _match_group(s, m.end() - 1)
    if not end:
        return None
    bold, italic = STYLE_COMMANDS[m.group(1)]
    inner = s[m.end():end - 1]
    display = _plain_display(inner)
    if display is None:
        nested = _styled(inner, 0)
        if not nested or nested[0] != len(inner):
            return None
        _, display, b2, i2 = nested
        bold, italic = bold or b2, italic or i2
    return end, display, bold, italic


def tokenize(s: str) -> list:
    """Split LaTeX into Text tokens and Chip tokens. Never raises; the sources join back to ``s``."""
    tokens: list = []
    i, n = 0, len(s)
    buf_start = None

    def flush(upto: int) -> None:
        nonlocal buf_start
        if buf_start is not None and upto > buf_start:
            src = s[buf_start:upto]
            # Whitespace runs are their own tokens so paragraphs can be split at blank lines.
            for piece in re.split(r"([ \t\r\n]+)", src):
                if piece:
                    tokens.append(Text(piece, _plain_display(piece) or ""))
        buf_start = None

    def chip(end: int, **kw) -> None:
        nonlocal i
        flush(i)
        tokens.append(Chip(s[i:end], **kw))
        i = end

    while i < n:
        c = s[i]
        if c == "%":
            chip(_skip_comment(s, i), name="comment", kind="comment")
        elif c == "\\":
            esc = next((e for e in TEXT_ESCAPES if s.startswith(e, i)), None)
            if esc:
                if buf_start is None:
                    buf_start = i
                i += len(esc)
                continue
            if s.startswith("\\(", i) or s.startswith("\\[", i):
                close = "\\)" if s[i + 1] == "(" else "\\]"
                j = s.find(close, i + 2)
                end = n if j < 0 else j + 2
                chip(end, name="math", kind="math" if close == "\\)" else "displaymath")
                continue
            m = re.compile(r"\\begin\{([^{}]+)\}").match(s, i)
            if m:
                end = _find_env_end(s, m.group(1), m.end())
                chip(end if end else m.end(), name=m.group(1), kind="env")
                continue
            m = re.compile(r"\\([A-Za-z]+|.)").match(s, i)
            if not m:  # a lone backslash at the very end
                chip(n, name="char", kind="char")
                continue
            name, j = m.group(1), m.end()
            styled = _styled(s, i)
            if styled:
                end, display, bold, italic = styled
                flush(i)
                tokens.append(Text(s[i:end], display, bold, italic))
                i = end
                continue
            if j < n and s[j] == "*":
                j += 1
            while j < n and s[j] in "[{":
                if s.startswith("{}", j):  # an empty group ends a control word; keep it as text
                    break
                end = _match_group(s, j, s[j], "]" if s[j] == "[" else "}")
                if end is None:
                    break
                j = end
            chip(j, name=name, kind="command")
        elif c == "$":
            if s.startswith("$$", i):
                j = s.find("$$", i + 2)
                chip(n if j < 0 else j + 2, name="math", kind="displaymath")
            else:
                j = _find_unescaped(s, "$", i + 1)
                chip(i + 1 if j < 0 else j + 1, name="math", kind="math")
        elif c == "{":
            if s.startswith("{}", i):
                if buf_start is None:
                    buf_start = i
                i += 2
                continue
            end = _match_group(s, i)
            chip(end if end else i + 1, name="group", kind="group" if end else "char")
        elif c in "}&#^_":
            chip(i + 1, name="char", kind="char")
        else:
            if buf_start is None:
                buf_start = i
            i += 1
    flush(n)
    return tokens


# -------------------------------------------------------------------- structure


def _is_ws(tok) -> bool:
    return isinstance(tok, Text) and not tok.src.strip(" \t\r\n") and not tok.bold and not tok.italic


def _at_line_start(tokens: list, k: int) -> bool:
    if k == 0:
        return True
    prev = tokens[k - 1]
    if isinstance(prev, Chip):
        return prev.src.endswith("\n") or prev.block
    if _is_ws(prev):
        return "\n" in prev.src or _at_line_start(tokens, k - 1)
    return False


def _at_line_end(tokens: list, k: int) -> bool:
    if tokens[k].src.endswith("\n"):
        return True
    if k + 1 >= len(tokens):
        return True
    nxt = tokens[k + 1]
    return (_is_ws(nxt) and "\n" in nxt.src) or (isinstance(nxt, Chip) and nxt.kind in ("env", "displaymath"))


def _is_block(tokens: list, k: int) -> bool:
    t = tokens[k]
    if t.kind in ("env", "displaymath"):
        return True
    if t.kind == "command" and t.name in SECTIONING:
        return True
    if t.kind == "comment" or (t.kind == "command" and not INLINE_COMMANDS.match(t.name)) or t.name == "label":
        return _at_line_start(tokens, k) and _at_line_end(tokens, k)
    return False


def _structure(src: str, counter: dict) -> list:
    tokens = tokenize(src)
    for k, t in enumerate(tokens):
        if isinstance(t, Chip):
            t.block = _is_block(tokens, k)
    items: list = []
    para: list = []

    def end_para() -> None:
        lead = []
        while para and _is_ws(para[0]):
            lead.append(para.pop(0).src)
        trail = []
        while para and _is_ws(para[-1]):
            trail.insert(0, para.pop().src)
        if lead:
            items.append(Sep("".join(lead)))
        if para:
            items.append(Para(list(para)))
        if trail:
            items.append(Sep("".join(trail)))
        para.clear()

    for t in tokens:
        if isinstance(t, Chip) and t.block:
            end_para()
            items.append(Block(t))
        elif _is_ws(t) and t.src.count("\n") >= 2:
            end_para()
            items.append(Sep(t.src))
        else:
            para.append(t)
    end_para()
    for it in items:
        if isinstance(it, Para):
            it.id = f"p{counter['p']}"
            counter["p"] += 1
        chips = [it.chip] if isinstance(it, Block) else [t for t in getattr(it, "tokens", []) if isinstance(t, Chip)]
        for c in chips:
            c.id = f"c{counter['c']}"
            counter["c"] += 1
    return items


_BEGIN_DOC = re.compile(r"^(?:\\.|[^%\\\n])*?\\begin\{document\}", re.M)
_TAIL = re.compile(r"^(?:%%%%%%%%% REFERENCES|[ \t]*\\(?:bibliographystyle\b|bibliography\b|printbibliography\b|"
                   r"begin\{thebibliography\}|end\{document\}))", re.M)
_SECTION = re.compile(r"^[ \t]*\\section\*?(?=[\[{])", re.M)


def _plain_title(src: str) -> str:
    title = re.sub(r"\\[A-Za-z]+\*?", "", src)
    title = re.sub(r"[{}~]", " ", title).replace("\\", "")
    return re.sub(r"\s+", " ", title).strip() or "Untitled section"


def parse(text: str) -> Document:
    """Split a paper into locked parts and editable sections (Abstract first when present)."""
    m = _BEGIN_DOC.search(text)
    if not m:
        raise EditorError("This file is not a complete LaTeX paper (no \\begin{document} found).")
    body_start = m.end()
    tail = _TAIL.search(text, body_start)
    body_end = tail.start() if tail else len(text)
    counter = {"p": 0, "c": 0}
    parts: list = []
    heads = list(_SECTION.finditer(text, body_start, body_end))
    front_end = heads[0].start() if heads else body_end
    pos = 0
    # Abstract (environment or Springer's \abstract{...}).
    ab = re.compile(r"^[ \t]*\\begin\{abstract\}", re.M).search(text, body_start, front_end)
    region = None
    if ab:
        end = text.find("\\end{abstract}", ab.end(), front_end)
        if end >= 0:
            region = (ab.end(), end)
    else:
        ab = re.compile(r"^[ \t]*\\abstract\{", re.M).search(text, body_start, front_end)
        if ab:
            end = _match_group(text, ab.end() - 1)
            if end and end <= front_end:
                region = (ab.end(), end - 1)
    if region:
        parts.append(text[pos:region[0]])
        parts.append(Section("Abstract", _structure(text[region[0]:region[1]], counter)))
        pos = region[1]
    for k, h in enumerate(heads):
        j, title_src = h.end(), ""
        while j < body_end and text[j] in "[{":
            end = _match_group(text, j, text[j], "]" if text[j] == "[" else "}")
            if end is None or end > body_end:
                break
            if text[j] == "{":
                title_src = text[j + 1:end - 1]
            j = end
        parts.append(text[pos:j])
        stop = heads[k + 1].start() if k + 1 < len(heads) else body_end
        parts.append(Section(_plain_title(title_src), _structure(text[j:stop], counter)))
        pos = stop
    parts.append(text[pos:])
    parts = [p for p in parts if not (isinstance(p, str) and p == "")]
    doc = Document(parts)
    if doc.text != text:  # pragma: no cover - a parser bug must never reach the student's file
        raise EditorError("The editor could not read this paper safely; please report it.")
    return doc


# ------------------------------------------------------------------------ view


def _cite_label(src: str) -> str:
    m = re.search(r"\{([^{}]*)\}\s*$", src)
    keys = [k.strip() for k in (m.group(1) if m else "").split(",") if k.strip()]
    names = []
    for key in keys:
        km = re.match(r"([A-Za-z]+?)[_:-]?((?:19|20)\d\d)", key)
        names.append(f"{km.group(1).capitalize()} {km.group(2)}" if km else key)
    return "[" + "; ".join(names) + "]" if names else "[citation]"


def _arg(src: str) -> str:
    m = re.search(r"\{([^{}]*)\}", src)
    return m.group(1).strip() if m else ""


def _short(text: str, n: int = 40) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def chip_label(chip: Chip) -> str:
    """A friendly name for a locked piece, shown on its pill."""
    src, name = chip.src, chip.name
    if chip.kind == "comment":
        return "Note"
    if chip.kind in ("math", "displaymath"):
        return "Equation" if chip.kind == "displaymath" else "Math: " + _short(src.strip("$\\()[] "), 24)
    if chip.kind == "env":
        label = re.search(r"\\label\{([^{}]*)\}", src)
        tag = f": {label.group(1)}" if label else ""
        if name.startswith("figure"):
            return "Figure" + tag
        if name.startswith("table"):
            return "Table" + tag
        if name.rstrip("*") in ("equation", "align", "gather", "multline", "eqnarray", "displaymath"):
            return "Equation" + (f" ({label.group(1)})" if label else "")
        if name in ("itemize", "enumerate", "description"):
            return f"List ({src.count(chr(92) + 'item')} items)"
        if name.startswith("algorithm"):
            return "Algorithm" + tag
        return f"Block: {name}"
    if chip.kind == "command":
        if "cite" in name.lower():
            return _cite_label(src)
        if name.lower().endswith("ref"):
            return "Link to " + (_arg(src) or "reference")
        if name == "label":
            return "Label: " + _arg(src)
        if name == "footnote":
            return "Footnote: " + _short(re.sub(r"\\[A-Za-z]+|[{}]", " ", src[len("\\footnote"):]), 30)
        if name in ("url", "href"):
            return "Link: " + _short(_arg(src), 30)
        if name in SECTIONING:
            return f"{name.capitalize()}: {_plain_title(_arg(src))}"
        if name == "\\":
            return "Line break"
        if name in ("LaTeX", "TeX"):
            return name
        return f"LaTeX: {name}"
    return "LaTeX: " + _short(src, 16)


def _runs(tokens: list) -> list[Text]:
    """Adjacent text tokens with the same style merged into one run."""
    runs: list[Text] = []
    for t in tokens:
        if runs and runs[-1].bold == t.bold and runs[-1].italic == t.italic:
            runs[-1] = Text(runs[-1].src + t.src, runs[-1].display + t.display, t.bold, t.italic)
        else:
            runs.append(Text(t.src, t.display, t.bold, t.italic))
    return runs


def _gaps(para: Para) -> tuple[list[list[Text]], list[Chip]]:
    gaps: list[list] = [[]]
    chips: list[Chip] = []
    for t in para.tokens:
        if isinstance(t, Chip):
            chips.append(t)
            gaps.append([])
        else:
            gaps[-1].append(t)
    return [_runs(g) for g in gaps], chips


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def section_view(doc: Document, index: int) -> dict:
    """JSON-ready data for the editor component (paper text is data, never HTML)."""
    sec = _get_section(doc, index)
    items = []
    for it in sec.items:
        if isinstance(it, Block):
            c = it.chip
            hidden = c.kind == "comment" or c.name == "label"
            items.append({"kind": "block", "id": c.id, "label": chip_label(c), "src": c.src.strip(),
                          "hidden": hidden})
        elif isinstance(it, Para):
            gaps, chips = _gaps(it)
            segs = []
            for k, gap in enumerate(gaps):
                for run in gap:
                    if run.display:
                        segs.append({"t": "text", "text": run.display, "b": run.bold, "i": run.italic})
                if k < len(chips):
                    c = chips[k]
                    segs.append({"t": "chip", "id": c.id, "label": chip_label(c), "src": c.src.strip(),
                                 "kind": c.kind})
            items.append({"kind": "para", "id": it.id, "segs": segs})
    return {"sha": text_sha(doc.text), "section": index, "title": sec.title, "items": items}


def _get_section(doc: Document, index: int) -> Section:
    sections = doc.sections
    if not 0 <= index < len(sections):
        raise EditorError("That section no longer exists; reload the paper.")
    return sections[index]


# ---------------------------------------------------------------------- editing

_ESCAPE_MAP = {"\\": "\\textbackslash{}", "%": "\\%", "&": "\\&", "_": "\\_", "#": "\\#", "$": "\\$",
               "{": "\\{", "}": "\\}", "~": "\\textasciitilde{}", "^": "\\textasciicircum{}", NBSP: "~"}
_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _ESCAPE_MAP))


def escape_latex(text: str) -> str:
    """Escape typed text in one pass; a line break the student typed becomes a new paragraph."""
    text = text.replace("\r", "")
    text = _ESCAPE_RE.sub(lambda m: _ESCAPE_MAP[m.group(0)], text)
    return re.sub(r"[ \t]*\n[ \t\n]*", "\n\n", text)


def _canon(runs: list[tuple[str, bool, bool]]) -> list[tuple[str, bool, bool]]:
    merged: list[list] = []
    for text, b, i in runs:
        if not text:
            continue
        if merged and merged[-1][1] == b and merged[-1][2] == i:
            merged[-1][0] += text
        else:
            merged.append([text, b, i])
    return [(re.sub(r"[ \t]+", " ", t.replace(NBSP, " ").replace("\r", "")), b, i) for t, b, i in merged]


def _render_run(text: str, bold: bool, italic: bool) -> str:
    if not (bold or italic):
        return escape_latex(text)
    out = []
    for piece in re.split(r"([ \t]*\n[ \t\n]*)", text):
        if not piece:
            continue
        if not piece.strip():
            out.append(escape_latex(piece))
            continue
        body = escape_latex(piece)
        if italic:
            body = "\\emph{" + body + "}"
        if bold:
            body = "\\textbf{" + body + "}"
        out.append(body)
    return "".join(out)


_CONTROL_WORD_END = re.compile(r"\\[A-Za-z]+\*?$")


def _rebuild_para(para: Para, segs: list) -> str:
    gaps, chips = _gaps(para)
    ids = [c.id for c in chips]
    got_ids = [s.get("id") for s in segs if s.get("t") == "chip"]
    if got_ids != ids:
        missing = set(ids) - set(got_ids)
        if missing:
            what = chip_label(next(c for c in chips if c.id in missing))
            raise EditorError(f"This change would delete a locked item ({what}). Citations, equations and "
                              "figures cannot be removed here; undo the change and try again.")
        if len(got_ids) != len(set(got_ids)) or len(got_ids) > len(ids):
            raise EditorError("A locked item (citation, equation, figure…) was copied or does not belong to "
                              "this paragraph. Undo the change and try again.")
        raise EditorError("A locked item (citation, equation, figure…) was moved. Moving them is not "
                          "supported yet; undo the change and try again.")
    new_gaps: list[list[tuple[str, bool, bool]]] = [[]]
    for s in segs:
        if s.get("t") == "chip":
            new_gaps.append([])
        elif s.get("t") == "text":
            new_gaps[-1].append((str(s.get("text", "")), bool(s.get("b")), bool(s.get("i"))))
        else:
            raise EditorError("The editor sent something it does not understand; reload the page.")
    out = []
    for k, (old_runs, new_runs) in enumerate(zip(gaps, new_gaps)):
        old_shape = [(r.display, r.bold, r.italic) for r in old_runs]
        if _canon(old_shape) == _canon(new_runs):
            out.append("".join(r.src for r in old_runs))
        else:
            visible_old = [r for r in old_runs if r.display]
            same_shape = (len(visible_old) == len(new_runs)
                          and all((r.bold, r.italic) == (b, i) for r, (_, b, i) in zip(visible_old, new_runs)))
            if same_shape and len(visible_old) == len(old_runs):
                pieces = [r.src if _canon([(r.display, r.bold, r.italic)]) == _canon([n]) else _render_run(*n)
                          for r, n in zip(old_runs, new_runs)]
            else:
                pieces = [_render_run(*n) for n in new_runs]
            text = "".join(pieces)
            if k > 0 and text and not text.startswith("{}"):
                prev = chips[k - 1]
                # Typed text must not become part of the command before it ("\LaTeX" + "is").
                if _CONTROL_WORD_END.search(prev.src) or (prev.kind == "command" and text[0] in "[*"):
                    text = "{}" + text
            out.append(text)
        if k < len(chips):
            out.append(chips[k].src)
    return "".join(out)


def apply_edit(doc: Document, index: int, paras: dict) -> str:
    """New full paper text after the student's edits of one section (as sent by the editor)."""
    sec = _get_section(doc, index)
    own = {it.id: it for it in sec.items if isinstance(it, Para)}
    unknown = set(paras) - set(own)
    if unknown:
        raise EditorError("The editor sent a paragraph that is not in this section; reload the page.")
    new_items = []
    for it in sec.items:
        if isinstance(it, Para) and it.id in paras:
            new_items.append(Sep(_rebuild_para(it, list(paras[it.id]))))
        else:
            new_items.append(it)
    new_text = _replace_section(doc, sec, "".join(i.src for i in new_items))
    _check_chips(doc, new_text)
    return new_text


def _replace_section(doc: Document, sec: Section, new_src: str) -> str:
    return "".join(p if isinstance(p, str) else (new_src if p is sec else p.src) for p in doc.parts)


def chip_sources(doc: Document) -> Counter:
    """Every locked item in the editable sections, by its source."""
    found: Counter = Counter()
    for sec in doc.sections:
        for it in sec.items:
            if isinstance(it, Block):
                found[it.chip.src.strip()] += 1
            elif isinstance(it, Para):
                for t in it.tokens:
                    if isinstance(t, Chip):
                        found[t.src.strip()] += 1
    return found


def _check_chips(doc: Document, new_text: str, message: str | None = None) -> Document:
    try:
        new_doc = parse(new_text)
    except EditorError as exc:
        raise EditorError(message or str(exc)) from exc
    if chip_sources(new_doc) != chip_sources(doc) or len(new_doc.sections) != len(doc.sections):
        raise EditorError(message or "This change would alter a locked item (citation, equation, figure…), "
                          "so it was not saved.")
    return new_doc


# ---------------------------------------------------------------------- Ask ELM

ELM_SYSTEM = (
    "You edit one section of a LaTeX research paper. Return only the rewritten LaTeX for the text you "
    "are given: no explanations, no code fences. Keep every LaTeX command, citation (\\cite...), "
    "reference (\\ref...), label, maths ($...$), footnote and every [[KEEP-n]] placeholder exactly as "
    "written, each exactly once. Do not add new citations, commands or placeholders. Escape special "
    "characters in new text (write \\% for a percent sign)."
)
_KEEP = re.compile(r"\[\[KEEP-(\d+)\]\]")


def ask_elm(doc: Document, index: int, instruction: str, llm) -> str:
    """Ask ELM to rewrite one section; returns the new full paper text, already validated."""
    instruction = (instruction or "").strip()
    if not instruction:
        raise EditorError("Type what ELM should do, for example \"make this shorter\".")
    sec = _get_section(doc, index)
    items = sec.items
    paras = [k for k, it in enumerate(items) if isinstance(it, Para)]
    if not paras:
        raise EditorError("This section has no text to rewrite yet.")
    first, last = paras[0], paras[-1]
    prefix = "".join(i.src for i in items[:first])
    suffix = "".join(i.src for i in items[last + 1:])
    keeps: list[str] = []
    middle_prompt = []
    for it in items[first:last + 1]:
        if isinstance(it, Block):
            middle_prompt.append(f"[[KEEP-{len(keeps)}]]")
            keeps.append(it.src)
        else:
            middle_prompt.append(it.src)
    middle = "".join(i.src for i in items[first:last + 1])
    prompt = (f"Instruction from the author: {instruction}\n\n"
              f"Rewrite the section \"{sec.title}\" below.\n<<<SECTION\n{''.join(middle_prompt)}\nSECTION>>>")
    reply = llm.complete(prompt, system=ELM_SYSTEM)
    reply = re.sub(r"^\s*```[a-zA-Z]*\s*\n?|\n?\s*```\s*$", "", reply or "").strip()
    reply = reply.replace("<<<SECTION", "").replace("SECTION>>>", "").strip()
    if not reply:
        raise EditorError("ELM returned an empty suggestion; try again.")
    found = [int(n) for n in _KEEP.findall(reply)]
    rejected = ("ELM's suggestion changed a citation, equation, figure or other locked part, so it was not "
                "kept. Try again or rephrase the request.")
    if sorted(found) != list(range(len(keeps))):
        raise EditorError(rejected)
    new_middle = _KEEP.sub(lambda m: keeps[int(m.group(1))], reply)
    if middle.endswith("\n") and not new_middle.endswith("\n"):
        new_middle += "\n"
    new_text = _replace_section(doc, sec, prefix + new_middle + suffix)
    _check_chips(doc, new_text, rejected)
    return new_text


# ------------------------------------------------------------------ files & save

FINAL_NAME = "final_refined_paper.tex"


def _ctx(ws: Workspace) -> RunContext:
    return RunContext(ws=ws, values={}, writer_model="", reflection_model="")


def find_paper(ws: Workspace) -> Path | None:
    """The newest full paper (.tex with \\documentclass) in the run's final folder."""
    final = _ctx(ws).final_dir
    if not final.is_dir():
        return None
    found = []
    for p in final.glob("*.tex"):
        try:
            if "\\documentclass" in p.read_text(errors="ignore"):
                found.append(p)
        except OSError:
            continue
    if not found:
        return None
    return max(found, key=lambda p: (p.stat().st_mtime, p.name == FINAL_NAME))


def read_tex(path: Path) -> str:
    return Path(path).read_bytes().decode("utf-8", "surrogateescape")


def save_tex(ws: Workspace, path: Path, new_text: str, *, expected_sha: str) -> bool:
    """Back up, then atomically write ``new_text``. False (and nothing written) when unchanged."""
    path = Path(path)
    current = path.read_bytes()
    if hashlib.sha256(current).hexdigest() != expected_sha:
        raise EditorError("The paper changed on disk since you opened it (a new run or another tab). "
                          "Reload the editor; your unsaved typing could not be applied.")
    data = new_text.encode("utf-8", "surrogateescape")
    if data == current:
        return False
    backups = ws.state_dir / "editor-backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (backups / f"{stamp}.tex").write_bytes(current)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    marker = ws.state_dir / "edited.json"
    tmp_marker = marker.with_suffix(".json.tmp")
    tmp_marker.write_text(json.dumps({"tex": str(path), "saved_at": _dt.datetime.now().isoformat(timespec="seconds")}))
    os.replace(tmp_marker, marker)
    return True


# ---------------------------------------------------------------------- compile


@dataclass
class CompileResult:
    ok: bool
    pdf: Path | None = None
    pages: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warning: str | None = None


def preview_pages(ws: Workspace) -> list[Path]:
    return sorted((ws.output / "preview").glob("page-*.png"))


def compile_paper(ws: Workspace, tex: Path,
                  compiler: Callable[[Path], Path] = hooks.compile_latex,
                  previewer: Callable[[Path, Path], list[Path]] = hooks.render_preview) -> CompileResult:
    """Build the PDF in a separate folder; only a successful build replaces the PDF and preview."""
    tex = Path(tex)
    build = ws.state_dir / "editor-build"
    shutil.copytree(tex.parent, build, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("pdf_screenshots", ".*"))
    target = build / tex.name
    try:
        built = compiler(target)
    except hooks.HookError as exc:
        log = target.with_suffix(".log")
        errors = hooks.latex_errors(log.read_text(errors="ignore")) if log.exists() else []
        return CompileResult(ok=False, errors=errors or [str(exc)])
    final_pdf = _ctx(ws).final_pdf
    final_pdf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(built, tex.with_suffix(".pdf"))
    shutil.copyfile(built, final_pdf)
    preview = ws.output / "preview"
    staging = ws.state_dir / "editor-preview-new"
    try:
        previewer(final_pdf, staging)
    except (hooks.HookError, OSError, Exception) as exc:  # the PDF is fine; only the pictures failed
        shutil.rmtree(staging, ignore_errors=True)
        return CompileResult(ok=True, pdf=final_pdf, pages=preview_pages(ws),
                             warning=f"The PDF is updated but the page pictures could not be made: {exc}")
    if preview.exists():
        shutil.rmtree(preview)
    os.replace(staging, preview)
    pages = preview_pages(ws)
    try:
        hooks.mirror_preview(pages, final_pdf)
    except OSError:
        pass
    return CompileResult(ok=True, pdf=final_pdf, pages=pages)
