#!/bin/sh
# Remove Edinburgh Paper Factory from this computer.
#   sh bin/paper-factory uninstall          asks first; keeps your papers and your saved keys
#   sh bin/paper-factory uninstall --all    also removes your saved keys (.env)
#   add --yes to skip the question
#
# Removes: the running app, the Herdr desktop layout and mod (only if Paper Factory installed
# them), the bundled tools (uv, Node.js, LaTeX), the run state, and finally the plugin itself
# (`herdr plugin uninstall`). Never removes: your papers, Herdr, git, or a Gentle Shell, Node.js
# or uv you already had.
set -eu

ROOT=${1:?usage: uninstall.sh <plugin-root> [--yes] [--all]}
shift
yes=0; all=0
for arg in "$@"; do
  case "$arg" in
    --yes) yes=1 ;;
    --all) all=1 ;;
    *) echo "unknown option: $arg (use --yes and/or --all)" >&2; exit 2 ;;
  esac
done

PLUGIN_ID=edinburgh-paper-factory
APP_HOME=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
STATE=${XDG_STATE_HOME:-$HOME/.local/state}/$PLUGIN_ID
TOOLS_PARENT=${PF_TOOLS_HOME:+$(dirname "$PF_TOOLS_HOME")}
TOOLS_PARENT=${TOOLS_PARENT:-${XDG_DATA_HOME:-$HOME/.local/share}/$PLUGIN_ID}
HERDR=$(command -v herdr || { [ -x "$HOME/.local/bin/herdr" ] && echo "$HOME/.local/bin/herdr"; } || true)

config_dir() { # same order as app/config.py: override, then Herdr (only a clean answer), then XDG
  if [ -n "${HERDR_PLUGIN_CONFIG_DIR:-}" ]; then echo "$HERDR_PLUGIN_CONFIG_DIR"; return; fi
  dir=""
  if [ -n "$HERDR" ] && out=$("$HERDR" plugin config-dir "$PLUGIN_ID" </dev/null 2>/dev/null); then
    dir=$(printf '%s\n' "$out" | tail -n 1)
    case "$dir" in /*) ;; *) dir="" ;; esac
  fi
  echo "${dir:-${XDG_CONFIG_HOME:-$HOME/.config}/$PLUGIN_ID}"
}

papers_dir() {
  env_file="$(config_dir)/.env"
  dir=$(sed -n "s/^WORKSPACE_DIR=['\"]\{0,1\}\([^'\"]*\)['\"]\{0,1\}$/\1/p" "$env_file" 2>/dev/null | tail -n 1)
  echo "${dir:-$HOME/paper-factory}"
}

say() { printf '==> %s\n' "$*"; }

# ------------------------------------------------------------------ confirm

CONFIG=$(config_dir)
PAPERS=$(papers_dir)
echo "This removes Edinburgh Paper Factory: the app, its Herdr layout, its tools in $TOOLS_PARENT,"
echo "and the plugin. It keeps your papers in $PAPERS."
if [ "$all" = 1 ]; then
  echo "It also removes your saved keys in $CONFIG (--all)."
else
  echo "It keeps your saved keys in $CONFIG (add --all to remove them)."
fi
if [ "$yes" != 1 ]; then
  printf 'Type yes to continue: '
  read -r answer || answer=""
  [ "$answer" = yes ] || { echo "Nothing was removed."; exit 1; }
fi

# ------------------------------------------------------------------ remove

# 1. The app, if it is running (only a process whose command line is the Paper Factory UI).
if [ -f "$STATE/ui.pid" ]; then
  pid=$(cat "$STATE/ui.pid" 2>/dev/null || true)
  case "$pid" in
    '' | *[!0-9]*) ;;
    *)
      if ps -p "$pid" -o args= 2>/dev/null | grep -q 'streamlit run .*app/ui.py'; then
        kill "$pid" 2>/dev/null || true
        i=0
        while [ $i -lt 10 ] && kill -0 "$pid" 2>/dev/null; do sleep 0.5; i=$((i + 1)); done
        if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid" 2>/dev/null || true; fi  # it ignored the polite stop
        say "Stopped the app"
      fi
      ;;
  esac
fi

# 2. Desktop layout and mod, only when Paper Factory installed them.
if [ -d "$APP_HOME/mods/paper-factory" ]; then
  if [ -f "$APP_HOME/mods/paper-factory/.install.json" ]; then
    rm -rf "$APP_HOME/mods/paper-factory" && say "Removed the Herdr desktop mod"
  else
    say "$APP_HOME/mods/paper-factory was not installed by Paper Factory: leaving it alone."
  fi
fi
if [ -f "$APP_HOME/layouts/paper-factory.json" ]; then
  if grep -q '"pf-launcher"' "$APP_HOME/layouts/paper-factory.json"; then
    rm -f "$APP_HOME/layouts/paper-factory.json" "$APP_HOME/layouts/paper-factory.svg"
    say "Removed the Herdr desktop layout"
  else
    say "$APP_HOME/layouts/paper-factory.json is not Paper Factory's: leaving it alone."
  fi
fi

# 3. Bundled tools (install-tools.sh refuses any folder that is not ours).
if [ -d "$TOOLS_PARENT/tools" ]; then
  PF_TOOLS_HOME="$TOOLS_PARENT/tools" sh "$ROOT/bin/install-tools.sh" --uninstall \
    || say "Kept $TOOLS_PARENT/tools (not a Paper Factory tools folder)."
fi
case "$TOOLS_PARENT" in */"$PLUGIN_ID") rmdir "$TOOLS_PARENT" 2>/dev/null || true ;; esac

