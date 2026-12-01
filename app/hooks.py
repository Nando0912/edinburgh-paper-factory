"""Post-stage connectors: Miro flowchart export, FigureLabs figures, Overleaf push, LaTeX build."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import httpx

MIRO_API = "https://api.miro.com/v2"
FIGURELABS_API = "https://api.figurelabs.ai/v1"


class HookError(RuntimeError):
    """A connector failed; the pipeline reports it without failing the paper."""


# ------------------------------------------------------------------- Miro

FLOWCHART_PROMPT = """Read the methodology section below and extract its workflow as a flowchart.
Return ONLY JSON: {{"nodes": [{{"id": "n1", "label": "short step"}}],
"edges": [{{"from": "n1", "to": "n2", "label": "optional"}}]}}.
Use 4-12 nodes, labels under 40 characters, in execution order.

METHODOLOGY:
{method}
"""


def extract_method_section(tex: str) -> str:
    """Return the text of the first section whose title looks like a methods section."""
    sections = list(re.finditer(r"\\section\*?\{([^}]*)\}", tex))
    for i, match in enumerate(sections):
        if re.search(r"method|approach|framework|model|system", match.group(1), re.I):
            end = sections[i + 1].start() if i + 1 < len(sections) else len(tex)
            return tex[match.end():end].strip()
    return tex[:8000]


def parse_flowchart(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise HookError("ELM did not return flowchart JSON.")
    try:
        graph = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise HookError(f"Flowchart JSON is invalid: {exc}") from exc
    if not isinstance(graph.get("nodes"), list) or not graph["nodes"]:
        raise HookError("Flowchart has no nodes.")
    graph.setdefault("edges", [])
    return graph


def _miro_post(client: httpx.Client, url: str, token: str, body: dict) -> dict:
    try:
        resp = client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise HookError(f"Miro is unreachable: {exc}") from exc
    if resp.status_code == 401:
        raise HookError("Miro rejected MIRO_ACCESS_TOKEN (401). Create a token with boards:write.")
    if resp.status_code >= 400:
        raise HookError(f"Miro returned HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def export_flowchart_to_miro(graph: dict, *, token: str, board_id: str,
                             client: httpx.Client | None = None) -> str:
    """Create one shape per node (left to right), then connectors. Returns the board URL."""
    http = client or httpx.Client(timeout=30)
    base = f"{MIRO_API}/boards/{board_id}"
    ids: dict[str, str] = {}
    for i, node in enumerate(graph["nodes"]):
        item = _miro_post(http, f"{base}/shapes", token, {
            "data": {"content": f"<p>{node['label']}</p>", "shape": "round_rectangle"},
            "position": {"x": (i % 4) * 320, "y": (i // 4) * 200},
            "geometry": {"width": 240, "height": 100},
        })
        ids[str(node["id"])] = item["id"]
    for edge in graph["edges"]:
        start, end = ids.get(str(edge.get("from"))), ids.get(str(edge.get("to")))
        if not (start and end):
            continue
        body: dict = {"startItem": {"id": start}, "endItem": {"id": end}, "shape": "elbowed"}
        if edge.get("label"):
            body["captions"] = [{"content": str(edge["label"])}]
        _miro_post(http, f"{base}/connectors", token, body)
    return f"https://miro.com/app/board/{board_id}/"


# -------------------------------------------------------------- FigureLabs


def _find_url(obj) -> str | None:
    if isinstance(obj, str) and obj.startswith("http"):
        return obj
    if isinstance(obj, dict):
        for key in ("url", "image_url", "output", "result", "data", "images"):
            if key in obj and (found := _find_url(obj[key])):
                return found
    if isinstance(obj, list):
        for item in obj:
            if found := _find_url(item):
                return found
    return None


def _json_object(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError as exc:
        raise HookError(f"FigureLabs returned a non-JSON reply (HTTP {resp.status_code}).") from exc
    if not isinstance(data, dict):
        raise HookError("FigureLabs returned an unexpected reply shape.")
    return data


def figurelabs_generate(prompt: str, dest: Path, *, api_key: str, client: httpx.Client | None = None,
                        timeout: float = 600, poll_interval: float = 5) -> Path:
    """Create a FigureLabs image task, poll it, and download the result to ``dest``."""
    http = client or httpx.Client(timeout=60, follow_redirects=True)
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        resp = http.post(f"{FIGURELABS_API}/images/generations", headers=headers,
                         json={"prompt": prompt, "style": "scientific"})
        if resp.status_code >= 400:
            raise HookError(f"FigureLabs returned HTTP {resp.status_code}: {resp.text[:200]}")
        task = _json_object(resp)
        task_id = task.get("task_id") or task.get("id")
        url = _find_url(task) if not task_id else None
        deadline = time.monotonic() + timeout
        while not url:
            if not task_id or time.monotonic() > deadline:
                raise HookError("FigureLabs task did not finish in time.")
            time.sleep(poll_interval)
            poll = http.get(f"{FIGURELABS_API}/tasks/{task_id}", headers=headers)
            if poll.status_code >= 400:
                raise HookError(f"FigureLabs task check returned HTTP {poll.status_code}.")
            state = _json_object(poll)
            status = str(state.get("status", "")).lower()
            if status in ("failed", "error", "cancelled"):
                raise HookError(f"FigureLabs task failed: {state.get('error') or status}")
            if status in ("succeeded", "success", "completed", "done"):
                url = _find_url(state)
                if not url:
                    raise HookError("FigureLabs finished without an image URL.")
        image = http.get(url)
        image.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise HookError(f"FigureLabs request failed: {exc}") from exc
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(image.content)
    except OSError as exc:
        raise HookError(f"Could not save the FigureLabs image: {exc}") from exc
    return dest


MAX_IMAGE_BYTES = 25 * 1024 * 1024
MIRO_MCP_PROMPT = """Use the Miro tools to draw this flowchart of a research paper's methodology.
{target}
Create one shape per node, left to right in execution order, and connect them with arrows as listed.

