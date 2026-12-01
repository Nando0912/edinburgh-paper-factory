#!/bin/sh
# Edinburgh Paper Factory: one-line installer for Linux and macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/Nando0912/edinburgh-paper-factory/v0.2.0/get.sh | sh
#   (Ubuntu without curl:  wget -qO- <same URL> | sh)
#
# Installs, skipping whatever is already there:
#   1. git, curl, xz, perl (Linux: your package manager, asks for your password once;
#      macOS: Apple's Command Line Tools)
#   2. Herdr and the Herdr desktop app, with their official installers (no admin rights)
#   3. the plugin: herdr plugin install Nando0912/edinburgh-paper-factory --ref <release>
#      whose build installs everything else (Python, Node.js, LaTeX, Gentle Shell).
#
# Environment: PF_REF=<tag or branch> to install another release; PF_SKIP_DESKTOP=1 to skip
# the desktop app.
#
# The whole script is one function called on the last line, so a cut-off download runs nothing.

REPO=Nando0912/edinburgh-paper-factory
RELEASE=v0.2.0
MIN_HERDR=0.9.3

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

as_root() {
  if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi
}

# version_ge A B: true when dotted version A >= B.
version_ge() {
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -t. -k1,1n -k2,2n -k3,3n | head -n 1)" = "$2" ]
}

install_basics_linux() {
  missing=""
  for tool in git curl xz perl; do have "$tool" || missing="$missing $tool"; done
  [ -z "$missing" ] && return 0
  say "Installing:$missing (your password may be asked once)"
  hint="Could not install$missing with sudo (wrong password, or no admin rights?). Ask your IT support to install them, then run this again."
  if have apt-get; then
    as_root apt-get update -qq </dev/null || fail "$hint"
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git curl xz-utils perl ca-certificates </dev/null || fail "$hint"
  elif have dnf; then
    as_root dnf install -y -q git curl xz perl ca-certificates </dev/null || fail "$hint"
  elif have pacman; then
    as_root pacman -S --needed --noconfirm git curl xz perl ca-certificates </dev/null || fail "$hint"
  elif have zypper; then
    as_root zypper --non-interactive install git curl xz perl ca-certificates </dev/null || fail "$hint"
  else
    fail "Please install these with your package manager, then run this again:$missing"
  fi
  for tool in git curl xz perl; do have "$tool" || fail "$tool is still missing after the install."; done
}

install_basics_mac() {
  # `git` exists on every Mac as a stub that opens a dialog; the real tools need Command Line Tools.
  if ! xcode-select -p >/dev/null 2>&1; then
    say "Installing Apple's Command Line Tools (git). A window will open: click Install."
    xcode-select --install >/dev/null 2>&1 || true
    fail "When the Command Line Tools finish installing, run this command again."
  fi
}

herdr_bin() {
  if have herdr; then command -v herdr
  elif [ -x "$HOME/.local/bin/herdr" ]; then echo "$HOME/.local/bin/herdr"
  fi
}

install_herdr() {
  if [ -z "$(herdr_bin)" ]; then
    say "Installing Herdr"
    curl -fsSL https://herdr.dev/install.sh </dev/null | sh || fail "Herdr did not install."
  fi
  HERDR=$(herdr_bin)
  [ -n "$HERDR" ] || fail "Herdr installed, but it is not on PATH: add \$HOME/.local/bin to PATH and run this again."
  version=$("$HERDR" --version </dev/null 2>/dev/null | awk '{print $NF}')
  version_ge "${version:-0}" "$MIN_HERDR" \
    || fail "Herdr $version is too old (need $MIN_HERDR or newer): run  $HERDR update  and then this again."
}

install_desktop() {
  if [ "${PF_SKIP_DESKTOP:-}" = 1 ]; then return 0; fi
  if have herdr-app || [ -x "$HOME/.local/bin/herdr-app" ] || [ -d /Applications/Herdr.app ]; then return 0; fi
  say "Installing the Herdr desktop app"
  curl -fsSL https://releases.herdr.dev/app/install.sh </dev/null | sh \
    || warn "The Herdr desktop app did not install; the plugin still works from the terminal and browser."
}

