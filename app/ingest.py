"""Pre-flight ingestion: turns raw user inputs into PaperOrchestra's four inputs.

* Card 1 Idea Summary (I)      -> ``raw_materials/idea_sparse.md``
* Card 2 Experimental Log (E)  -> ``raw_materials/experimental_log.md``
* Card 3 LaTeX Template (T)    -> ``my_template/template.tex`` (+ .cls/.sty/.bst)
* Card 4 Guidelines (G)        -> ``my_template/guidelines.md``
"""

from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

import httpx

from app.llm import Completer, LLMError

OPENALEX_WORKS = "https://api.openalex.org/works"
EXPERIMENT_EXTENSIONS = {".pdf", ".xlsx", ".xls", ".csv", ".docx", ".pptx", ".json", ".ipynb", ".md", ".txt"}
MAX_SOURCE_CHARS = 60_000
MAX_TEMPLATE_BYTES = 200 * 1024 * 1024
USER_AGENT = "edinburgh-paper-factory/0.1"


class IngestError(RuntimeError):
    """A user-facing ingestion failure (bad input, network, or LLM)."""


@dataclass(frozen=True)
class Workspace:
    root: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser().resolve())

    @property
    def raw_materials(self) -> Path:
        return self.root / "raw_materials"

    @property
    def template_dir(self) -> Path:
        return self.root / "my_template"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def state_dir(self) -> Path:
        return self.root / ".paper-factory"

    def ensure(self) -> "Workspace":
        for d in (self.raw_materials, self.template_dir, self.output, self.state_dir):
            d.mkdir(parents=True, exist_ok=True)
        return self

    def status(self) -> dict[str, bool]:
        return {
            "idea": (self.raw_materials / "idea_sparse.md").is_file(),
            "experimental_log": (self.raw_materials / "experimental_log.md").is_file(),
            "template": (self.template_dir / "template.tex").is_file(),
            "guidelines": (self.template_dir / "guidelines.md").is_file(),
        }


@dataclass
class Work:
    title: str
    year: int | None = None
    doi: str | None = None
    cited_by: int = 0
    abstract: str = ""
    authors: list[str] = field(default_factory=list)


def _client(client: httpx.Client | None) -> httpx.Client:
    return client or httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT})


# ---------------------------------------------------------------- Card 1: idea


def reconstruct_abstract(inverted: dict[str, list[int]] | None) -> str:
    if not inverted:
        return ""
    positions = sorted((pos, word) for word, poss in inverted.items() for pos in poss)
    return " ".join(word for _, word in positions)


def _work(raw: dict) -> Work:
    return Work(
        title=raw.get("display_name") or raw.get("title") or "Untitled",
        year=raw.get("publication_year"),
        doi=raw.get("doi"),
        cited_by=raw.get("cited_by_count") or 0,
        abstract=reconstruct_abstract(raw.get("abstract_inverted_index")),
        authors=[a.get("author", {}).get("display_name", "") for a in raw.get("authorships", [])][:6],
    )


def _openalex_get(client: httpx.Client, url: str, params: dict) -> dict:
    try:
        resp = client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise IngestError(f"OpenAlex is unreachable ({exc}). Check your connection and retry.") from exc
    if resp.status_code in (401, 403, 409, 429):
        try:
            detail = resp.json().get("message", "")
        except ValueError:
            detail = ""
        raise IngestError(
            f"OpenAlex refused the request (HTTP {resp.status_code}{': ' + detail if detail else ''}). "
            "Keyless use is limited; create a free key at https://openalex.org/settings/api "
            "and save it as OPENALEX_API_KEY."
        )
    if resp.status_code == 404:
        return {}
    if resp.status_code >= 400:
        raise IngestError(f"OpenAlex returned HTTP {resp.status_code}.")
    return resp.json()


def openalex_search(query: str, *, api_key: str | None = None, per_page: int = 12,
                    client: httpx.Client | None = None) -> list[Work]:
    params = {"search": query, "per_page": per_page, "sort": "relevance_score:desc"}
    if api_key:
        params["api_key"] = api_key
    data = _openalex_get(_client(client), OPENALEX_WORKS, params)
    return [_work(r) for r in data.get("results", [])]


def openalex_by_doi(doi: str, *, api_key: str | None = None, client: httpx.Client | None = None) -> Work | None:
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I)
    if not doi:
        return None
    params = {"api_key": api_key} if api_key else {}
    data = _openalex_get(_client(client), f"{OPENALEX_WORKS}/doi:{doi}", params)
    return _work(data) if data else None


IDEA_SYSTEM = (
    "You are a research advisor at the University of Edinburgh. Write concise, factual Markdown. "
    "Never invent results or citations that are not in the provided material."
)

