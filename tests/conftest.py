import pytest


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path_factory, monkeypatch):
    """No test may touch the real gentle-shell home, herdr-app folder or plugin config."""
    root = tmp_path_factory.mktemp("isolated-home")
    monkeypatch.setenv("GENTLE_SHELL_AGENT_DIR", str(root / "gentle-shell-agent"))
    monkeypatch.setenv("HERDR_APP_HOME", str(root / "herdr-app"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root / "state"))
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(root / "plugin-config"))


@pytest.fixture(autouse=True)
def _no_real_gentle_shell(monkeypatch):
    """Tests never run the user's real gentle-shell; tests that need one install a fake."""
    from app import plugins
    monkeypatch.setattr(plugins, "is_connected", lambda cid: False)
