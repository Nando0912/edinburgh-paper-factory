import httpx

from app import connectors


def client(status: int, payload: dict | None = None) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload or {})))


def test_miro_check_reports_board_name_and_failures():
    assert connectors.check_miro("t", "B", client(200, {"name": "Thesis"})) == (True, "Board: Thesis")
    ok, msg = connectors.check_miro("t", "B", client(404))
    assert not ok and "MIRO_BOARD_ID" in msg


def test_semantic_scholar_and_openalex_reject_bad_keys():
    assert not connectors.check_semantic_scholar("k", client(403))[0]
    assert connectors.check_semantic_scholar("k", client(200))[0]
    assert not connectors.check_openalex("k", client(401))[0]


def test_figurelabs_only_auth_errors_fail():
    assert connectors.check_figurelabs("k", client(404))[0]
    assert not connectors.check_figurelabs("k", client(401))[0]


def test_elm_check_lists_models(monkeypatch):
    monkeypatch.setattr(connectors.ElmClient, "list_models", lambda self: ["gpt-4o", "llama-3", "o3-mini"])
    ok, msg, models = connectors.check_elm({"ELM_API_KEY": "k", "ELM_BASE_URL": "https://x"})
    assert ok and models == ["gpt-4o", "llama-3", "o3-mini"]
    ok, msg, _ = connectors.check_elm({"ELM_BASE_URL": "https://x"})
    assert not ok and "ELM_API_KEY" in msg
