"""bin/install-tools.sh and app/tools.py: bundled uv, Node.js and TinyTeX without admin rights."""
import hashlib
import os
import re
import subprocess
from pathlib import Path

import shutil

import pytest

from app import tools

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin" / "install-tools.sh"


def fake(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


def lib(tmp_path: Path, snippet: str, extra_path: Path | None = None) -> subprocess.CompletedProcess:
    """Source the script as a library and run one snippet against it."""
    path = f"{extra_path}:/usr/bin:/bin" if extra_path else "/usr/bin:/bin"
    env = {"PATH": path, "HOME": str(tmp_path), "PF_TOOLS_HOME": str(tmp_path / "data" / "edinburgh-paper-factory" / "tools"),
           "PF_TOOLS_LIB": "1"}
    return subprocess.run(["sh", "-c", f'. "{SCRIPT}"; {snippet}'], capture_output=True, text=True, env=env)


@pytest.fixture
def bindir(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    return d


def test_every_platform_has_a_url_and_a_sha256_for_every_tool(tmp_path):
    for tool in ("uv", "node", "tinytex"):
        for plat in ("linux-x64", "linux-arm64", "mac-arm64", "mac-x64"):
            out = lib(tmp_path, f"source_for {tool} {plat}")
            assert out.returncode == 0, (tool, plat)
            url, sha = out.stdout.split()
            assert url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", sha), (tool, plat)


def test_download_with_wrong_checksum_is_refused_and_removed(tmp_path, bindir):
    fake(bindir, "curl", 'while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done; echo evil > "$out"\n')
    dest = tmp_path / "file.tgz"
    out = lib(tmp_path, f'fetch_verified https://x.example/a.tgz {"0" * 64} "{dest}"', bindir)
    assert out.returncode != 0
    assert "checksum mismatch" in out.stderr
    assert not dest.exists() and not Path(str(dest) + ".partial").exists()


def test_download_with_right_checksum_is_kept(tmp_path, bindir):
    fake(bindir, "curl", 'while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done; printf good > "$out"\n')
    dest = tmp_path / "file.tgz"
    sha = hashlib.sha256(b"good").hexdigest()
    out = lib(tmp_path, f'fetch_verified https://x.example/a.tgz {sha} "{dest}"', bindir)
    assert out.returncode == 0, out.stderr
    assert dest.read_bytes() == b"good"


def test_existing_uv_and_new_enough_node_are_reused_without_downloading(tmp_path, bindir):
    calls = tmp_path / "downloads.log"
    fake(bindir, "curl", f'echo "$*" >> "{calls}"; exit 1\n')
    fake(bindir, "uv", "echo uv 0.9\n")
    fake(bindir, "node", "echo v22.19.0\n")
    out = lib(tmp_path, "ensure_uv && ensure_node", bindir)
    assert out.returncode == 0, out.stderr
    assert "using" in out.stdout and not calls.exists()


def test_old_node_is_not_reused(tmp_path, bindir):
    fake(bindir, "node", "echo v20.11.0\n")
    assert lib(tmp_path, "node_ok", bindir).returncode != 0
    fake(bindir, "node", "echo v23.1.0\n")
    assert lib(tmp_path, "node_ok", bindir).returncode == 0


def test_uninstall_refuses_a_folder_that_is_not_ours(tmp_path):
    out = subprocess.run(["sh", str(SCRIPT), "--uninstall"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PF_TOOLS_HOME": str(tmp_path)})
    assert out.returncode != 0 and "refusing" in out.stderr
    assert tmp_path.exists()


def make_tools(home: Path, *, latex_complete: bool = True) -> dict[str, Path]:
    v = tools.versions()
    uv = home / f"uv-{v['uv']}"
    node = home / f"node-v{v['node']}" / "bin"
    tex = home / f"tinytex-{v['tinytex']}" / "bin" / "x86_64-linux"
    for d in (uv, node, tex):
        d.mkdir(parents=True)
    if latex_complete:
        (home / f"tinytex-{v['tinytex']}" / ".complete").touch()
    return {"uv": uv, "node": node, "latex": tex}


def test_versions_come_from_the_install_script():
    v = tools.versions()
    text = SCRIPT.read_text()
    for key, var in (("uv", "UV_VERSION"), ("node", "NODE_VERSION"), ("tinytex", "TINYTEX_VERSION")):
        assert f"{var}={v[key]}" in text


def test_path_puts_bundled_tools_first_and_skips_unfinished_latex(tmp_path, monkeypatch):
    home = tmp_path / "tools"
    dirs = make_tools(home, latex_complete=False)
    monkeypatch.setenv("PF_TOOLS_HOME", str(home))
    env = tools.with_tools({"PATH": "/usr/bin:/bin"})
    parts = env["PATH"].split(os.pathsep)
    assert parts[:2] == [str(dirs["uv"]), str(dirs["node"])]
    assert str(dirs["latex"]) not in parts  # an interrupted TinyTeX install is not used
    (home / f"tinytex-{tools.versions()['tinytex']}" / ".complete").touch()
    assert str(dirs["latex"]) in tools.with_tools({"PATH": "/usr/bin"})["PATH"].split(os.pathsep)


def test_activate_is_idempotent(tmp_path, monkeypatch):
    home = tmp_path / "tools"
    make_tools(home)
    monkeypatch.setenv("PF_TOOLS_HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    tools.activate()
    once = os.environ["PATH"]
    tools.activate()
    assert os.environ["PATH"] == once


def test_tools_env_script_matches_the_python_helper(tmp_path, monkeypatch):
    """bin/paper-factory (shell) and the app (Python) must see the same PATH."""
    home = tmp_path / "tools"
    make_tools(home)
    out = subprocess.run(["sh", "-c", f'. "{ROOT}/bin/tools-env.sh"; printf %s "$PATH"'], capture_output=True,
                         text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PF_TOOLS_HOME": str(home),
                                         "PF_ROOT": str(ROOT)})
    monkeypatch.setenv("PF_TOOLS_HOME", str(home))
    assert out.returncode == 0, out.stderr
    assert out.stdout == tools.with_tools({"PATH": "/usr/bin:/bin"})["PATH"]


def test_failed_optional_download_warns_but_uv_failure_stops(tmp_path, bindir):
    """No network: uv must stop the install (no Python without it); Node/LaTeX only warn."""
    fake(bindir, "curl", "exit 6\n")
    fake(bindir, "uv", "echo uv\n")  # uv present → install continues past it
    fake(bindir, "perl", "exit 0\n")
    fake(bindir, "node", "echo v20.0.0\n")  # too old: shadows any system Node, forcing the download
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path),
           "PF_TOOLS_HOME": str(tmp_path / "x" / "edinburgh-paper-factory" / "tools")}
    out = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert "Node.js was not installed" in out.stderr and "LaTeX was not installed" in out.stderr
    (bindir / "uv").unlink()
    out = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, env=env)
    assert out.returncode != 0 and "could not download uv" in out.stderr


def test_report_says_where_each_tool_comes_from_and_how_to_fix_it(tmp_path, monkeypatch):
    home = tmp_path / "tools"
    dirs = make_tools(home, latex_complete=False)
    (dirs["node"] / "node").write_text("#!/bin/sh\necho v22.23.5\n")
    (dirs["node"] / "node").chmod(0o755)
    monkeypatch.setenv("PF_TOOLS_HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    rows = {r["name"]: r for r in tools.report()}
    assert rows["Node.js 22.19+"]["ok"] and rows["Node.js 22.19+"]["source"] == "bundled"
    latex = rows["LaTeX (latexmk)"]
    assert not latex["ok"] and "paper-factory tools" in latex["fix"]
    assert not rows["git"]["ok"] and "git" in rows["git"]["fix"]
    assert set(rows) >= {"git", "Herdr", "Python environment", "Node.js 22.19+", "Gentle Shell",
                         "LaTeX (latexmk)", "PDF previews"}


def test_old_system_node_is_reported_as_not_ok(tmp_path, monkeypatch):
    sysbin = tmp_path / "sys"
    sysbin.mkdir()
    (sysbin / "node").write_text("#!/bin/sh\necho v20.1.0\n")
    (sysbin / "node").chmod(0o755)
    monkeypatch.setenv("PF_TOOLS_HOME", str(tmp_path / "none"))
    monkeypatch.setenv("PATH", str(sysbin))
    node = next(r for r in tools.report() if r["name"] == "Node.js 22.19+")
    assert not node["ok"] and "20.1.0" in node["detail"] and node["source"] == "your own"


def test_paper_factory_tools_status_only_reports(tmp_path, bindir):
    """`paper-factory tools --status` must pass --status through, not start an install."""
    calls = tmp_path / "downloads.log"
    fake(bindir, "curl", f'echo "$*" >> "{calls}"; exit 1\n')
    out = subprocess.run(["sh", str(ROOT / "bin" / "paper-factory"), "tools", "--status"], capture_output=True,
                         text=True, env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path),
                                         "PF_TOOLS_HOME": str(tmp_path / "t" / "edinburgh-paper-factory" / "tools")})
    assert out.returncode == 0, out.stderr
    assert out.stdout.count("missing") == 3 and not calls.exists()


