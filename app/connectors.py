"""Validation checks behind the Connectors tab's Test buttons. Each returns (ok, message)."""

from __future__ import annotations

import os
import subprocess

import httpx

from app.hooks import HookError, validate_git_url
from app.llm import ElmClient, LLMError

Result = tuple[bool, str]


def _get(url: str, client: httpx.Client | None, **kwargs) -> httpx.Response:
    return (client or httpx.Client(timeout=20, follow_redirects=True)).get(url, **kwargs)


def check_elm(values: dict[str, str]) -> tuple[bool, str, list[str]]:
    """Lists the chat models the ELM key can use."""
    try:
        models = ElmClient(values, backend="openai").list_models()
    except LLMError as exc:
        return False, str(exc), []
    if not models:
        return False, "Connected, but the key lists no models.", []
    return True, f"Connected: {len(models)} models available.", models


def check_semantic_scholar(key: str, client: httpx.Client | None = None) -> Result:
    try:
        resp = _get("https://api.semanticscholar.org/graph/v1/paper/search", client,
                    params={"query": "transformer", "limit": 1}, headers={"x-api-key": key})
    except httpx.HTTPError as exc:
        return False, f"Unreachable: {exc}"
    if resp.status_code == 403:
        return False, "Semantic Scholar rejected the key (403)."
    return resp.status_code < 400, f"HTTP {resp.status_code}"


def check_openalex(key: str, client: httpx.Client | None = None) -> Result:
    try:
        resp = _get("https://api.openalex.org/works", client,
                    params={"search": "transformer", "per_page": 1, "api_key": key})
    except httpx.HTTPError as exc:
        return False, f"Unreachable: {exc}"
    if resp.status_code in (401, 403):
        return False, "OpenAlex rejected the key."
    return resp.status_code < 400, f"HTTP {resp.status_code}"


def check_miro(token: str, board_id: str, client: httpx.Client | None = None) -> Result:
    try:
        resp = _get(f"https://api.miro.com/v2/boards/{board_id}", client,
                    headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        return False, f"Unreachable: {exc}"
    if resp.status_code == 401:
        return False, "Invalid token (401)."
    if resp.status_code == 404:
        return False, "Board not found (404): check MIRO_BOARD_ID (the id in the board URL)."
    if resp.status_code >= 400:
        return False, f"HTTP {resp.status_code}"
    return True, f"Board: {resp.json().get('name', board_id)}"


def check_figurelabs(key: str, client: httpx.Client | None = None) -> Result:
    """Best effort: FigureLabs publishes no key-check endpoint; 401/403 means a bad key."""
    try:
        resp = _get("https://api.figurelabs.ai/v1/tasks/paper-factory-key-check", client,
                    headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        return False, f"Unreachable: {exc}"
    if resp.status_code in (401, 403):
        return False, "FigureLabs rejected the key."
    return True, f"Key accepted (HTTP {resp.status_code})."


def check_overleaf(git_url: str) -> Result:
    try:
        git_url = validate_git_url(git_url)
    except HookError as exc:
        return False, str(exc)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        out = subprocess.run(["git", "ls-remote", "--heads", "--", git_url], capture_output=True, text=True,
                             timeout=30, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if out.returncode != 0:
        return False, ("git could not read the project. Store your Overleaf git token with "
                       "`git config --global credential.helper store` and clone once manually. "
                       + out.stderr.strip()[-200:])
    return True, "Overleaf project reachable."
