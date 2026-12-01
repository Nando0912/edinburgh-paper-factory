"""get.sh: the one-line installer. A fake computer records every command it would run."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GET = ROOT / "get.sh"
BASICS = ["sed", "awk", "chmod", "touch", "cp", "grep", "nohup", "sleep", "sort", "head", "tail", "find", "dirname", "id", "cat", "mkdir", "env", "sh", "tr", "printf"]


class Computer:
    def __init__(self, tmp_path: Path, os_name: str = "Linux"):
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        self.log = tmp_path / "calls.log"
        self.home.mkdir()
        self.bin.mkdir()
        for tool in BASICS:
            real = shutil.which(tool)
            if real:
                (self.bin / tool).symlink_to(real)
        self.tool("uname", f'[ "$1" = -s ] && echo {os_name} || echo x86_64')
        self.tool("sudo", f'echo "sudo $*" >> "{self.log}"; "$@"')
        # Plugin layout Herdr creates, so get.sh can find the built plugin.
        plugin = self.home / ".config/herdr/plugins/github/edinburgh-paper-factory-abc"
        self.plugin = plugin
        self.tool("herdr", f'''echo "herdr $*" >> "{self.log}"
case "$1" in
  --version) echo "herdr ${{HERDR_VERSION:-0.9.3}}" ;;
  plugin) mkdir -p "{plugin}/.venv/bin" && touch "{plugin}/herdr-plugin.toml" && touch "{plugin}/.venv/bin/python" && chmod +x "{plugin}/.venv/bin/python"
          echo "Installed edinburgh-paper-factory from Nando0912/edinburgh-paper-factory."
          echo "Config: {self.home}/.config/herdr/plugins/config/edinburgh-paper-factory" ;;
esac''')

    def tool(self, name: str, body: str) -> None:
        p = self.bin / name
        if p.exists() or p.is_symlink():
            p.unlink()
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)

    def present(self, *names: str) -> None:
        for n in names:
            self.tool(n, f'echo "{n} $*" >> "{self.log}"')

    def run(self, **env) -> subprocess.CompletedProcess:
        e = {"PATH": str(self.bin), "HOME": str(self.home), "PF_SKIP_DESKTOP": "1", **env}
        return subprocess.run([str(self.bin / "sh"), str(GET)], capture_output=True, text=True, env=e,
                              stdin=subprocess.DEVNULL, timeout=60)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


def test_release_tag_matches_the_plugin_version():
    version = re.search(r'^version = "([^"]+)"', (ROOT / "herdr-plugin.toml").read_text(), re.M).group(1)
    release = re.search(r"^RELEASE=(\S+)$", GET.read_text(), re.M).group(1)
    assert release == f"v{version}"
    for doc in (GET, ROOT / "README.md", ROOT / "app" / "ui.py"):  # every documented one-liner
        text = doc.read_text()
        assert f"/{release}/get.sh" in text, doc
        assert not re.search(r"/v\d+\.\d+\.\d+/get\.sh", text.replace(f"/{release}/get.sh", "")), doc


def test_everything_present_only_installs_the_plugin_at_the_release(tmp_path):
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    out = pc.run()
    assert out.returncode == 0, out.stderr
    calls = pc.calls()
    assert not any(c.startswith(("sudo", "apt-get", "curl")) for c in calls)
    install = next(c for c in calls if c.startswith("herdr plugin install"))
    assert install == "herdr plugin install Nando0912/edinburgh-paper-factory --ref v0.2.0 --yes"
    assert "bin/paper-factory\" ui --open" in out.stdout
    assert "bin/paper-factory\" uninstall" in out.stdout


def test_linux_missing_git_installs_basics_with_apt_noninteractively(tmp_path):
    pc = Computer(tmp_path)
    pc.present("perl")
    pc.tool("apt-get", f'''echo "apt-get $*" >> "{pc.log}"
for t in git curl xz; do printf '#!/bin/sh\\necho "$0 $*" >> "{pc.log}"\\n' > "{pc.bin}/$t"; chmod +x "{pc.bin}/$t"; done''')
    out = pc.run()
    assert out.returncode == 0, out.stderr
    calls = pc.calls()
    assert "sudo apt-get update -qq" in calls
    apt = next(c for c in calls if "apt-get install" in c)
    assert "-y" in apt.split() and all(p in apt for p in ("git", "curl", "xz-utils", "perl", "ca-certificates"))


def test_no_known_package_manager_explains_what_to_install(tmp_path):
    pc = Computer(tmp_path)
    pc.present("curl", "xz", "perl")
    out = pc.run()
    assert out.returncode != 0
    assert "Please install these with your package manager" in out.stderr and "git" in out.stderr


def test_too_old_herdr_stops_with_the_update_command(tmp_path):
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    out = pc.run(HERDR_VERSION="0.9.1")
    assert out.returncode != 0
    assert "too old" in out.stderr and "update" in out.stderr
    assert not any("plugin install" in c for c in pc.calls())


def test_missing_herdr_uses_the_official_installer(tmp_path):
    pc = Computer(tmp_path)
    pc.present("git", "xz", "perl")
    source = tmp_path / "herdr.src"
    (pc.bin / "herdr").rename(source)
    # The "official installer" puts herdr into ~/.local/bin, as the real one does.
    local = pc.home / ".local" / "bin"
    installer = f'mkdir -p "{local}" && cp "{source}" "{local}/herdr" && chmod +x "{local}/herdr"'
    pc.tool("curl", f'echo "curl $*" >> "{pc.log}"\ncat <<\'EOF\'\n{installer}\nEOF')
    out = pc.run()
    assert out.returncode == 0, out.stderr
    assert any(c == "curl -fsSL https://herdr.dev/install.sh" for c in pc.calls())
    assert any(c.startswith("herdr plugin install") for c in pc.calls())


def test_mac_without_command_line_tools_opens_apples_installer_and_stops(tmp_path):
    pc = Computer(tmp_path, os_name="Darwin")
    pc.present("git", "curl", "xz", "perl")
    pc.tool("xcode-select", f'echo "xcode-select $*" >> "{pc.log}"; [ "$1" = -p ] && exit 2; exit 0')
    out = pc.run()
    assert out.returncode != 0
    assert "xcode-select --install" in pc.calls()
    assert "run this command again" in out.stderr
    assert not any("plugin install" in c for c in pc.calls())


def test_unbuilt_plugin_is_set_up_visibly(tmp_path):
    """Herdr hides the build: when the venv is missing afterwards, get.sh runs install.sh itself."""
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    marker = tmp_path / "ran-install"
    plugin = pc.plugin
    pc.tool("herdr", f'''echo "herdr $*" >> "{pc.log}"
case "$1" in
  --version) echo "herdr 0.9.3" ;;
  plugin) mkdir -p "{plugin}" && touch "{plugin}/herdr-plugin.toml" && echo 'touch "{marker}"' > "{plugin}/install.sh"
          echo "Config: {pc.home}/.config/herdr/plugins/config/edinburgh-paper-factory" ;;
esac''')
    out = pc.run()
    assert out.returncode == 0, out.stderr
    assert marker.exists() and "Finishing the setup" in out.stdout


def test_script_reads_nothing_from_stdin_when_piped(tmp_path):
    """`curl ... | sh` feeds the script through stdin: commands must not swallow it."""
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    e = {"PATH": str(pc.bin), "HOME": str(pc.home), "PF_SKIP_DESKTOP": "1"}
    out = subprocess.run([str(pc.bin / "sh")], input=GET.read_text(), capture_output=True, text=True, env=e,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    assert "Done." in out.stdout


def test_failed_sudo_stops_with_a_clear_message(tmp_path):
    pc = Computer(tmp_path)
    pc.present("perl", "xz")
    pc.tool("sudo", f'echo "sudo $*" >> "{pc.log}"; echo "sudo: a password is required" >&2; exit 1')
    pc.tool("apt-get", f'echo "apt-get $*" >> "{pc.log}"')
    out = pc.run()
    assert out.returncode != 0
    assert "Could not install" in out.stderr and "sudo" in out.stderr
    assert "still missing" not in out.stderr
    assert sum(c.startswith("sudo") for c in pc.calls()) == 1  # stops at the first failure


def test_herdr_095_layout_is_found_through_plugin_list(tmp_path):
    """Herdr 0.9.5 keeps plugins in github-installations/<id>/<n>/checkout; `plugin list --json` names it."""
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    root = pc.home / ".config/herdr/plugins/github-installations/edinburgh-paper-factory-95/2326-0/checkout"
    dev_copy = pc.home / "Documents/edinburgh-paper-factory"  # a second, unrelated copy must not win
    pc.tool("herdr", f'''echo "herdr $*" >> "{pc.log}"
case "$1 $2" in
  "--version "*) echo "herdr 0.9.5" ;;
  "plugin list") printf '{{"result":{{"plugins":[{{"id":"edinburgh-paper-factory","plugin_root":"{root}"}}]}}}}' ;;
  "plugin install") mkdir -p "{root}/.venv/bin" "{dev_copy}" && touch "{root}/herdr-plugin.toml" "{dev_copy}/herdr-plugin.toml"
          touch "{root}/.venv/bin/python" && chmod +x "{root}/.venv/bin/python"
          echo "Config: {pc.home}/.config/herdr/plugins/config/edinburgh-paper-factory" ;;
esac''')
    out = pc.run()
    assert out.returncode == 0, out.stderr
    assert f'sh "{root}/bin/paper-factory" ui --open' in out.stdout
    assert "herdr plugin list --plugin edinburgh-paper-factory --json" in pc.calls()

def _desktop_computer(tmp_path):
    """Desktop app installed but never opened: ~/.config/herdr-app does not exist yet."""
    pc = Computer(tmp_path)
    pc.present("git", "curl", "xz", "perl")
    app_home = pc.home / ".config/herdr-app"
    local = pc.home / ".local/bin"
    local.mkdir(parents=True)
    app = local / "herdr-app"
    # Opening the app creates its folder (as the real first launch does).
    app.write_text(f'#!/bin/sh\necho "herdr-app $*" >> "{pc.log}"\nmkdir -p "{app_home}" && touch "{app_home}/installed.json"\n')
    app.chmod(0o755)
    (pc.plugin / "bin").mkdir(parents=True, exist_ok=True)
    (pc.plugin / "bin" / "paper-factory").write_text(f'echo "paper-factory $*" >> "{pc.log}"\n')
    return pc


def test_desktop_app_is_opened_once_then_the_layout_installed(tmp_path):
    pc = _desktop_computer(tmp_path)
    out = pc.run(PF_SKIP_DESKTOP="", WAYLAND_DISPLAY="wayland-1")
    assert out.returncode == 0, out.stderr
    calls = pc.calls()
    assert any(c.startswith("herdr-app") for c in calls)
    assert "paper-factory desktop" in calls
    assert calls.index("paper-factory desktop") > next(i for i, c in enumerate(calls) if c.startswith("herdr-app"))


def test_without_a_screen_it_explains_how_to_add_the_layout_later(tmp_path):
    pc = _desktop_computer(tmp_path)
    out = pc.run(PF_SKIP_DESKTOP="")
    assert out.returncode == 0, out.stderr
    assert not any(c.startswith("herdr-app") for c in pc.calls())
    assert "paper-factory\" desktop" in out.stdout
