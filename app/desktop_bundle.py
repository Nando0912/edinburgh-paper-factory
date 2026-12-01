"""Package the herdr-app layout + mod for another computer that shows this PC's pipeline.

Used from that computer (e.g. a MacBook on the same tailnet)::

    ssh <this-pc> 'sh <repo>/bin/paper-factory desktop-bundle --machine <herdr-machine-name>' \\
      | tar -xzf - -C ~/.config/herdr-app

The bundle's ``.install.json`` tells the mod to run every command and file read on
``machine`` (the name this PC has in that computer's Herdr) and to open the UI at ``ui_url``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVE_PORT = int(os.environ.get("PAPER_FACTORY_SERVE_PORT", "8443"))
_MACHINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")

FILES = {
    "mods/paper-factory/main.js": ROOT / "herdr-app/mods/paper-factory/main.js",
    "mods/paper-factory/mod.json": ROOT / "herdr-app/mods/paper-factory/mod.json",
    "layouts/paper-factory.json": ROOT / "layouts/paper-factory.json",
    "layouts/paper-factory.svg": ROOT / "layouts/paper-factory.svg",
}


def _tailnet_dns_name() -> str | None:
    """This PC's own MagicDNS name, from the local tailscale daemon."""
    try:
        out = subprocess.run(["tailscale", "status", "--self", "--json"], capture_output=True, text=True,
                             timeout=10, check=False)
        return json.loads(out.stdout).get("Self", {}).get("DNSName") if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def default_ui_url() -> str | None:
    name = (_tailnet_dns_name() or "").rstrip(".")
    return f"https://{name}:{SERVE_PORT}" if name else None


def default_app_home() -> str:
    return os.environ.get("HERDR_APP_HOME") or str(Path.home() / ".config" / "herdr-app")


def build(*, machine: str, ui_url: str | None, remote_app_home: str | None = None) -> bytes:
    if not _MACHINE.match(machine or ""):
        raise ValueError(f"invalid Herdr machine name: {machine!r}")
    if not ui_url or not re.match(r"^https?://[^\s/]+(/\S*)?$", ui_url):
        raise ValueError(f"--ui-url must be an http(s) URL, got {ui_url!r}")
    install = {"root": str(ROOT), "machine": machine, "ui_url": ui_url,
               "remote_app_home": remote_app_home or default_app_home()}
    buf = io.BytesIO()
    now = time.time()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), now, 0o644
            tf.addfile(info, io.BytesIO(data))

        for name, path in FILES.items():
            add(name, path.read_bytes())
        add("mods/paper-factory/.install.json", (json.dumps(install, indent=2) + "\n").encode())
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paper-factory desktop-bundle")
    parser.add_argument("--machine", required=True,
                        help="the name this PC has in the other computer's Herdr (Settings > Machines)")
    parser.add_argument("--ui-url", help="default: https://<this PC's tailnet name>:8443 (see share-ui)")
    args = parser.parse_args(argv)
    ui_url = args.ui_url or default_ui_url()
    if not ui_url:
        print("Could not read this PC's tailnet name; pass --ui-url https://<name>.<tailnet>.ts.net:8443",
              file=sys.stderr)
        return 2
    if sys.stdout.isatty():
        print("Refusing to write a binary bundle to a terminal; pipe it into tar -xzf -", file=sys.stderr)
        return 2
    try:
        sys.stdout.buffer.write(build(machine=args.machine, ui_url=ui_url))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
