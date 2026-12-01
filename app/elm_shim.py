"""Route paper-orchestra's direct Gemini calls through the ELM API.

paper-orchestra (pinned commit) calls ``utils.gemini_utils.call_gemini_with_contents`` directly
from the Outline, Literature Review and Content Refinement agents and from the plotting
utilities; only some calls go through its gpt/o1/o3 OpenAI router. :func:`install` rebinds
those functions, wherever they were imported, to an adapter that converts Gemini ``contents``
(text and inline image parts) into OpenAI-compatible chat messages sent to ELM.

Exceptions, which keep the native Gemini path:

* calls that request Gemini tools (Google Search grounding in literature discovery) when
  ``GEMINI_API_KEY`` is set; without a key the tools are dropped and ELM answers from its own
  knowledge, and Semantic Scholar verification still filters the candidates;
* image generation (diagrams), which needs ``GEMINI_API_KEY``; data plots are matplotlib code
  written by the text model, so they run on ELM.
"""

from __future__ import annotations

import base64
import importlib
import sys
import time
from collections.abc import Callable
from typing import Any

ChatFn = Callable[[str, list[dict]], str]

GEMINI_MODULE = "utils.gemini_utils"
TARGET_MODULES = (
    "utils.gemini_utils",
    "utils.llm_backend_utils",
    "utils.paper_banana_utils",
    "methods.agents.outline_agent",
    "methods.agents.literature_review_agent",
    "methods.agents.section_writing_agent",
    "methods.agents.plotting_agent",
    "methods.agents.content_refinement_agent",
)


def _parts(contents: Any) -> list[Any]:
    if contents is None:
        return []
    if isinstance(contents, (list, tuple)):
        out: list[Any] = []
        for item in contents:
            out.extend(_parts(item))
        return out
    if getattr(contents, "parts", None) is not None:
        return _parts(contents.parts)
    return [contents]


def to_messages(contents: Any, generation_configs: dict | None) -> list[dict]:
    """Gemini ``contents`` (+ ``system_instruction``) -> OpenAI chat messages."""
    content: list[dict] = []
    for part in _parts(contents):
        if isinstance(part, str):
            content.append({"type": "text", "text": part})
        elif getattr(part, "text", None):
            content.append({"type": "text", "text": part.text})
        elif (blob := getattr(part, "inline_data", None)) is not None and getattr(blob, "data", None):
            url = f"data:{blob.mime_type or 'image/png'};base64,{base64.b64encode(blob.data).decode()}"
            content.append({"type": "image_url", "image_url": {"url": url}})
    messages: list[dict] = []
    system = (generation_configs or {}).get("system_instruction")
    if system:
        messages.append({"role": "system", "content": str(system)})
    if all(c["type"] == "text" for c in content):
        messages.append({"role": "user", "content": "\n\n".join(c["text"] for c in content)})
    else:
        messages.append({"role": "user", "content": content})
    return messages


def openai_chat(values: dict[str, str]) -> ChatFn:
    from openai import OpenAI

    client = OpenAI(api_key=values.get("ELM_API_KEY"), base_url=(values.get("ELM_BASE_URL") or "").rstrip("/"),
                    timeout=600)

    def chat(model: str, messages: list[dict]) -> str:
        resp = client.chat.completions.create(model=model, messages=messages)
        text = resp.choices[0].message.content if resp.choices else None
        if not text:
            raise ValueError("Empty response from ELM")
        return text

    return chat


