# Sourced by bin/paper-factory and install.sh: put the bundled tools first on PATH.
# Mirrors app/tools.py (tests/test_install_tools.py keeps the two in step).
# Needs PF_ROOT (the plugin folder).
# A plain assignment, unset afterwards: with `VAR=1 . file`, bash-as-sh (macOS, Fedora) keeps VAR
# exported, and every later install-tools.sh run would think it is being sourced and do nothing.
PF_TOOLS_LIB=1
. "$PF_ROOT/bin/install-tools.sh"
unset PF_TOOLS_LIB
_pf_first=""
for _pf_dir in "$TOOLS/uv-$UV_VERSION" "$TOOLS/node-v$NODE_VERSION/bin"; do
  [ -d "$_pf_dir" ] && _pf_first="$_pf_first${_pf_first:+:}$_pf_dir"
done
if [ -f "$TOOLS/tinytex-$TINYTEX_VERSION/.complete" ]; then
  _pf_dir=$(find "$TOOLS/tinytex-$TINYTEX_VERSION/bin" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort | head -n 1)
  [ -n "$_pf_dir" ] && _pf_first="$_pf_first${_pf_first:+:}$_pf_dir"
fi
if [ -n "$_pf_first" ]; then
  _pf_rest=$(printf '%s' "$PATH" | tr ':' '\n' | grep -vxF "$(printf '%s' "$_pf_first" | tr ':' '\n')" | paste -sd: -)
  PATH="$_pf_first${_pf_rest:+:}$_pf_rest"
  export PATH
fi
unset _pf_first _pf_rest _pf_dir