IDEA_PROMPT = """Synthesise a sparse research idea summary for an academic paper.

Topic keywords: {keywords}

The author's own description of the research idea:
{notes}

Related literature retrieved from OpenAlex (title, year, citations, abstract):
{literature}

Excerpts from the author's reference PDFs:
{pdfs}

Write Markdown with exactly these sections:
# Research Idea
## Problem and Motivation
## Research Gap (grounded in the literature above)
## Hypothesis
## Proposed Method (high level)
## Expected Contributions
## Key Related Work (bullet list: title, year)
"""


def build_idea(ws: Workspace, llm: Completer, *, keywords: str = "", dois: Iterable[str] = (),
               pdf_paths: Iterable[Path] = (), openalex_key: str | None = None,
               client: httpx.Client | None = None,
               converter: Callable[[Path], str] | None = None, notes: str = "") -> Path:
    """``notes`` is the author's free-text description of the idea (optional)."""
    dois = [d for d in dois if d.strip()]
    pdf_paths = list(pdf_paths)
    if not notes.strip() and not keywords.strip() and not dois and not pdf_paths:
        raise IngestError("Describe your idea, or give topic keywords, a seed DOI, or a reference PDF.")
    ws.ensure()
    http = _client(client)
    works: list[Work] = []
    for doi in dois:
        if (w := openalex_by_doi(doi, api_key=openalex_key, client=http)) is not None:
            works.append(w)
    if keywords.strip():
        works.extend(openalex_search(keywords.strip(), api_key=openalex_key, client=http))
    seen: set[str] = set()
    unique = [w for w in works if not (w.title.lower() in seen or seen.add(w.title.lower()))]

    convert = converter or convert_to_markdown
    pdf_text = "\n\n".join(f"### {p.name}\n{convert(p)[:4000]}" for p in pdf_paths) or "(none)"
    literature = "\n\n".join(
        f"- {w.title} ({w.year or 'n.d.'}, {w.cited_by} citations)\n  {w.abstract[:1200]}" for w in unique
    ) or "(no OpenAlex results)"
    try:
        text = llm.complete(IDEA_PROMPT.format(keywords=keywords or "(from seeds)", literature=literature,
                                               pdfs=pdf_text, notes=notes.strip() or "(none given)"),
                            system=IDEA_SYSTEM)
    except LLMError as exc:
        raise IngestError(str(exc)) from exc
    (ws.raw_materials / "related_work.json").write_text(json.dumps([asdict(w) for w in unique], indent=2))
    out = ws.raw_materials / "idea_sparse.md"
    out.write_text(text.strip() + "\n")
    return out


# ----------------------------------------------------- Card 2: experimental log


def convert_to_markdown(path: Path) -> str:
    """Convert one file with MarkItDown (tables stay as Markdown tables)."""
    try:
        from markitdown import MarkItDown
    except ImportError as exc:
        raise IngestError("markitdown is not installed; run install.sh") from exc
    try:
        return MarkItDown(enable_plugins=False).convert(str(path)).text_content
    except Exception as exc:  # markitdown raises many converter-specific types
        raise IngestError(f"Could not convert {path.name}: {exc}") from exc


def build_experimental_log(ws: Workspace, files: Iterable[Path], *,
                           converter: Callable[[Path], str] | None = None) -> tuple[Path, list[str]]:
    convert = converter or convert_to_markdown
    ws.ensure()
    parts: list[str] = ["# Experimental Log", "",
                        "Converted from the author's raw experiment files. Numerical tables are kept verbatim."]
    skipped: list[str] = []
    for path in files:
        path = Path(path)
        if path.suffix.lower() not in EXPERIMENT_EXTENSIONS:
            skipped.append(path.name)
            continue
        body = convert(path).strip()
        if len(body) > MAX_SOURCE_CHARS:
            body = body[:MAX_SOURCE_CHARS] + "\n\n[... truncated ...]"
        parts += ["", f"## Source file: {path.name}", "", body]
    if len(parts) == 3:
        raise IngestError("None of the uploaded files could be used (accepted: "
                          + ", ".join(sorted(EXPERIMENT_EXTENSIONS)) + ").")
    out = ws.raw_materials / "experimental_log.md"
    out.write_text("\n".join(parts) + "\n")
    return out, skipped


# --------------------------------------------------------- Card 3: LaTeX template


def load_venues(path: Path | None = None) -> list[dict]:
    path = path or Path(__file__).resolve().parent.parent / "venues.json"
    return json.loads(path.read_text())["venues"]


def _download(url: str, client: httpx.Client) -> bytes:
    try:
        resp = client.get(url)
    except httpx.HTTPError as exc:
        raise IngestError(f"Template download failed ({exc}). Upload the .zip manually instead.") from exc
    if resp.status_code >= 400:
        raise IngestError(f"Template download failed: HTTP {resp.status_code} for {url}. "
                          "Upload the .zip manually instead.")
    return resp.content


