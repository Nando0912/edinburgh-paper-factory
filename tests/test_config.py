import os
import stat
from pathlib import Path

from app import config


def test_config_dir_prefers_herdr_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HERDR_PLUGIN_CONFIG_DIR", str(tmp_path / "cfg"))
    assert config.config_dir() == tmp_path / "cfg"
    assert (tmp_path / "cfg").is_dir()


def test_config_dir_falls_back_to_xdg_when_herdr_missing(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("HERDR_PLUGIN_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "_herdr_config_dir", lambda: None)
    assert config.config_dir() == tmp_path / "edinburgh-paper-factory"


def test_env_round_trip_is_private_and_preserves_unknown_keys(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("# comment\nCUSTOM=keep\nELM_API_KEY=old\n")
    config.save_env({"ELM_API_KEY": "sk-new value", "MIRO_BOARD_ID": ""}, env)
    values = config.load_env(env)
    assert values["ELM_API_KEY"] == "sk-new value"
    assert values["CUSTOM"] == "keep"
    assert "MIRO_BOARD_ID" not in values
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600


def test_needs_setup_when_elm_key_missing(tmp_path: Path):
    env = tmp_path / ".env"
    assert config.needs_setup(env)
    config.save_env({"ELM_API_KEY": "k"}, env)
    assert not config.needs_setup(env)


def test_paper_orchestra_env_routes_openai_sdk_to_elm():
    env = config.paper_orchestra_env(
        {"ELM_API_KEY": "k", "ELM_BASE_URL": "https://elm.example/v1", "SEMANTIC_SCHOLAR_API_KEY": "s"}
    )
    assert env["OPENAI_API_KEY"] == "k"
    assert env["OPENAI_BASE_URL"] == "https://elm.example/v1"
    assert env["SEMANTIC_SCHOLAR_API_KEY"] == "s"