install_plugin() {
  say "Installing Edinburgh Paper Factory $1 (the first time takes 5-10 minutes; Herdr shows no progress, please wait)"
  out=$("$HERDR" plugin install "$REPO" --ref "$1" --yes </dev/null 2>&1) || { printf '%s\n' "$out" >&2; fail "The plugin did not install."; }
  printf '%s\n' "$out" | tail -n 2
  # Herdr hides the build output: check that it worked, and rerun it visibly if not.
  config=$(printf '%s\n' "$out" | sed -n 's/^Config: //p' | tail -n 1)
  plugins_dir=${config%/config/*}
  [ -n "$config" ] && [ "$plugins_dir" != "$config" ] || plugins_dir="$HOME/.config/herdr/plugins"
  # Herdr 0.9.5+ reports the folder of exactly this plugin; 0.9.3 has no `plugin list` (search below).
  PLUGIN_DIR=$("$HERDR" plugin list --plugin edinburgh-paper-factory --json </dev/null 2>/dev/null \
    | grep -o '"plugin_root": *"[^"]*"' | head -n 1 | sed 's/.*: *"//; s/"$//')
  if [ -z "$PLUGIN_DIR" ] || [ ! -f "$PLUGIN_DIR/herdr-plugin.toml" ]; then
    plugin=$(find "$plugins_dir" -maxdepth 6 -type f -name herdr-plugin.toml \
      -path '*edinburgh-paper-factory*' 2>/dev/null | head -n 1)
    [ -n "$plugin" ] || fail "Cannot find the installed plugin folder."
    PLUGIN_DIR=$(dirname "$plugin")
  fi
  if [ ! -x "$PLUGIN_DIR/.venv/bin/python" ]; then
    say "Finishing the setup (showing progress)"
    sh "$PLUGIN_DIR/install.sh" </dev/null || fail "Setup failed; see the messages above."
  fi
}

finish_desktop() {
  # The plugin build adds the Herdr desktop layout only when the desktop app's folder exists, and
  # the app creates that folder on its first launch. Open it once, then add the layout.
  [ "${PF_SKIP_DESKTOP:-}" = 1 ] && return 0
  app_home="$HOME/.config/herdr-app"
  [ -f "$app_home/layouts/paper-factory.json" ] && return 0
  app=$(command -v herdr-app 2>/dev/null || true)
  [ -n "$app" ] || { [ -x "$HOME/.local/bin/herdr-app" ] && app="$HOME/.local/bin/herdr-app"; }
  if [ ! -d "$app_home" ]; then
    if [ -z "$app" ] && [ ! -d /Applications/Herdr.app ]; then return 0; fi
    if [ "$(uname -s)" = Darwin ] || [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
      say "Opening the Herdr desktop app once to finish its setup"
      if [ "$(uname -s)" = Darwin ]; then open -a Herdr </dev/null >/dev/null 2>&1 || true
      else nohup "$app" </dev/null >/dev/null 2>&1 &
      fi
      i=0
      while [ $i -lt 60 ] && [ ! -d "$app_home" ]; do sleep 1; i=$((i + 1)); done
    fi
  fi
  if [ -d "$app_home" ]; then
    sh "$PLUGIN_DIR/bin/paper-factory" desktop </dev/null >/dev/null 2>&1 || true
    echo "    Herdr desktop app: press ctrl-shift-l until \"paper-factory\" shows."
  else
    echo "    Herdr desktop app: open it once, then run  sh \"$PLUGIN_DIR/bin/paper-factory\" desktop"
  fi
}

main() {
  case "$(uname -s)" in
    Linux) install_basics_linux ;;
    Darwin) install_basics_mac ;;
    *) fail "This installer is for Linux and macOS." ;;
  esac
  install_herdr
  install_desktop
  install_plugin "${PF_REF:-$RELEASE}"
  finish_desktop
  say "Done. Open the app with:  sh \"$PLUGIN_DIR/bin/paper-factory\" ui --open"
  echo "    It starts on step 1 (Connect ELM): paste your ELM API key and base URL."
  echo "    To remove it later:  sh \"$PLUGIN_DIR/bin/paper-factory\" uninstall"
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "    Tip: add \$HOME/.local/bin to your PATH to run herdr directly." ;; esac
}

main "$@"
