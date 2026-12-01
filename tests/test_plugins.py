"""app/plugins.py drives gentle-shell's MCP commands; a fake gentle-shell records every call."""
import json
from pathlib import Path

import pytest

from app import llm, plugins

FAKE = r'''#!/bin/sh
echo "$*" >> "{log}"
[ "$1" = -- ] && shift
case "$1 $2" in
  "mcp list") cat "{state}"; exit 0 ;;
  "mcp add") exit 0 ;;
  "mcp remove") exit 0 ;;
  "mcp logout") exit 0 ;;
  "mcp login") echo "Sign in to MCP server \"$3\" in your browser:"; echo "https://auth.example/authorize?x=1"; sleep 30 ;;
esac
# print mode: echo the attached prompt file so tests can read it
for a in "$@"; do case "$a" in @*) cat "${{a#@}}" >> "{log}.prompt" ;; esac; done
echo "Board ready: https://miro.com/app/board/abc=/"
'''


@pytest.fixture
def fake_shell(tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    state = tmp_path / "list.json"
    state.write_text(json.dumps({"servers": [], "errors": []}))
    exe = tmp_path / "gentle-shell"
    exe.write_text(FAKE.format(log=log, state=state))
    exe.chmod(0o755)
    monkeypatch.setattr(llm, "gentle_shell_exe", lambda: str(exe))
    monkeypatch.setattr(plugins, "STATE_DIR", lambda: tmp_path / "cfg")

    class Shell:
        def __init__(self):
            self.log, self.state = log, state

        def calls(self) -> list[str]:
            return log.read_text().splitlines() if log.exists() else []

        def servers(self, *entries):
            state.write_text(json.dumps({"servers": list(entries), "errors": []}))

    return Shell()


CATALOG = [plugins.Connector(id="miro", name="Miro", url="https://mcp.miro.com/", purpose="flowcharts",
                             signup_url="https://miro.com/signup/")]


def test_catalog_ships_miro_and_figurelabs():
    ids = {c.id: c for c in plugins.load_catalog()}
    assert ids["miro"].url == "https://mcp.miro.com/"
    assert ids["figurelabs"].url == "https://mcp.figurelabs.ai/mcp"
    assert all(c.url.startswith("https://") and c.purpose for c in ids.values())


def test_status_without_gentle_shell_is_unavailable(monkeypatch):
    monkeypatch.setattr(llm, "gentle_shell_exe", lambda: None)
    assert plugins.status(CATALOG) == {"miro": "unavailable"}


def test_status_maps_gentle_shell_states(fake_shell):
    assert plugins.status(CATALOG) == {"miro": "not-added"}
    fake_shell.servers({"name": "miro", "transport": "https://mcp.miro.com/", "state": "needs-auth"})
    assert plugins.status(CATALOG) == {"miro": "needs-auth"}
    fake_shell.servers({"name": "miro", "transport": "https://mcp.miro.com/", "state": "connected"})
    assert plugins.status(CATALOG) == {"miro": "connected"}


def test_same_name_with_other_url_is_a_conflict_and_never_touched(fake_shell):
    fake_shell.servers({"name": "miro", "transport": "https://my-own-miro.example/", "state": "connected"})
    assert plugins.status(CATALOG) == {"miro": "conflict"}
    with pytest.raises(plugins.PluginError, match="already has"):
        plugins.connect(CATALOG[0], wait=0)
    assert not any(c.startswith("-- mcp add") or c.startswith("-- mcp login") for c in fake_shell.calls())


def test_connect_adds_with_direct_exposure_then_starts_browser_login(fake_shell):
    url = plugins.connect(CATALOG[0], wait=5)
    assert url == "https://auth.example/authorize?x=1"
    calls = fake_shell.calls()
    add = next(c for c in calls if c.startswith("-- mcp add"))
    assert add == "-- mcp add miro --url https://mcp.miro.com/ --exposure direct"
    assert any(c.startswith("-- mcp login miro") for c in calls)
    assert "miro" in plugins._added()
    plugins.cancel_login("miro")


def test_connect_skips_add_when_already_registered(fake_shell):
    fake_shell.servers({"name": "miro", "transport": "https://mcp.miro.com/", "state": "needs-auth"})
    plugins.connect(CATALOG[0], wait=5)
    assert not any(c.startswith("-- mcp add") for c in fake_shell.calls())
    assert "miro" not in plugins._added()
    plugins.cancel_login("miro")


def test_disconnect_removes_only_what_the_app_added(fake_shell):
    fake_shell.servers({"name": "miro", "transport": "https://mcp.miro.com/", "state": "connected"})
    plugins.disconnect(CATALOG[0])
    calls = fake_shell.calls()
    assert "-- mcp logout miro" in calls and "-- mcp remove miro" not in calls

    fake_shell.servers()  # the student removed it; Connect now adds it as the app's own
    plugins.connect(CATALOG[0], wait=0)
    plugins.cancel_login("miro")
    plugins.disconnect(CATALOG[0])
    assert "-- mcp remove miro" in fake_shell.calls()
    assert "miro" not in plugins._added()


def test_run_task_allows_only_that_connectors_tools(fake_shell):
    values = {"ELM_API_KEY": "k", "ELM_BASE_URL": "https://elm.example/v1", "ELM_MODEL": "m1"}
    reply = plugins.run_task("miro", "Draw nodes A -> B", values)
    assert "https://miro.com/app/board/abc=/" in reply
    call = next(c for c in fake_shell.calls() if " -p " in f" {c} ")
    assert "--tools mcp__miro__*" in call and "--no-tools" in call
    assert "--no-mcp" not in call and "--no-extensions" not in call and "--provider elm" in call and "--model m1" in call
    assert "Draw nodes A -> B" in Path(str(fake_shell.log) + ".prompt").read_text()
    assert "Draw nodes" not in call


def test_first_url_finds_board_links():
    assert plugins.first_url("Done: https://miro.com/app/board/x=/.", "miro.com") == "https://miro.com/app/board/x=/"
    assert plugins.first_url("no link here", "miro.com") is None
