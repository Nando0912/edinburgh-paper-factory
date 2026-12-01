#!/bin/sh
# Install Gentle Shell for Paper Factory when it is not already on PATH.
#   sh bin/install-gentle-shell.sh <plugin-root>
#
# It goes into <plugin-root>/.tools (never `npm -g`), so it needs no admin rights and
# leaves the user's global npm alone. A failure only warns: ELM calls then use the
# OpenAI SDK directly and the Miro/FigureLabs Connect buttons stay disabled.
set -eu

ROOT=${1:?usage: install-gentle-shell.sh <plugin-root>}
GENTLE_PI_VERSION=5.1.0
PI_VERSION=1.7.0
TOOLS="$ROOT/.tools"
BIN="$TOOLS/node_modules/.bin"

log() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

if have gentle-shell; then
  log "Gentle Shell already installed ($(command -v gentle-shell))."
  exit 0
fi
if [ -x "$BIN/gentle-shell" ]; then
  log "Gentle Shell already installed in $TOOLS."
  exit 0
fi

# Gentle Shell needs Node.js 22.19 or newer.
if ! have node || ! have npm; then
  warn "Node.js 22.19+ is needed for Gentle Shell (https://nodejs.org). Skipping it for now."
  exit 0
fi
node_version=$(node --version 2>/dev/null | sed 's/^v//')
major=${node_version%%.*}
rest=${node_version#*.}
minor=${rest%%.*}
case "$major$minor" in *[!0-9]* | '') major=0 minor=0 ;; esac
if [ "$major" -lt 22 ] || { [ "$major" -eq 22 ] && [ "$minor" -lt 19 ]; }; then
  warn "Node.js 22.19+ is needed for Gentle Shell (found $node_version, https://nodejs.org). Skipping it for now."
  exit 0
fi

log "Installing Gentle Shell $GENTLE_PI_VERSION into $TOOLS"
mkdir -p "$TOOLS"
if ! npm install --prefix "$TOOLS" --no-fund --no-audit --loglevel=error \
  "gentle-pi@$GENTLE_PI_VERSION" "@earendil-works/pi-coding-agent@$PI_VERSION" </dev/null; then
  warn "Could not install Gentle Shell with npm (network?). Re-run install.sh later."
  exit 0
fi

log "Setting up Gentle Shell (first run)"
PATH="$BIN:$PATH" "$BIN/gentle-shell" setup </dev/null || warn "gentle-shell setup failed; it will retry on first use."
