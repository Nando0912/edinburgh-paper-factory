import io
import json
import tarfile

import pytest

from app import desktop_bundle


def members(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        return {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}


def test_bundle_holds_layout_and_remote_mod_config(tmp_path):
    data = desktop_bundle.build(machine="pc", ui_url="https://pc.tail1234.ts.net:8443",
                                remote_app_home=str(tmp_path / "herdr-app"))
    files = members(data)
    assert set(files) == {"mods/paper-factory/main.js", "mods/paper-factory/mod.json",
                          "mods/paper-factory/.install.json", "layouts/paper-factory.json",
                          "layouts/paper-factory.svg"}
    cfg = json.loads(files["mods/paper-factory/.install.json"])
    assert cfg == {"root": str(desktop_bundle.ROOT), "machine": "pc",
                   "ui_url": "https://pc.tail1234.ts.net:8443", "remote_app_home": str(tmp_path / "herdr-app")}
    json.loads(files["layouts/paper-factory.json"])


@pytest.mark.parametrize("machine", ["", "a b", "x;rm -rf ~", "../evil"])
def test_bundle_rejects_bad_machine_names(machine):
    with pytest.raises(ValueError):
        desktop_bundle.build(machine=machine, ui_url="https://pc.ts.net:8443")


def test_bundle_rejects_non_http_ui_url():
    with pytest.raises(ValueError):
        desktop_bundle.build(machine="pc", ui_url="javascript:alert(1)")


def test_default_ui_url_uses_this_pc_tailnet_name(monkeypatch):
    monkeypatch.setattr(desktop_bundle, "_tailnet_dns_name", lambda: "pc.tail1234.ts.net.")
    assert desktop_bundle.default_ui_url() == "https://pc.tail1234.ts.net:8443"