# 4. Run state.
case "$STATE" in */"$PLUGIN_ID") rm -rf "$STATE" ;; esac

# 5. Saved keys, only with --all.
if [ "$all" = 1 ]; then
  case "$CONFIG" in
    /*/"$PLUGIN_ID")
      if [ ! -d "$CONFIG" ]; then say "No saved keys found in $CONFIG"
      elif rm -rf "$CONFIG" && [ ! -e "$CONFIG" ]; then say "Removed your saved keys"
      else say "Could not remove $CONFIG"
      fi
      ;;
    *) say "Not removing $CONFIG (unexpected folder name)." ;;
  esac
fi

# 6. The plugin itself, last. Herdr 0.9.5 unregisters it but leaves its folder (and the 1.1 GB
#    Python environment), so once Herdr no longer lists the plugin we delete Herdr's install folder.
#    Only a folder inside Herdr's own plugins/github* folders is ever deleted.
leftover=""
case "$ROOT" in
  */herdr/plugins/github-installations/"$PLUGIN_ID"-*/* | */herdr/plugins/github/"$PLUGIN_ID"-*)
    base=${ROOT%%/herdr/plugins/github*}/herdr/plugins
    rest=${ROOT#"$base"/}         # github-installations/<id>-<hash>/... or github/<id>-<hash>
    kind=${rest%%/*}
    name=${rest#"$kind"/}; name=${name%%/*}
    leftover="$base/$kind/$name"
    ;;
esac
if [ -n "$HERDR" ] && "$HERDR" plugin uninstall "$PLUGIN_ID" </dev/null; then
  say "Removed the plugin from Herdr"
  # Delete the leftover folder only when Herdr confirms the plugin is no longer listed.
  if [ -n "$leftover" ]; then
    if ! listed=$("$HERDR" plugin list </dev/null 2>/dev/null); then
      say "Could not ask Herdr for its plugin list: keeping $leftover"
      leftover=""
    elif printf '%s\n' "$listed" | grep -q "^- $PLUGIN_ID \|\"id\": *\"$PLUGIN_ID\""; then
      say "Herdr still lists the plugin: keeping $leftover"
      leftover=""
    fi
  fi
else
  leftover=""
  say "Herdr did not remove the plugin. If this is a copy you cloned yourself, delete $ROOT by hand."
fi

echo
echo "Done. Kept: your papers in $PAPERS"
[ "$all" = 1 ] || echo "      your saved keys in $CONFIG"
[ -d "$HOME/.gentle-shell" ] && echo "      Gentle Shell in ~/.gentle-shell (shared with other tools; remove it yourself if unused)"
# Last command: this script lives inside that folder.
[ -n "$leftover" ] && [ -d "$leftover" ] && exec rm -rf "$leftover"
exit 0