FLOWCHART JSON:
{graph}

When you are done, reply with only the URL of the Miro board."""
FIGURELABS_MCP_PROMPT = """Use the FigureLabs tools to create one publication-quality scientific illustration:
{request}

Clean, white background, no decorative text. When it is ready, reply with only a direct download
URL of the image (PNG or JPG)."""


def download_image(url: str, dest: Path, *, client: httpx.Client | None = None) -> Path:
    """Download an https image (a link a connector returned) to ``dest``."""
    if not url.startswith("https://"):
        raise HookError("Refusing a non-https image link.")
    http = client or httpx.Client(timeout=60, follow_redirects=True)
    try:
        resp = http.get(url)
        resp.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise HookError(f"Could not download the image: {exc}") from exc
    if resp.url.scheme != "https":
        raise HookError("The image link redirected away from https; refusing it.")
    kind = resp.headers.get("content-type", "")
    if not kind.startswith("image/") or len(resp.content) > MAX_IMAGE_BYTES:
        raise HookError(f"The link is not an image ({kind or 'unknown type'}).")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
    except OSError as exc:
        raise HookError(f"Could not save the image: {exc}") from exc
    return dest


# ----------------------------------------------------------------- Overleaf


GIT_URL = re.compile(r"^(https|http|file)://[^\s]+$")


def validate_git_url(url: str) -> str:
    """Only plain http(s)/file URLs: never an option (``--upload-pack=``) or ``ext::`` transport."""
    url = (url or "").strip()
    if not GIT_URL.match(url):
        raise HookError("OVERLEAF_GIT_URL must look like https://git.overleaf.com/<project-id>.")
    return url


def public_url(url: str) -> str:
    """Drop any user:password@ part before a URL is stored or opened."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


GIT_TIMEOUT = 180


def _git(args: list[str], cwd: Path | None = None, timeout: int = GIT_TIMEOUT) -> str:
    # GIT_TERMINAL_PROMPT=0: a missing credential fails at once instead of waiting for input.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False,
                             timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise HookError(f"git {' '.join(args[:1])} timed out after {timeout}s (network or Overleaf down?)") from exc
    if out.returncode != 0:
        raise HookError(f"git {' '.join(args[:2])} failed: {(out.stderr or out.stdout).strip()[-300:]}")
    return out.stdout


