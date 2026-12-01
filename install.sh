#!/bin/sh
# Edinburgh Paper Factory installer. Run by `herdr plugin install` ([[build]] in herdr-plugin.toml)
# or by hand:  sh install.sh            full install
#              sh install.sh --desktop-only   only (re)install the herdr-app layout and mod
#
# Sets up: a Python 3.11 venv (.venv), google-research/paper-orchestra at a pinned commit (vendor/),
# markitdown[all], Streamlit and the app's dependencies, then the herdr-app layout + mod.
# It never writes secrets; those live in `herdr plugin config-dir edinburgh-paper-factory`/.env.
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
PO_REPO=https://github.com/google-research/paper-orchestra
PO_SHA=d9bae997e793a015ed38bb1605be9eb58c00284f
PO_DIR="$ROOT/vendor/paper-orchestra"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"

log() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

json_string() {
  # Quote a path for JSON without depending on the venv.
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

# PaperOrchestra lists opencv-python, which needs the system library libGL.so.1 (absent on minimal
# Ubuntu, servers and WSL). It only uses OpenCV for image processing, so the headless build is enough.
headless_requirements() {
  sed -E 's/^opencv-python([^-A-Za-z0-9_]|$)/opencv-python-headless\1/'
}

install_desktop() {
  app_home=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
  if [ ! -d "$app_home" ]; then
    warn "Herdr desktop app folder not found ($app_home): skipping the desktop layout."
    warn "Install the Herdr desktop app, then run: sh $ROOT/bin/paper-factory desktop"
    return 0
  fi
  mod="$app_home/mods/paper-factory"
  layout="$app_home/layouts/paper-factory.json"
  # Never overwrite someone else's mod or layout with the same name.
  if [ -e "$mod" ] && [ ! -f "$mod/.install.json" ]; then
    warn "$mod exists and was not installed by Paper Factory: leaving it alone."
    return 0
  fi
  if [ -e "$layout" ] && ! grep -q '"pf-launcher"' "$layout"; then
    warn "$layout exists and is not Paper Factory's: leaving it alone."
    return 0
  fi
  mkdir -p "$mod/.preview" "$app_home/layouts"
  cp "$ROOT/herdr-app/mods/paper-factory/main.js" "$ROOT/herdr-app/mods/paper-factory/mod.json" "$mod/"
  printf '{ "root": "%s" }\n' "$(json_string "$ROOT")" >"$mod/.install.json"
  cp "$ROOT/layouts/paper-factory.svg" "$app_home/layouts/paper-factory.svg"
  cp "$ROOT/layouts/paper-factory.json" "$layout"
  if have herdr-app; then
    herdr-app check "$mod" >/dev/null 2>&1 || warn "herdr-app check failed for $mod (run it to see why)."
  fi
  log "Desktop layout installed: in Herdr press ctrl-shift-l, or run  sh $ROOT/bin/paper-factory desktop"
}

if [ "${1:-}" = "--desktop-only" ]; then
  install_desktop
  exit 0
fi

have git || die "git is required (https://git-scm.com/downloads)."

# 0. Bundled tools (no admin rights): uv, Node.js 22 and LaTeX, in a folder that survives updates.
sh "$ROOT/bin/install-tools.sh" || die "Could not install the tools (see the messages above)."
PF_ROOT=$ROOT
. "$ROOT/bin/tools-env.sh"

# 1. Python 3.11 virtual environment
if [ ! -x "$PY" ]; then
  if have uv; then
    log "Creating Python 3.11 venv with uv"
    uv venv --quiet --python 3.11 "$VENV"
  elif have python3.11; then
    log "Creating Python 3.11 venv"
    python3.11 -m venv "$VENV"
  else
    die "Python 3.11 is needed. Install uv (https://docs.astral.sh/uv/getting-started/installation/) and re-run."
  fi
fi
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "$VENV is not Python 3.11+; delete it and re-run."

# 2. paper-orchestra at the pinned commit
if [ ! -d "$PO_DIR/.git" ]; then
  log "Cloning paper-orchestra"
  mkdir -p "$ROOT/vendor"
  git clone --quiet "$PO_REPO" "$PO_DIR" || die "Could not clone $PO_REPO (network?)."
fi
git -C "$PO_DIR" cat-file -e "$PO_SHA^{commit}" 2>/dev/null || git -C "$PO_DIR" fetch --quiet origin
git -C "$PO_DIR" -c advice.detachedHead=false checkout --quiet "$PO_SHA" || die "Could not check out paper-orchestra $PO_SHA."

# 3. Python dependencies
log "Installing Python packages (paper-orchestra, markitdown[all], streamlit)"
# markitdown[all] 0.1.9 pins a pre-release Azure SDK; naming it lets uv/pip accept that one pre-release.
REQS="$VENV/paper-orchestra-requirements.txt"
headless_requirements <"$PO_DIR/requirements.txt" >"$REQS"
set -- -r "$REQS" "markitdown[all]>=0.1.9" "azure-ai-contentunderstanding>=1.2.0b1" \
  "streamlit>=1.67" "httpx>=0.27" "pypdfium2>=4.30" \
  "openai>=1.40" "python-dotenv>=1.0"
if have uv; then
  uv pip install --quiet --python "$PY" "$@"
else
  "$PY" -m pip install --quiet --upgrade pip
  "$PY" -m pip install --quiet "$@"
fi
PYTHONPATH="$ROOT" "$PY" -m app.orchestrator check-vendor || die "paper-orchestra agents failed to import."

# 4. Tools the pipeline calls
sh "$ROOT/bin/install-gentle-shell.sh" "$ROOT" || warn "Gentle Shell setup skipped; ELM calls will use the OpenAI SDK."

# 5. herdr-app desktop layout + mod
install_desktop

chmod +x "$ROOT/bin/paper-factory" 2>/dev/null || true
log "Done. Open the UI with:  sh $ROOT/bin/paper-factory ui --open"
