import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from app import ingest


class FakeLLM:
    def __init__(self, reply: str = "# Research Idea\n\n## Gap\nX") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str, system: str | None = None) -> str:
        self.prompts.append(prompt)
        return self.reply


def transport(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_reconstruct_abstract_from_inverted_index():
    idx = {"Deep": [0], "learning": [1, 3], "is": [2]}
    assert ingest.reconstruct_abstract(idx) == "Deep learning is learning"


def test_openalex_search_sends_key_and_parses_works():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"results": [{
            "display_name": "A Paper", "publication_year": 2024, "doi": "https://doi.org/10.1/x",
            "cited_by_count": 7, "abstract_inverted_index": {"Hello": [0], "world": [1]},
            "authorships": [{"author": {"display_name": "Ada"}}],
        }]})

    works = ingest.openalex_search("graph networks", api_key="KEY", client=transport(handler))
    assert "api.openalex.org/works" in seen["url"]
    assert "api_key=KEY" in seen["url"]
    assert works[0].title == "A Paper"
    assert works[0].abstract == "Hello world"
    assert works[0].authors == ["Ada"]


def test_openalex_rate_limit_raises_helpful_error():
    with pytest.raises(ingest.IngestError, match="OPENALEX_API_KEY"):
        ingest.openalex_search("q", client=transport(lambda r: httpx.Response(429)))
    reply = httpx.Response(429, json={"message": "retry in 34s"})
    with pytest.raises(ingest.IngestError, match="retry in 34s"):
        ingest.openalex_search("q", client=transport(lambda r: reply))


def test_build_idea_writes_idea_sparse_and_related_work(tmp_path: Path):
    ws = ingest.Workspace(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"display_name": "Prior", "publication_year": 2023,
                                                      "abstract_inverted_index": {"Prior": [0]}}]})

    llm = FakeLLM()
    out = ingest.build_idea(ws, llm, keywords="graph networks", client=transport(handler))
    assert out == tmp_path / "raw_materials" / "idea_sparse.md"
    assert out.read_text().startswith("# Research Idea")
    assert "Prior" in llm.prompts[0]
    related = json.loads((tmp_path / "raw_materials" / "related_work.json").read_text())
    assert related[0]["title"] == "Prior"


def test_build_idea_needs_some_input(tmp_path: Path):
    with pytest.raises(ingest.IngestError):
        ingest.build_idea(ingest.Workspace(tmp_path), FakeLLM(), keywords="  ")


def test_experimental_log_concatenates_with_headers_and_rejects_unknown(tmp_path: Path):
    ws = ingest.Workspace(tmp_path)
    a = tmp_path / "results.csv"
    a.write_text("model,acc\nours,0.91\n")
    b = tmp_path / "notes.json"
    b.write_text('{"lr": 0.001}')
    bad = tmp_path / "virus.exe"
    bad.write_text("x")
    out, skipped = ingest.build_experimental_log(ws, [a, b, bad],
                                                 converter=lambda p: f"converted {p.name}")
    text = out.read_text()
    assert "## Source file: results.csv" in text
    assert "converted notes.json" in text
    assert skipped == ["virus.exe"]


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return buf.getvalue()


KIT = "\\documentclass{article}\n\\usepackage{acl}\n\\begin{document}\nLong instructions\n\\end{document}\n"

VENUE = {"id": "acl", "name": "ACL", "template_zip_url": "https://example.org/acl.zip",
         "archive_subdir": "acl-master", "main_tex": "acl_latex.tex", "cfp_url": "https://example.org/cfp"}


