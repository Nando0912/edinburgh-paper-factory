#!/bin/sh
# Install the tools Paper Factory needs, without admin rights:
#   uv (and through it Python 3.11), Node.js 22, and TinyTeX (LaTeX) with the packages
#   the venue templates and PaperOrchestra's papers use.
#
#   sh bin/install-tools.sh            install whatever is missing
#   sh bin/install-tools.sh --status   show what is installed
#   sh bin/install-tools.sh --uninstall  remove the tools folder
#
# Tools go into one folder per version under
#   ${PF_TOOLS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/edinburgh-paper-factory/tools}
# which survives plugin updates (Herdr replaces the plugin folder on every update).
# Every download is checked against the SHA-256 written below; a mismatch stops the install.
# uv and Node already on the computer are reused (Node only if 22.19 or newer). LaTeX is
# always the bundled TinyTeX: a system TeX may lack what the venue kits need.
set -eu

UV_VERSION=0.13.10
NODE_VERSION=22.23.5
TINYTEX_VERSION=2026.12
# Installed into TinyTeX after unpacking: what the six venue kits and typical papers need.
TEX_PACKAGES="environ eso-pic silence lineno sttools units microtype caption enumitem currfile backref cleveref grfext upquote threeparttable
appendix wrapfig multirow jknapltx ncctools algorithms algorithmicx listings mathtools makecell colortbl
siunitx adjustbox collectbox pgf pgfplots soul ulem fancyhdr newtx fontaxes kastrup xstring placeins"

TOOLS=${PF_TOOLS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/edinburgh-paper-factory/tools}

log() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# ------------------------------------------------------------------ platform

platform() {
  os=$(uname -s)
  arch=$(uname -m)
  case "$os/$arch" in
    Linux/x86_64) echo linux-x64 ;;
    Linux/aarch64 | Linux/arm64) echo linux-arm64 ;;
    Darwin/arm64) echo mac-arm64 ;;
    Darwin/x86_64) echo mac-x64 ;;
    *) echo unsupported ;;
  esac
}

# Prints "<url> <sha256>" for a tool on this platform.
source_for() {
  case "$1/$2" in
    uv/linux-x64) echo "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c" ;;
    uv/linux-arm64) echo "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-unknown-linux-gnu.tar.gz 14590f644805a6234ffe071154340669e38137f38e60aa9629690119704107d2" ;;
    uv/mac-arm64) echo "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d" ;;
    uv/mac-x64) echo "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-apple-darwin.tar.gz 153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4" ;;
    node/linux-x64) echo "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.gz c54118104acc524633b5abe106bbf44a53126ec8b4e5fa105cb92b5d7de8a1a1" ;;
    node/linux-arm64) echo "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-arm64.tar.gz 8bd3dc69eee8f3f226315a80d7d1d4faccf217a4c8fae500168ac2e38f3bdba3" ;;
    node/mac-arm64) echo "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-darwin-arm64.tar.gz e7131995759b61a0170b646010d2ad35a5d37b4cb0d471f3e8317eac6f742f3d" ;;
    node/mac-x64) echo "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-darwin-x64.tar.gz c53383238206b9ae4db23c5d8a63645e2e753bec8ab51a49cc81939aa64e9422" ;;
    tinytex/linux-x64) echo "https://github.com/rstudio/tinytex-releases/releases/download/v$TINYTEX_VERSION/TinyTeX-1-linux-x86_64-v$TINYTEX_VERSION.tar.xz 9de970c52b87b7287eca8158e27d9d857e21e5a8ac1cc9fa35efa20e894a1ca4" ;;
    tinytex/linux-arm64) echo "https://github.com/rstudio/tinytex-releases/releases/download/v$TINYTEX_VERSION/TinyTeX-1-linux-arm64-v$TINYTEX_VERSION.tar.xz 90f049d49e2cbfe27ac1abe616f1b58e4fefd9d7e2204ce78a51ed1fc74fe795" ;;
    tinytex/mac-arm64 | tinytex/mac-x64) echo "https://github.com/rstudio/tinytex-releases/releases/download/v$TINYTEX_VERSION/TinyTeX-1-darwin-v$TINYTEX_VERSION.tar.xz 5ef214c3e1fc5de02f8300c766e480a11c1853e51062a80800eeb931cf88a632" ;;
    *) return 1 ;;
  esac
}

# ------------------------------------------------------------------ download

sha256_of() {
  if have sha256sum; then sha256sum "$1" | cut -d' ' -f1
  elif have shasum; then shasum -a 256 "$1" | cut -d' ' -f1
  else die "sha256sum or shasum is needed to check downloads."
  fi
}

# fetch_verified <url> <sha256> <dest>: download, check, keep only a verified file.
fetch_verified() {
  partial="$3.partial"
  rm -f "$partial"
  if have curl; then
    curl -fL --retry 3 --connect-timeout 20 -o "$partial" "$1" </dev/null || { rm -f "$partial"; return 1; }
  elif have wget; then
    wget -q -O "$partial" "$1" </dev/null || { rm -f "$partial"; return 1; }
  else
    die "curl or wget is needed to download tools."
  fi
  actual=$(sha256_of "$partial")
  if [ "$actual" != "$2" ]; then
    rm -f "$partial"
    printf 'error: checksum mismatch for %s (expected %s, got %s)\n' "$1" "$2" "$actual" >&2
    return 1
  fi
  mv "$partial" "$3"
}