def test_latex_package_list_has_what_the_venue_kits_load():
    """Seen missing on a clean Ubuntu: NeurIPS needs environ; ICLR eso-pic; CVPR silence; ACL lineno; Nature sttools."""
    text = SCRIPT.read_text()
    listed = set(re.search(r'TEX_PACKAGES="([^"]*)"', text, re.S).group(1).split())
    assert {"environ", "eso-pic", "silence", "lineno", "sttools"} <= listed


def test_changed_package_list_updates_an_existing_latex_without_redownloading(tmp_path, bindir):
    tools_home = tmp_path / "data" / "edinburgh-paper-factory" / "tools"
    tex = tools_home / f"tinytex-{tools.versions()['tinytex']}"
    (tex / "bin" / "x86_64-linux").mkdir(parents=True)
    log = tmp_path / "tlmgr.log"
    tlmgr = tex / "bin" / "x86_64-linux" / "tlmgr"
    tlmgr.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n')
    tlmgr.chmod(0o755)
    (tex / ".complete").write_text("units microtype\n")  # an install made with an older list
    calls = tmp_path / "downloads.log"
    fake(bindir, "curl", f'echo "$*" >> "{calls}"; exit 1\n')
    fake(bindir, "perl", "exit 0\n")
    out = lib(tmp_path, "ensure_latex", bindir)
    assert out.returncode == 0, out.stderr
    assert not calls.exists()  # no re-download
    assert "environ" in log.read_text()
    assert "environ" in (tex / ".complete").read_text()
    log.unlink()
    assert lib(tmp_path, "ensure_latex", bindir).returncode == 0
    assert not log.exists()  # same list: nothing to do