def push_to_overleaf(git_url: str, final_dir: Path, clone_dir: Path,
                     author: tuple[str, str] = ("Edinburgh Paper Factory", "paper-factory@localhost")) -> None:
    """Sync ``final_dir`` into the Overleaf project's git repo and push.

    Authentication uses the user's git credential helper (Overleaf git token); nothing is stored here.
    """
    git_url = validate_git_url(git_url)
    if (clone_dir / ".git").is_dir():
        _git(["pull", "--ff-only"], cwd=clone_dir)
    else:
        if clone_dir.exists():
            shutil.rmtree(clone_dir)
        _git(["clone", "--quiet", "--", git_url, str(clone_dir)])
    for src in final_dir.rglob("*"):
        rel = src.relative_to(final_dir)
        if src.is_dir() or rel.parts[0].startswith(".") or src.suffix in {".aux", ".log", ".fls", ".fdb_latexmk", ".out", ".synctex.gz"}:
            continue
        dst = clone_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    _git(["add", "-A"], cwd=clone_dir)
    if not _git(["status", "--porcelain"], cwd=clone_dir).strip():
        return
    name, email = author
    _git(["-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "--quiet", "-m",
          "Update paper from Edinburgh Paper Factory"], cwd=clone_dir)
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=clone_dir).strip()
    _git(["push", "--quiet", "origin", f"HEAD:{branch}"], cwd=clone_dir)


# -------------------------------------------------------------------- LaTeX


def latex_errors(log: str) -> list[str]:
    return [line.strip() for line in log.splitlines() if line.startswith("!")]


def compile_latex(tex: Path, timeout: int = 600) -> Path:
    """Build ``tex`` with latexmk. Raises HookError with the first LaTeX errors on failure."""
    if not shutil.which("latexmk"):
        raise HookError("latexmk is not installed (install TeX Live: texlive-full or MacTeX).")
    cmd = ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", tex.name]
    try:
        out = subprocess.run(cmd, cwd=tex.parent, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HookError(f"LaTeX build timed out after {timeout}s") from exc
    pdf = tex.with_suffix(".pdf")
    if out.returncode != 0 or not pdf.exists():
        log_file = tex.with_suffix(".log")
        log = log_file.read_text(errors="ignore") if log_file.exists() else out.stdout
        errors = latex_errors(log) or [out.stdout.strip()[-300:]]
        raise HookError("LaTeX compilation failed: " + " | ".join(errors[:3]))
    return pdf


def herdr_app_home() -> Path:
    import os

    return Path(os.environ.get("HERDR_APP_HOME") or Path.home() / ".config" / "herdr-app")


def mirror_preview(pages: list[Path], pdf: Path, *, app_home: Path | None = None,
                   stamp: str | None = None) -> list[str]:
    """Copy preview pages where the herdr-app ``paper-factory`` mod can ``image()`` them.

    Each render gets new file names (``<stamp>-page-NN.png``) so the window never shows a
    cached older page; the previous render is removed.
    """
    mod_dir = (app_home or herdr_app_home()) / "mods" / "paper-factory"
    if not mod_dir.is_dir():
        return []
    dest = mod_dir / ".preview"
    dest.mkdir(exist_ok=True)
    for old in dest.glob("*.png"):
        old.unlink()
    stamp = stamp or str(int(time.time()))
    names = []
    for page in pages:
        name = f"{stamp}-{page.name}"
        shutil.copy2(page, dest / name)
        names.append(name)
    (dest / "index.json").write_text(json.dumps({"pages": names, "pdf": str(pdf)}))
    return names


def render_preview(pdf: Path, preview_dir: Path, dpi: int = 80, max_pages: int = 30) -> list[Path]:
    """PNG pages (``page-001.png`` ...) for the previews, rendered with pypdfium2 (no system tools)."""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise HookError("pypdfium2 is not installed (run install.sh); the preview stays empty.") from exc
    try:
        doc = pdfium.PdfDocument(str(pdf))
    except (pdfium.PdfiumError, OSError) as exc:
        raise HookError(f"Could not open the PDF for the preview: {exc}") from exc
    if preview_dir.exists():
        shutil.rmtree(preview_dir)
    preview_dir.mkdir(parents=True)
    pages: list[Path] = []
    try:
        for i in range(min(len(doc), max_pages)):
            out = preview_dir / f"page-{i + 1:03d}.png"
            doc[i].render(scale=dpi / 72).to_pil().save(out)
            pages.append(out)
    except (pdfium.PdfiumError, OSError) as exc:
        raise HookError(f"Could not render the preview: {exc}") from exc
    finally:
        doc.close()
    (preview_dir / "index.json").write_text(json.dumps({"pages": [p.name for p in pages],
                                                        "pdf": str(pdf), "updated": int(time.time())}))
    return pages