# unpack <archive> <final-dir>: extract into a temp folder, then rename (so a broken run retries).
unpack() {
  work="$2.tmp"
  rm -rf "$work"
  mkdir -p "$work"
  # Explicit checks: callers run us as `(ensure_x) || warn`, where `set -e` is switched off.
  case "$1" in
    *.tar.xz) tar -xJf "$1" -C "$work" || { rm -rf "$work"; die "could not unpack $1 (disk full?)"; } ;;
    *) tar -xzf "$1" -C "$work" || { rm -rf "$work"; die "could not unpack $1 (disk full?)"; } ;;
  esac
  # Every archive here has a single top folder; keep its contents.
  inner=$(find "$work" -mindepth 1 -maxdepth 1 -type d | head -n 1)
  [ -n "$inner" ] || die "unexpected archive layout: $1"
  rm -rf "$2"
  mv "$inner" "$2" || { rm -rf "$work" "$2"; die "could not move $2 into place"; }
  rm -rf "$work"
}

install_from() { # install_from <tool> <final-dir>
  src=$(source_for "$1" "$(platform)") || die "no $1 build for $(platform)"
  # shellcheck disable=SC2086 # "<url> <sha256>" splits into two arguments
  set -- "$1" "$2" $src
  mkdir -p "$TOOLS/downloads"
  archive="$TOOLS/downloads/${3##*/}"
  [ -f "$archive" ] && [ "$(sha256_of "$archive")" = "$4" ] || fetch_verified "$3" "$4" "$archive" \
    || die "could not download $1 (network?). Run the installer again later."
  unpack "$archive" "$2"
  rm -f "$archive"
}

# ------------------------------------------------------------------ tools

node_ok() { # system node is 22.19 or newer
  have node || return 1
  v=$(node --version 2>/dev/null | sed 's/^v//')
  major=${v%%.*}; rest=${v#*.}; minor=${rest%%.*}
  case "$major$minor" in *[!0-9]* | '') return 1 ;; esac
  [ "$major" -gt 22 ] || { [ "$major" -eq 22 ] && [ "$minor" -ge 19 ]; }
}

ensure_uv() {
  dest="$TOOLS/uv-$UV_VERSION"
  if [ -x "$dest/uv" ]; then return 0; fi
  if have uv; then log "uv: using $(command -v uv)"; return 0; fi
  log "uv $UV_VERSION: downloading"
  install_from uv "$dest"
}

ensure_node() {
  dest="$TOOLS/node-v$NODE_VERSION"
  if [ -x "$dest/bin/node" ]; then return 0; fi
  if node_ok; then log "Node.js: using $(command -v node) ($(node --version))"; return 0; fi
  log "Node.js $NODE_VERSION: downloading"
  install_from node "$dest"
}

latex_packages() { # the package list on one line: the content of the .complete marker
  # shellcheck disable=SC2086 # split the list into words
  printf '%s\n' "$(echo $TEX_PACKAGES)"
}

add_tex_packages() { # add_tex_packages <tinytex-dir>
  bindir=$(find "$1/bin" -mindepth 1 -maxdepth 1 -type d | head -n 1)
  log "LaTeX: adding the packages the venue templates use"
  # shellcheck disable=SC2086 # the package list is meant to split
  if "$bindir/tlmgr" install $TEX_PACKAGES </dev/null >"$1/packages.log" 2>&1; then
    latex_packages >"$1/.complete"
  else
    warn "some LaTeX packages did not install (see $1/packages.log); papers may still compile."
    echo "packages incomplete: retry" >"$1/.complete"  # usable LaTeX; the next run retries the packages
  fi
}

ensure_latex() {
  dest="$TOOLS/tinytex-$TINYTEX_VERSION"
  if [ -f "$dest/.complete" ]; then
    # Already installed: only add packages when this release's list changed.
    [ "$(cat "$dest/.complete")" = "$(latex_packages)" ] || add_tex_packages "$dest"
    return 0
  fi
  have perl || die "Perl is needed for LaTeX (Linux: sudo apt install perl; it ships with macOS)."
  log "LaTeX (TinyTeX $TINYTEX_VERSION): downloading, about 55 MB"
  install_from tinytex "$dest"
  add_tex_packages "$dest"
}

status() {
  for t in "uv-$UV_VERSION/uv" "node-v$NODE_VERSION/bin/node" "tinytex-$TINYTEX_VERSION/.complete"; do
    if [ -e "$TOOLS/$t" ]; then echo "installed  $TOOLS/${t%%/*}"; else echo "missing    $TOOLS/${t%%/*}"; fi
  done
}

uninstall() {
  case "$TOOLS" in
    */edinburgh-paper-factory/tools) ;;
    *) die "refusing to remove $TOOLS (not a Paper Factory tools folder)" ;;
  esac
  rm -rf "$TOOLS"
  log "Removed $TOOLS"
}

main() {
  case "${1:-}" in
    --status) status; return 0 ;;
    --uninstall) uninstall; return 0 ;;
    '') ;;
    *) die "usage: install-tools.sh [--status | --uninstall]" ;;
  esac
  [ "$(platform)" != unsupported ] || die "unsupported computer: $(uname -s) $(uname -m) (Linux or macOS only)."
  mkdir -p "$TOOLS"
  ensure_uv  # essential: it builds the Python environment
  # Optional for starting the app: a failure here warns instead of stopping the install.
  (ensure_node) || warn "Node.js was not installed: Gentle Shell and the Miro/FigureLabs buttons stay off. Run: sh bin/paper-factory tools"
  (ensure_latex) || warn "LaTeX was not installed: papers cannot be compiled yet. Run: sh bin/paper-factory tools"
  rm -rf "$TOOLS/downloads"
  log "Tools ready in $TOOLS"
}

# Tests source this file with PF_TOOLS_LIB=1 to call single functions.
[ "${PF_TOOLS_LIB:-}" = 1 ] || main "$@"