@pytest.mark.skipif(not Path("/usr/bin/bash").exists() and not Path("/bin/bash").exists(), reason="needs bash")
def test_tools_command_works_where_sh_is_bash(tmp_path):
    """macOS, Fedora, Arch: /bin/sh is bash, which keeps `VAR=x . file` exported after the call."""
    shbin = tmp_path / "shbin"
    shbin.mkdir()
    (shbin / "sh").symlink_to(shutil.which("bash"))
    env = {"PATH": f"{shbin}:/usr/bin:/bin", "HOME": str(tmp_path),
           "PF_TOOLS_HOME": str(tmp_path / "t" / "edinburgh-paper-factory" / "tools"), "PF_ROOT": str(ROOT)}
    out = subprocess.run([str(shbin / "sh"), str(ROOT / "bin" / "paper-factory"), "tools", "--status"],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.count("missing") == 3
    leak = subprocess.run([str(shbin / "sh"), "-c", f'. "{ROOT}/bin/tools-env.sh"; env'], capture_output=True,
                          text=True, env=env)
    assert "PF_TOOLS_LIB" not in leak.stdout


def test_failed_unpack_never_marks_latex_complete(tmp_path, bindir):
    """A failing tar (e.g. disk full) must not leave a half-unpacked TinyTeX that looks finished."""
    payload = tmp_path / "pkg"
    (payload / "TinyTeX" / "bin" / "x86_64-linux").mkdir(parents=True)
    archive = tmp_path / "tt.tar.xz"
    subprocess.run(["tar", "-cJf", str(archive), "-C", str(payload), "TinyTeX"], check=True)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    fake(bindir, "curl", f'while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done; cp "{archive}" "$out"\n')
    fake(bindir, "tar", f'{shutil.which("tar")} "$@"; echo "No space left on device" >&2; exit 2\n')
    fake(bindir, "perl", "exit 0\n")
    tools_dir = tmp_path / "data" / "edinburgh-paper-factory" / "tools"
    out = lib(tmp_path, f'source_for() {{ echo "https://x.example/tt.tar.xz {sha}"; }}; '
                        f'mkdir -p "$TOOLS"; (ensure_latex) || warn "LaTeX was not installed"', bindir)
    assert "LaTeX was not installed" in out.stderr, out.stderr
    tex = tools_dir / f"tinytex-{tools.versions()['tinytex']}"
    assert not (tex / ".complete").exists()


def test_failed_tex_packages_are_retried_next_time(tmp_path, bindir):
    tools_home = tmp_path / "data" / "edinburgh-paper-factory" / "tools"
    tex = tools_home / f"tinytex-{tools.versions()['tinytex']}"
    (tex / "bin" / "x86_64-linux").mkdir(parents=True)
    log = tmp_path / "tlmgr.log"
    tlmgr = tex / "bin" / "x86_64-linux" / "tlmgr"
    tlmgr.write_text(f'#!/bin/sh\necho run >> "{log}"\nexit 1\n')
    tlmgr.chmod(0o755)
    (tex / ".complete").write_text("old list\n")
    assert lib(tmp_path, "ensure_latex", bindir).returncode == 0
    assert (tex / ".complete").exists()  # LaTeX itself is usable
    assert lib(tmp_path, "ensure_latex", bindir).returncode == 0
    assert log.read_text().count("run") == 2  # the failed packages were tried again


def test_ui_start_installs_a_missing_desktop_layout_once_the_app_folder_exists(tmp_path):
    """The desktop app creates its folder on first launch, after the plugin build skipped the layout."""
    copy = tmp_path / "plugin"  # a plugin copy without .venv: `ui` stops right after the self-heal
    for item in ("bin", "herdr-app", "layouts", "install.sh"):
        src = ROOT / item
        (shutil.copytree if src.is_dir() else shutil.copy)(src, copy / item)
    app_home = tmp_path / "herdr-app"
    app_home.mkdir()
    out = subprocess.run(["sh", str(copy / "bin" / "paper-factory"), "ui"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "HERDR_APP_HOME": str(app_home),
                              "PF_TOOLS_HOME": str(tmp_path / "t" / "edinburgh-paper-factory" / "tools")}, timeout=60)
    assert "not installed yet" in out.stderr  # no venv in the copy, as intended
    assert (app_home / "layouts" / "paper-factory.json").exists()
    assert (app_home / "mods" / "paper-factory" / ".install.json").exists()
