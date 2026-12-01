import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_venues_registry_is_valid():
    venues = json.loads((ROOT / "venues.json").read_text())["venues"]
    ids = [v["id"] for v in venues]
    assert len(ids) == len(set(ids))
    names = " ".join(v["name"] for v in venues)
    for expected in ("NeurIPS", "ICLR", "CVPR", "ACL", "IEEE", "Nature"):
        assert expected in names
    for v in venues:
        assert v["cfp_url"].startswith("https://")
        assert v["template_zip_url"].startswith("https://")


def test_plugin_manifest_declares_build_and_actions():
    manifest = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())
    assert manifest["id"] == "edinburgh-paper-factory"
    for field in ("name", "version", "min_herdr_version"):
        assert manifest[field]
    assert manifest["build"][0]["command"][-1] == "install.sh"
    action_ids = {a["id"] for a in manifest["actions"]}
    assert {"open-ui", "run-pipeline", "open-desktop-layout"} <= action_ids
    for item in manifest["actions"] + manifest["panes"]:
        assert "." not in item["id"]
        assert isinstance(item["command"], list)


def _walk(node):
    yield node
    for child in node.get("children", []):
        yield from _walk(child)


def test_layout_has_three_columns_with_requested_weights():
    layout = json.loads((ROOT / "layouts" / "paper-factory.json").read_text())
    assert layout["type"] == "row"
    weights = [c["size"]["weight"] for c in layout["children"]]
    assert weights == [28, 34, 38]
    ids = [n["id"] for n in _walk(layout)]
    assert len(ids) == len(set(ids))
    mods = {n["content"].get("mod") for n in _walk(layout) if n.get("type") == "block"}
    assert {"paper-factory", "files"} <= mods
    assert any((n.get("content") or {}).get("tab") == "active" for n in _walk(layout))
