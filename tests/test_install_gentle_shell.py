"""bin/install-gentle-shell.sh: installs gentle-shell into the plugin folder, never globally."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "install-gentle-shell.sh"


def fake_tool(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


def run(tmp_path: Path, node_version: str, have_shell: bool = False):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    fake_tool(bindir, "node", f'echo "{node_version}"\n')
    # Fake npm: record args, then create the bundled gentle-shell that records its own calls.
    fake_tool(bindir, "npm", f'''echo "npm $*" >> "{log}"
prefix=""; while [ $# -gt 0 ]; do [ "$1" = --prefix ] && prefix=$2; shift; done
mkdir -p "$prefix/node_modules/.bin"
printf '#!/bin/sh\\necho "gentle-shell $*" >> "{log}"\\n' > "$prefix/node_modules/.bin/gentle-shell"
chmod +x "$prefix/node_modules/.bin/gentle-shell"
''')
    if have_shell:
        fake_tool(bindir, "gentle-shell", f'echo "global gentle-shell $*" >> "{log}"\n')
    root = tmp_path / "plugin"
    root.mkdir()
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    out = subprocess.run(["sh", str(SCRIPT), str(root)], capture_output=True, text=True, env=env)
    return out, (log.read_text() if log.exists() else ""), root


def test_installs_pinned_gentle_shell_into_plugin_folder_and_runs_setup(tmp_path):
    out, calls, root = run(tmp_path, "v22.19.0")
    assert out.returncode == 0, out.stderr
    npm = next(l for l in calls.splitlines() if l.startswith("npm "))
    assert f"--prefix {root}/.tools" in npm and " -g" not in npm
    assert "gentle-pi@" in npm and "@earendil-works/pi-coding-agent@" in npm
    assert "gentle-shell setup" in calls
    assert (root / ".tools" / "node_modules" / ".bin" / "gentle-shell").exists()


def test_existing_gentle_shell_is_left_alone(tmp_path):
    out, calls, _ = run(tmp_path, "v22.19.0", have_shell=True)
    assert out.returncode == 0
    assert "npm" not in calls and "setup" not in calls
    assert "already installed" in out.stdout


def test_old_node_warns_and_does_not_fail(tmp_path):
    out, calls, _ = run(tmp_path, "v20.11.0")
    assert out.returncode == 0
    assert "npm" not in calls
    assert "Node.js 22.19" in out.stderr