def _download_any(urls: list[str], client: httpx.Client) -> bytes:
    """Try each URL in turn (CTAN's redirector sometimes picks an unreachable mirror)."""
    errors = []
    for url in urls:
        try:
            return _download(url, client)
        except IngestError as exc:
            errors.append(str(exc))
    raise IngestError(errors[-1] if len(errors) == 1 else "All template downloads failed: " + " | ".join(errors))


def _safe_extract(data: bytes, dest: Path) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise IngestError("The template is not a valid .zip archive.") from exc
    with zf:
        for info in zf.infolist():
            name = PurePosixPath(info.filename)
            if name.is_absolute() or ".." in name.parts:
                raise IngestError(f"Refusing unsafe path in archive: {info.filename}")
        if sum(i.file_size for i in zf.infolist()) > MAX_TEMPLATE_BYTES:
            raise IngestError("The template archive is larger than 200 MB once extracted.")
        try:
            zf.extractall(dest)
        except (OSError, zipfile.BadZipFile) as exc:
            raise IngestError(f"Could not extract the template archive: {exc}") from exc


def _find_main_tex(root: Path) -> Path:
    candidates = [p for p in root.rglob("*.tex") if "\\documentclass" in p.read_text(errors="ignore")]
    if not candidates:
        raise IngestError("No .tex file with \\documentclass found in the template archive.")
    preferred = ("template.tex", "main.tex")
    candidates.sort(key=lambda p: (p.name not in preferred, len(p.relative_to(root).parts), p.name))
    return candidates[0]


SECTIONS = [("Introduction", "sec:intro", "INTRODUCTION"), ("Related Work", "sec:related_work", "RELATED WORK"),
            ("Methodology", "sec:method", "METHOD"), ("Experiments", "sec:experiments", "EXPERIMENTS"),
            ("Conclusion", "sec:conclusion", "CONCLUSION")]


def _pick_bst(template_dir: Path) -> str | None:
    """Root-level .bst first, else the shallowest one. Every nested .bst is copied to the root.

    Some classes choose their style themselves (Springer's sn-jnl picks sn-mathphys-num.bst,
    which its kit keeps in bst/), so BibTeX must find all of them, not only the one we pick.
    """
    found = sorted(template_dir.rglob("*.bst"), key=lambda p: (len(p.relative_to(template_dir).parts), p.name))
    if not found:
        return None
    for bst in found:
        if bst.parent != template_dir and not (template_dir / bst.name).exists():
            shutil.copy2(bst, template_dir / bst.name)
    return found[0].stem


def _kit_sets_bibstyle(template_dir: Path) -> bool:
    """True when a kit .sty already calls \\bibliographystyle (e.g. acl.sty): a second call breaks BibTeX."""
    for sty in template_dir.glob("*.sty"):
        for line in sty.read_text(errors="ignore").splitlines():
            if "\\bibliographystyle{" in line.split("%", 1)[0]:
                return True
    return False


def make_skeleton(original: str, bst: str | None, *, kit_sets_style: bool = False) -> str:
    """Keep a venue kit's preamble; replace its body with PaperOrchestra's skeleton.

    paper-orchestra's own templates (templates/<venue>/template.tex) are a preamble plus empty
    marked sections; raw venue kits are full instruction documents that would mislead the
    writer agents. The original stays in ``template_original.tex``.
    """
    if "\\begin{document}" not in original:
        raise IngestError("The template has no \\begin{document}.")
    preamble = original.split("\\begin{document}", 1)[0].rstrip()
    springer = "sn-jnl" in preamble
    lines = [preamble, ""]
    if "\\title{" not in preamble and not springer:
        lines += ["\\title{My Title}", "\\author{Ambitious AI Researcher}", ""]
    lines += ["\\begin{document}", ""]
    if springer:
        lines += ["\\title{My Title}", "\\author{Ambitious AI Researcher}",
                  "%%%%%%%%% ABSTRACT %%%%%%%%%", "\\abstract{Abstract here.}", "%%%%%%%%% ABSTRACT %%%%%%%%%",
                  "\\maketitle", ""]
    else:
        lines += ["\\maketitle", "", "\\begin{abstract}", "%%%%%%%%% ABSTRACT %%%%%%%%%", "Abstract here.",
                  "%%%%%%%%% ABSTRACT %%%%%%%%%", "\\end{abstract}", ""]
    for title, label, marker in SECTIONS:
        lines += [f"\\section{{{title}}}", f"\\label{{{label}}}", f"%%%%%%%%% {marker} %%%%%%%%%",
                  f"{title} here.", f"%%%%%%%%% {marker} %%%%%%%%%", ""]
    lines += ["%%%%%%%%% REFERENCES %%%%%%%%%"]
    if not springer and not kit_sets_style:
        lines += [f"\\bibliographystyle{{{bst or 'plain'}}}"]
    lines += ["\\bibliography{references}", "%%%%%%%%% REFERENCES %%%%%%%%%", "",
              "%%%%%%%%% Appendix %%%%%%%%%", "% If you want to add appendix, uncomment the following lines:",
              "% \\appendix", "% \\section{xxx}", "%%%%%%%%% Appendix %%%%%%%%%", "", "\\end{document}", ""]
    return "\n".join(lines)