def test_install_template_from_venue_renames_main_tex(tmp_path: Path):
    payload = _zip_bytes({"acl-master/acl_latex.tex": KIT,
                          "acl-master/acl.sty": "%sty", "acl-master/acl_natbib.bst": "%bst", "other/ignored.tex": "x"})
    ws = ingest.Workspace(tmp_path)
    ingest.install_template(ws, venue=VENUE,
                            client=transport(lambda r: httpx.Response(200, content=payload)))
    tpl = tmp_path / "my_template"
    assert (tpl / "template_original.tex").read_text() == KIT
    skeleton = (tpl / "template.tex").read_text()
    assert skeleton.startswith("\\documentclass{article}\n\\usepackage{acl}")
    assert "Long instructions" not in skeleton
    for marker in ("ABSTRACT", "INTRODUCTION", "RELATED WORK", "METHOD", "EXPERIMENTS", "CONCLUSION"):
        assert f"%%%%%%%%% {marker} %%%%%%%%%" in skeleton
    assert "\\bibliographystyle{acl_natbib}" in skeleton
    assert (tpl / "acl.sty").exists()
    assert (tpl / "references.bib").exists()
    assert not (tpl / "ignored.tex").exists()


def test_install_template_custom_zip_finds_documentclass(tmp_path: Path):
    zip_path = tmp_path / "mine.zip"
    zip_path.write_bytes(_zip_bytes({"kit/sections/intro.tex": "intro",
                                     "kit/paper.tex": "\\documentclass{mycls}\n\\begin{document}\nx\n\\end{document}",
                                     "kit/mycls.cls": "%"}))
    ws = ingest.Workspace(tmp_path / "ws")
    ingest.install_template(ws, zip_path=zip_path)
    tpl = tmp_path / "ws" / "my_template"
    assert (tpl / "template.tex").read_text().startswith("\\documentclass{mycls}")
    assert "\\bibliographystyle{plain}" in (tpl / "template.tex").read_text()
    assert (tpl / "sections" / "intro.tex").exists()


def test_install_template_rejects_zip_slip(tmp_path: Path):
    zip_path = tmp_path / "evil.zip"
    zip_path.write_bytes(_zip_bytes({"../escape.tex": "\\documentclass{x}"}))
    with pytest.raises(ingest.IngestError, match="unsafe"):
        ingest.install_template(ingest.Workspace(tmp_path / "ws"), zip_path=zip_path)


def test_install_template_download_failure_is_reported(tmp_path: Path):
    with pytest.raises(ingest.IngestError, match="download"):
        ingest.install_template(ingest.Workspace(tmp_path), venue=VENUE,
                                client=transport(lambda r: httpx.Response(404)))


def test_build_guidelines_from_url_uses_llm(tmp_path: Path):
    ws = ingest.Workspace(tmp_path)
    llm = FakeLLM("# Formatting rules\n- 8 pages")
    html = "<html><body><h1>Call</h1><p>Papers must not exceed 8 pages.</p></body></html>"
    out = ingest.build_guidelines(ws, llm, url="https://example.org/cfp",
                                  client=transport(lambda r: httpx.Response(200, text=html)),
                                  html_to_text=lambda s: "Papers must not exceed 8 pages.")
    assert out == tmp_path / "my_template" / "guidelines.md"
    assert "8 pages" in out.read_text()
    assert "Papers must not exceed 8 pages." in llm.prompts[0]


def test_build_guidelines_fetch_failure_suggests_pasting(tmp_path: Path):
    with pytest.raises(ingest.IngestError, match="paste"):
        ingest.build_guidelines(ingest.Workspace(tmp_path), FakeLLM(), url="https://example.org/cfp",
                                client=transport(lambda r: httpx.Response(403)))