class ElmShim:
    def __init__(self, values: dict[str, str], *, chat: ChatFn | None = None,
                 original_contents: Callable | None = None, original_image: Callable | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.values = values
        self.default_model = values.get("ELM_MODEL") or "gpt-4o"
        self.chat = chat or openai_chat(values)
        self.original_contents = original_contents
        self.original_image = original_image
        self.sleep = sleep

    def model_for(self, model_name: str) -> str:
        """Agents' hard-coded Gemini model names become the chosen ELM model."""
        return self.default_model if model_name.lower().startswith("gemini") else model_name

    def call_contents(self, contents: Any = None, model_name: str = "", max_retries: int = 5,
                      base_interval_sec: int = 5, result_parsing_func: Callable | None = None,
                      generation_configs: dict | None = None, check_parsed_response_not_none: bool = True,
                      **_: Any) -> dict:
        configs = dict(generation_configs or {})
        if configs.get("tools") and self.values.get("GEMINI_API_KEY") and self.original_contents:
            return self.original_contents(
                contents=contents, model_name=model_name, max_retries=max_retries,
                base_interval_sec=base_interval_sec, generation_configs=generation_configs,
                check_parsed_response_not_none=check_parsed_response_not_none,
                **({"result_parsing_func": result_parsing_func} if result_parsing_func else {}))
        messages = to_messages(contents, configs)
        model = self.model_for(model_name)
        parse = result_parsing_func or _default_parser()
        for attempt in range(max_retries):
            try:
                raw = self.chat(model, messages)
                parsed = parse(raw)
                if check_parsed_response_not_none and parsed is None:
                    raise ValueError(f"Could not parse ELM response: {raw[:300]}")
                return {"raw_response": raw, "parsed_response": parsed}
            except Exception as exc:  # mirror paper-orchestra's retry-everything policy
                print(f"Warning: ELM call failed on attempt {attempt + 1}/{max_retries}: {exc}", flush=True)
                if attempt + 1 == max_retries:
                    raise
                self.sleep(base_interval_sec * (2 ** attempt))
        raise RuntimeError("unreachable")

    def call_text(self, prompt: str, model_name: str, **kwargs: Any) -> dict:
        return self.call_contents(contents=[prompt], model_name=model_name, **kwargs)

    def call_images(self, prompt: str, images: list[str], model_name: str, **kwargs: Any) -> dict:
        parts: list[Any] = [prompt]
        for path in images:
            with open(path, "rb") as fh:
                parts.append(_Part(inline_data=_Blob(fh.read(), "image/png")))
        return self.call_contents(contents=parts, model_name=model_name, **kwargs)

    def generate_image(self, *args: Any, **kwargs: Any) -> Any:
        if self.values.get("GEMINI_API_KEY") and self.original_image:
            return self.original_image(*args, **kwargs)
        raise RuntimeError("Diagram figures need GEMINI_API_KEY (Gemini image model); "
                           "data plots still run on ELM. Configure FigureLabs for diagrams instead.")


class _Blob:
    def __init__(self, data: bytes, mime_type: str) -> None:
        self.data, self.mime_type = data, mime_type


class _Part:
    def __init__(self, inline_data: _Blob) -> None:
        self.text, self.inline_data = None, inline_data


def _default_parser() -> Callable:
    module = sys.modules.get(GEMINI_MODULE)
    return getattr(module, "parse_gemini_json_results", lambda raw: raw)


def _import_targets() -> None:
    for name in TARGET_MODULES:
        importlib.import_module(name)


def install(values: dict[str, str], *, chat: ChatFn | None = None) -> ElmShim:
    """Import paper-orchestra's modules and rebind their Gemini calls to ELM."""
    _import_targets()
    gem = sys.modules[GEMINI_MODULE]
    originals = {
        "call_gemini_with_contents": gem.call_gemini_with_contents,
        "call_gemini_with_text_prompt": getattr(gem, "call_gemini_with_text_prompt", None),
        "call_gemini_with_images": getattr(gem, "call_gemini_with_images", None),
        "generate_image_with_gemini": getattr(gem, "generate_image_with_gemini", None),
    }
    shim = ElmShim(values, chat=chat, original_contents=originals["call_gemini_with_contents"],
                   original_image=originals["generate_image_with_gemini"])
    replacements = {
        originals["call_gemini_with_contents"]: shim.call_contents,
        originals["call_gemini_with_text_prompt"]: shim.call_text,
        originals["call_gemini_with_images"]: shim.call_images,
        originals["generate_image_with_gemini"]: shim.generate_image,
    }
    replacements.pop(None, None)
    for name in TARGET_MODULES:
        module = sys.modules.get(name)
        if module is None:
            continue
        for attr, value in list(vars(module).items()):
            if callable(value) and value in replacements:
                setattr(module, attr, replacements[value])
    return shim
