import sys
import types as pytypes
from dataclasses import dataclass

import pytest

from app import elm_shim


@dataclass
class Blob:
    data: bytes
    mime_type: str


@dataclass
class Part:
    text: str | None = None
    inline_data: Blob | None = None


class FakeChat:
    def __init__(self, reply: str = '{"ok": true}') -> None:
        self.reply = reply
        self.calls: list[dict] = []

    def __call__(self, model: str, messages: list[dict]) -> str:
        self.calls.append({"model": model, "messages": messages})
        return self.reply


def test_contents_become_openai_messages_with_system_and_images():
    msgs = elm_shim.to_messages(
        ["plain", Part(text="part text"), Part(inline_data=Blob(b"PNG", "image/png"))],
        {"system_instruction": "be strict", "temperature": 0.2},
    )
    assert msgs[0] == {"role": "system", "content": "be strict"}
    content = msgs[1]["content"]
    assert content[0] == {"type": "text", "text": "plain"}
    assert content[1] == {"type": "text", "text": "part text"}
    assert content[2]["image_url"]["url"].startswith("data:image/png;base64,")


def test_patched_call_routes_to_elm_and_parses(monkeypatch):
    chat = FakeChat('{"answer": 42}')
    shim = elm_shim.ElmShim({"ELM_MODEL": "claude-sonnet"}, chat=chat, sleep=lambda s: None)
    out = shim.call_contents(contents=[Part(text="q")], model_name="gemini-3-flash-preview",
                             result_parsing_func=lambda raw: {"parsed": raw})
    assert out == {"raw_response": '{"answer": 42}', "parsed_response": {"parsed": '{"answer": 42}'}}
    assert chat.calls[0]["model"] == "claude-sonnet"


def test_gemini_model_names_map_to_elm_but_elm_names_pass_through():
    shim = elm_shim.ElmShim({"ELM_MODEL": "gpt-4o"}, chat=FakeChat(), sleep=lambda s: None)
    assert shim.model_for("gemini-3.1-pro-preview") == "gpt-4o"
    assert shim.model_for("o3-mini") == "o3-mini"


def test_retries_then_raises(monkeypatch):
    calls = {"n": 0}

    def failing(model, messages):
        calls["n"] += 1
        raise RuntimeError("503")

    shim = elm_shim.ElmShim({"ELM_MODEL": "gpt-4o"}, chat=failing, sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        shim.call_contents(contents=["q"], model_name="m", max_retries=3)
    assert calls["n"] == 3


def test_grounded_search_uses_native_gemini_only_when_key_present():
    native = []

    def original(**kwargs):
        native.append(kwargs)
        return {"raw_response": "native", "parsed_response": "native"}

    chat = FakeChat("elm")
    configs = {"tools": ["google_search"]}
    with_key = elm_shim.ElmShim({"ELM_MODEL": "gpt-4o", "GEMINI_API_KEY": "g"}, chat=chat,
                                original_contents=original, sleep=lambda s: None)
    assert with_key.call_contents(contents=["q"], model_name="gemini-3-flash-preview",
                                  generation_configs=configs)["raw_response"] == "native"
    without = elm_shim.ElmShim({"ELM_MODEL": "gpt-4o"}, chat=chat, original_contents=original,
                               sleep=lambda s: None)
    assert without.call_contents(contents=["q"], model_name="gemini-3-flash-preview",
                                 generation_configs=configs, result_parsing_func=lambda r: r)["raw_response"] == "elm"


def test_image_generation_without_gemini_raises_clear_error():
    shim = elm_shim.ElmShim({"ELM_MODEL": "gpt-4o"}, chat=FakeChat(), sleep=lambda s: None)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        shim.generate_image(model_name="img", prompt="diagram")


def test_install_rebinds_imported_names_in_loaded_modules(monkeypatch):
    def original_contents(**kwargs):
        return "original"

    gem = pytypes.ModuleType("utils.gemini_utils")
    gem.call_gemini_with_contents = original_contents
    gem.generate_image_with_gemini = lambda **k: "img"
    agent = pytypes.ModuleType("methods.agents.outline_agent")
    agent.call_gemini_with_contents = original_contents
    monkeypatch.setitem(sys.modules, "utils.gemini_utils", gem)
    monkeypatch.setitem(sys.modules, "methods.agents.outline_agent", agent)
    monkeypatch.setattr(elm_shim, "_import_targets", lambda: None)

    shim = elm_shim.install({"ELM_MODEL": "gpt-4o"}, chat=FakeChat("elm"))
    assert agent.call_gemini_with_contents is not original_contents
    assert agent.call_gemini_with_contents(contents=["q"], model_name="x",
                                           result_parsing_func=lambda r: r)["raw_response"] == "elm"
    assert shim.original_contents is original_contents