def test_install_template_falls_back_to_mirrors(tmp_path: Path):
    payload = _zip_bytes({"acl-master/acl_latex.tex": KIT})
    tried = []

    def handler(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        if request.url.host == "example.org":
            raise httpx.ConnectError("Network is unreachable")
        return httpx.Response(200, content=payload)

    venue = {**VENUE, "template_zip_mirrors": ["https://mirror.example.net/acl.zip"]}
    ingest.install_template(ingest.Workspace(tmp_path), venue=venue, client=transport(handler))
    assert tried == ["example.org", "mirror.example.net"]


def test_install_template_uses_bst_from_subfolder(tmp_path: Path):
    zip_path = tmp_path / "ieee.zip"
    zip_path.write_bytes(_zip_bytes({"IEEEtran/bare_conf.tex": KIT, "IEEEtran/bibtex/IEEEtran.bst": "%bst"}))
    ws = ingest.Workspace(tmp_path / "ws")
    ingest.install_template(ws, zip_path=zip_path)
    assert "\\bibliographystyle{IEEEtran}" in (ws.template_dir / "template.tex").read_text()
    assert (ws.template_dir / "IEEEtran.bst").exists()


def test_build_idea_accepts_notes_alone_and_puts_them_in_the_prompt(tmp_path: Path):
    llm = FakeLLM()
    notes = "We study {braces} and how graph networks help."
    out = ingest.build_idea(ingest.Workspace(tmp_path), llm, notes=notes,
                            client=transport(lambda r: httpx.Response(500)))
    assert out.read_text().startswith("# Research Idea")
    assert notes in llm.prompts[0]


def test_build_idea_without_notes_keeps_previous_prompt(tmp_path: Path):
    llm = FakeLLM()
    ingest.build_idea(ingest.Workspace(tmp_path), llm, keywords="graph networks",
                      client=transport(lambda r: httpx.Response(200, json={"results": []})))
    assert "graph networks" in llm.prompts[0]
    assert "(none given)" in llm.prompts[0]


def test_experimental_log_accepts_powerpoint(tmp_path: Path):
    deck = tmp_path / "results.pptx"
    deck.write_bytes(b"fake")
    out, skipped = ingest.build_experimental_log(ingest.Workspace(tmp_path / "ws"), [deck],
                                                 converter=lambda p: "| acc | 0.9 |")
    assert skipped == []
    assert "| acc | 0.9 |" in out.read_text()


def test_every_nested_bst_is_copied_to_the_template_root(tmp_path):
    """Springer's class picks sn-mathphys-num.bst itself; it lives in the kit's bst/ folder."""
    (tmp_path / "bst").mkdir()
    (tmp_path / "bst" / "sn-mathphys-num.bst").write_text("% num")
    (tmp_path / "bst" / "sn-apacite.bst").write_text("% apa")
    ingest._pick_bst(tmp_path)
    assert (tmp_path / "sn-mathphys-num.bst").read_text() == "% num"
    assert (tmp_path / "sn-apacite.bst").exists()


def test_root_bst_is_never_overwritten_by_a_nested_copy(tmp_path):
    (tmp_path / "IEEEtran.bst").write_text("% root")
    (tmp_path / "bibtex").mkdir()
    (tmp_path / "bibtex" / "IEEEtran.bst").write_text("% nested")
    assert ingest._pick_bst(tmp_path) == "IEEEtran"
    assert (tmp_path / "IEEEtran.bst").read_text() == "% root"


def test_skeleton_omits_bibliographystyle_when_the_kit_style_sets_it():
    """acl.sty already calls \\bibliographystyle; a second one makes BibTeX fail."""
    original = "\\documentclass{article}\n\\usepackage{acl}\n\\begin{document}\nx\n\\end{document}\n"
    tex = ingest.make_skeleton(original, "acl_natbib", kit_sets_style=True)
    assert "\\bibliographystyle" not in tex and "\\bibliography{references}" in tex
    assert "\\bibliographystyle{acl_natbib}" in ingest.make_skeleton(original, "acl_natbib")


def test_kit_sets_style_detects_uncommented_calls_only(tmp_path):
    (tmp_path / "acl.sty").write_text("% \\bibliographystyle{x}\n\\bibliographystyle{acl_natbib}\n")
    assert ingest._kit_sets_bibstyle(tmp_path)
    (tmp_path / "acl.sty").write_text("% \\bibliographystyle{x}\n")
    assert not ingest._kit_sets_bibstyle(tmp_path)