def install_template(ws: Workspace, *, venue: dict | None = None, zip_path: Path | None = None,
                     client: httpx.Client | None = None) -> Path:
    if (venue is None) == (zip_path is None):
        raise IngestError("Choose a venue or upload a custom .zip (exactly one).")
    data = Path(zip_path).read_bytes() if zip_path else _download_any(
        [venue["template_zip_url"], *venue.get("template_zip_mirrors", [])], _client(client))
    with tempfile.TemporaryDirectory(prefix="pf-template-") as tmp:
        tmp_root = Path(tmp)
        _safe_extract(data, tmp_root)
        if venue:
            src = tmp_root / venue.get("archive_subdir", "")
            if not src.is_dir():
                raise IngestError(f"Expected folder {venue.get('archive_subdir')} not found in the archive; "
                                  "the venue kit may have moved. Upload the .zip manually.")
            main = src / venue["main_tex"] if venue.get("main_tex") else _find_main_tex(src)
            if not main.is_file():
                raise IngestError(f"{venue['main_tex']} not found in the venue kit.")
        else:
            main = _find_main_tex(tmp_root)
            src = main.parent
        ws.ensure()
        keep = {"guidelines.md"}
        for child in ws.template_dir.iterdir():
            if child.name not in keep:
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        shutil.copytree(src, ws.template_dir, dirs_exist_ok=True)
        rel = main.relative_to(src)
        original = ws.template_dir / "template_original.tex"
        (ws.template_dir / rel).rename(original)
        bst = _pick_bst(ws.template_dir)
        (ws.template_dir / "template.tex").write_text(make_skeleton(original.read_text(errors="ignore"), bst,
                                                                         kit_sets_style=_kit_sets_bibstyle(ws.template_dir)))
    bib = ws.template_dir / "references.bib"
    if not bib.exists():
        bib.write_text("% Filled by PaperOrchestra's literature review stage\n")
    if venue:
        (ws.state_dir / "venue.json").write_text(json.dumps(venue, indent=2))
    return ws.template_dir / "template.tex"


# ------------------------------------------------------------ Card 4: guidelines

GUIDELINES_SYSTEM = "You extract author instructions into precise, checkable formatting rules. Never invent rules."

GUIDELINES_PROMPT = """Below are the author instructions / call for papers for {venue}.
Rewrite them as strict Markdown rules for an automated paper writer.

Use exactly these sections (write "Not specified" when the source says nothing):
# Conference Guidelines: {venue}
## Page Limits
## Anonymity and Submission Format
## Required Sections and Statements
## Figures, Tables and References
## Typography and Template Rules
## Other Hard Constraints

Hint from the venue registry: {hint}

SOURCE:
{source}
"""


def _html_to_text(html: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
        fh.write(html)
        path = Path(fh.name)
    try:
        return convert_to_markdown(path)
    finally:
        path.unlink(missing_ok=True)


def build_guidelines(ws: Workspace, llm: Completer, *, url: str | None = None, text: str | None = None,
                     venue_name: str = "the target venue", hint: str = "",
                     client: httpx.Client | None = None,
                     html_to_text: Callable[[str], str] | None = None) -> Path:
    if not url and not (text and text.strip()):
        raise IngestError("Give a guidelines URL or paste the author instructions.")
    source = (text or "").strip()
    if url:
        try:
            resp = _client(client).get(url)
        except httpx.HTTPError as exc:
            raise IngestError(f"Could not fetch {url} ({exc}); paste the instructions instead.") from exc
        if resp.status_code >= 400:
            raise IngestError(f"{url} returned HTTP {resp.status_code} (sites like ieee.org block automated "
                              "fetches); paste the instructions text instead.")
        fetched = (html_to_text or _html_to_text)(resp.text)
        source = (fetched + "\n\n" + source).strip()
    try:
        rules = llm.complete(GUIDELINES_PROMPT.format(venue=venue_name, hint=hint or "none",
                                                      source=source[:MAX_SOURCE_CHARS]),
                             system=GUIDELINES_SYSTEM)
    except LLMError as exc:
        raise IngestError(str(exc)) from exc
    ws.ensure()
    out = ws.template_dir / "guidelines.md"
    out.write_text(rules.strip() + "\n")
    return out
