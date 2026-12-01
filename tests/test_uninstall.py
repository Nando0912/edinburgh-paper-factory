"""`paper-factory uninstall`: remove what Paper Factory added, keep papers and (by default) keys."""
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class Home:
    def __init__(self, tmp_path: Path):
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        self.log = tmp_path / "calls.log"
        self.bin.mkdir()
        h = self.home
        self.config = h / ".config/herdr/plugins/config/edinburgh-paper-factory"
        self.app_home = h / ".config/herdr-app"
        self.mod = self.app_home / "mods/paper-factory"
        self.layout = self.app_home / "layouts/paper-factory.json"
        self.tools = h / ".local/share/edinburgh-paper-factory/tools"
        self.state = h / ".local/state/edinburgh-paper-factory"
        self.papers = h / "paper-factory"
        self.gentle = h / ".gentle-shell"
        for d in (self.config, self.mod, self.layout.parent, self.tools / "uv-0.13.10", self.state,
                  self.papers / "output", self.gentle):
            d.mkdir(parents=True, exist_ok=True)
        (self.config / ".env").write_text("ELM_API_KEY='k'\n")
        (self.mod / ".install.json").write_text(json.dumps({"root": str(ROOT)}))
        self.layout.write_text('{"id": "pf-launcher"}')
        (self.layout.parent / "paper-factory.svg").write_text("<svg/>")
        (self.layout.parent / "mine.json").write_text("{}")  # someone else's layout
        (self.papers / "output" / "final_paper.pdf").write_bytes(b"%PDF")
        self.fake("herdr", f'''echo "herdr $*" >> "{self.log}"
case "$1 $2" in
  "plugin config-dir") echo "{self.config}" ;;
  "plugin uninstall") echo "Uninstalled edinburgh-paper-factory." ;;
esac''')

    def fake(self, name: str, body: str) -> None:
        p = self.bin / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)

    def run(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "HERDR_APP_HOME": str(self.app_home)}
        return subprocess.run(["sh", str(ROOT / "bin" / "paper-factory"), "uninstall", *args], input=stdin,
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


def test_uninstall_removes_what_paper_factory_added_and_keeps_papers_and_keys(home):
    out = home.run("--yes")
    assert out.returncode == 0, out.stderr
    assert not home.mod.exists() and not home.layout.exists()
    assert not (home.layout.parent / "paper-factory.svg").exists()
    assert not home.tools.parent.exists() and not home.state.exists()
    assert (home.papers / "output" / "final_paper.pdf").exists()  # papers: never deleted
    assert (home.config / ".env").exists()  # keys: kept by default
    assert (home.layout.parent / "mine.json").exists() and home.gentle.exists()
    assert home.calls()[-1] == "herdr plugin uninstall edinburgh-paper-factory"  # the plugin goes last
    assert str(home.papers) in out.stdout and str(home.config) in out.stdout  # tells where they are


def test_all_also_removes_saved_keys_but_never_papers(home):
    out = home.run("--yes", "--all")
    assert out.returncode == 0, out.stderr
    assert not home.config.exists()
    assert (home.papers / "output" / "final_paper.pdf").exists()


def test_asks_for_confirmation_and_stops_unless_yes(home):
    out = home.run(stdin="no\n")
    assert out.returncode != 0
    assert home.mod.exists() and home.tools.exists()
    assert not any("uninstall" in c for c in home.calls())
    out = home.run(stdin="yes\n")
    assert out.returncode == 0, out.stderr
    assert not home.mod.exists()


def test_foreign_desktop_items_with_our_names_are_left_alone(home):
    (home.mod / ".install.json").unlink()  # not installed by Paper Factory
    home.layout.write_text('{"id": "someone-else"}')
    out = home.run("--yes")
    assert out.returncode == 0, out.stderr
    assert home.mod.exists() and home.layout.exists()
    assert "leaving it alone" in out.stdout


def test_running_ui_is_stopped_through_its_pid_file(home, tmp_path):
    ui = subprocess.Popen(["python3", "-c", "import time; time.sleep(60)", "-m streamlit run app/ui.py"])
    try:
        (home.state / "ui.pid").write_text(str(ui.pid))
        out = home.run("--yes")
        assert out.returncode == 0, out.stderr
        assert ui.wait(timeout=10) is not None
    finally:
        ui.kill()


def test_unrelated_process_with_a_reused_pid_is_not_killed(home):
    other = subprocess.Popen(["sleep", "60"])
    try:
        (home.state / "ui.pid").write_text(str(other.pid))
        assert home.run("--yes").returncode == 0
        assert other.poll() is None  # still running: its command line is not the Paper Factory UI
    finally:
        other.kill()


def test_app_that_ignores_the_stop_signal_is_forced_to_stop(home):
    ui = subprocess.Popen(["python3", "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                           "time.sleep(60)", "-m streamlit run app/ui.py"])
    try:
        import time
        time.sleep(0.3)
        (home.state / "ui.pid").write_text(str(ui.pid))
        assert home.run("--yes").returncode == 0
        assert ui.wait(timeout=15) is not None
    finally:
        ui.kill()


def herdr_copy(home: Home, layout: str) -> Path:
    """A copy of the plugin's scripts where Herdr installs it."""
    import shutil
    root = home.home / ".config/herdr/plugins" / layout
    (root / "bin").mkdir(parents=True)
    for name in ("paper-factory", "uninstall.sh", "install-tools.sh", "tools-env.sh"):
        shutil.copy(ROOT / "bin" / name, root / "bin" / name)
    (root / ".venv").mkdir()
    return root


@pytest.mark.parametrize("layout,top", [
    ("github-installations/edinburgh-paper-factory-95/2326-0/checkout", "github-installations/edinburgh-paper-factory-95"),
    ("github/edinburgh-paper-factory-95", "github/edinburgh-paper-factory-95"),
])
def test_folder_herdr_leaves_behind_is_removed_after_a_confirmed_uninstall(home, layout, top):
    """Herdr 0.9.5 `plugin uninstall` unregisters the plugin but leaves its folder (with a 1.1 GB venv)."""
    root = herdr_copy(home, layout)
    env = {"PATH": f"{home.bin}:/usr/bin:/bin", "HOME": str(home.home), "HERDR_APP_HOME": str(home.app_home)}
    out = subprocess.run(["sh", str(root / "bin" / "paper-factory"), "uninstall", "--yes"], capture_output=True,
                         text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert not (home.home / ".config/herdr/plugins" / top).exists()
    assert (home.papers / "output" / "final_paper.pdf").exists()


def test_folder_is_kept_when_herdr_still_lists_the_plugin(home):
    root = herdr_copy(home, "github/edinburgh-paper-factory-95")
    home.fake("herdr", f'''echo "herdr $*" >> "{home.log}"
case "$1 $2" in
  "plugin config-dir") echo "{home.config}" ;;
  "plugin uninstall") echo "error: busy" >&2; exit 1 ;;
  "plugin list") echo "1 plugin installed:"; echo "- edinburgh-paper-factory (Edinburgh Paper Factory) enabled" ;;
esac''')
    env = {"PATH": f"{home.bin}:/usr/bin:/bin", "HOME": str(home.home), "HERDR_APP_HOME": str(home.app_home)}
    subprocess.run(["sh", str(root / "bin" / "paper-factory"), "uninstall", "--yes"], capture_output=True,
                   text=True, env=env, timeout=60)
    assert root.exists()


def test_a_folder_outside_herdrs_plugins_is_never_deleted(home):
    """A copy the user cloned (like a development checkout) is not Herdr's to delete, nor ours."""
    out = home.run("--yes")
    assert out.returncode == 0
    assert ROOT.exists() and (ROOT / "bin" / "uninstall.sh").exists()


def test_folder_is_kept_when_herdr_cannot_confirm_the_plugin_is_gone(home):
    root = herdr_copy(home, "github/edinburgh-paper-factory-95")
    home.fake("herdr", f'''echo "herdr $*" >> "{home.log}"
case "$1 $2" in
  "plugin config-dir") echo "{home.config}" ;;
  "plugin uninstall") echo "Uninstalled." ;;
  "plugin list") exit 1 ;;
esac''')
    env = {"PATH": f"{home.bin}:/usr/bin:/bin", "HOME": str(home.home), "HERDR_APP_HOME": str(home.app_home)}
    subprocess.run(["sh", str(root / "bin" / "paper-factory"), "uninstall", "--yes"], capture_output=True, text=True,
                   env=env, timeout=60)
    assert root.exists()


@pytest.mark.parametrize("printed", ["/", "HOME", "HOME/", "warning: slow\nCONFIG", "error: x edinburgh-paper-factory"])
def test_odd_config_dir_answers_never_delete_the_wrong_folder(home, printed):
    printed = printed.replace("HOME", str(home.home)).replace("CONFIG", str(home.config))
    home.fake("herdr", f'''echo "herdr $*" >> "{home.log}"
case "$1 $2" in
  "plugin config-dir") printf '%s\\n' "{printed}" ;;
  "plugin uninstall") echo ok ;;
esac''')
    out = home.run("--yes", "--all")
    assert home.home.exists() and (home.papers / "output" / "final_paper.pdf").exists()
    if (home.config / ".env").exists():
        assert "Removed your saved keys" not in out.stdout


def test_app_config_override_is_honoured(home, tmp_path):
    custom = tmp_path / "custom" / "edinburgh-paper-factory"
    custom.mkdir(parents=True)
    (custom / ".env").write_text("x")
    env = {"PATH": f"{home.bin}:/usr/bin:/bin", "HOME": str(home.home), "HERDR_APP_HOME": str(home.app_home),
           "HERDR_PLUGIN_CONFIG_DIR": str(custom)}
    out = subprocess.run(["sh", str(ROOT / "bin" / "paper-factory"), "uninstall", "--yes", "--all"],
                         capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert not custom.exists() and (home.config / ".env").exists()


def test_custom_tools_folder_does_not_abort_or_remove_foreign_parents(home, tmp_path):
    parent = tmp_path / "emptyparent"
    parent.mkdir()
    env = {"PATH": f"{home.bin}:/usr/bin:/bin", "HOME": str(home.home), "HERDR_APP_HOME": str(home.app_home),
           "PF_TOOLS_HOME": str(parent / "tools")}
    (parent / "tools").mkdir()
    out = subprocess.run(["sh", str(ROOT / "bin" / "paper-factory"), "uninstall", "--yes"], capture_output=True,
                         text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert parent.exists()
    assert any("plugin uninstall" in c for c in home.calls())  # it still finished
