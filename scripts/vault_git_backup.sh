#!/usr/bin/env bash
# Local Git snapshot backup for a BloodNote vault.
# Strictly local: commits plain Markdown notes & content-addressed assets to a
# local Git repository inside the vault so every edit has full version history.
# Never pushes to any remote unless you configure and push one yourself.

set -euo pipefail

VAULT="${BLOODNOTE_VAULT:-$HOME/BloodNote}"
PLIST_ID="com.bloodnote.vault-backup"
PLIST_PATH="$HOME/Library/LaunchAgents/${PLIST_ID}.plist"
INTERVAL_SEC=900 # 15 minutes

usage() {
  cat <<EOF
Usage: $(basename "$0") <command> [--vault <dir>]

Commands:
  init               Initialize a local Git repository in the vault and create the initial snapshot
  snapshot           Commit any new or modified notes/assets locally (no-op if clean)
  install-launchd    Install a macOS LaunchAgent to run 'snapshot' every 15 minutes locally
  uninstall-launchd  Stop and remove the macOS LaunchAgent
  status             Show vault Git backup status and recent snapshots

Options:
  --vault <dir>      Vault directory (default: ~/BloodNote)
EOF
}

CMD="${1:-}"
if [ -z "$CMD" ] || [ "$CMD" = "-h" ] || [ "$CMD" = "--help" ]; then
  usage
  exit 0
fi
shift || true

while [ $# -gt 0 ]; do
  case "$1" in
    --vault)
      VAULT="${2:-}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

ensure_gitignore() {
  local want
  want="$(cat <<'EOF'
# Rebuildable SQLite/FTS5 index & local metadata
.bloodnote/

# OS & temporary atomic-write files
.DS_Store
*.tmp
*.tmp.*
*.bak
EOF
)"
  if [ -f "$VAULT/.gitignore" ] && [ "$(cat "$VAULT/.gitignore")" = "$want" ]; then
    return
  fi
  printf '%s\n' "$want" > "$VAULT/.gitignore.tmp"
  mv "$VAULT/.gitignore.tmp" "$VAULT/.gitignore"
}

ensure_git_identity() {
  if ! git -C "$VAULT" config user.name >/dev/null 2>&1; then
    git -C "$VAULT" config user.name "BloodNote Backup"
  fi
  if ! git -C "$VAULT" config user.email >/dev/null 2>&1; then
    git -C "$VAULT" config user.email "backup@bloodnote.local"
  fi
}

do_init() {
  mkdir -p "$VAULT/notes" "$VAULT/assets"
  if [ ! -d "$VAULT/.git" ]; then
    git -C "$VAULT" init -b main >/dev/null
  fi
  ensure_gitignore
  ensure_git_identity
  do_snapshot "Initial BloodNote vault snapshot"
}

do_snapshot() {
  local msg="${1:-}"
  if [ ! -d "$VAULT/.git" ]; then
    do_init
    return
  fi
  ensure_gitignore
  ensure_git_identity

  git -C "$VAULT" add -A -- notes assets .gitignore 2>/dev/null || git -C "$VAULT" add -A
  if git -C "$VAULT" diff --cached --quiet; then
    echo "vault clean (no changes to snapshot)"
    return
  fi

  local changed
  changed="$(git -C "$VAULT" diff --cached --numstat | wc -l | tr -d ' ')"
  local ts
  ts="$(date '+%Y-%m-%d %H:%M:%S')"
  if [ -z "$msg" ]; then
    msg="Snapshot ${ts} (${changed} file(s) changed)"
  fi
  git -C "$VAULT" commit -q -m "$msg"
  echo "snapshot committed: $msg"
}

do_install_launchd() {
  local self_path
  self_path="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
  local installed_script="$VAULT/.bloodnote/vault_git_backup.sh"
  mkdir -p "$VAULT/.bloodnote" "$HOME/Library/LaunchAgents"
  cp "$self_path" "$installed_script"
  chmod 755 "$installed_script"

  do_init

  cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${PLIST_ID}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>${installed_script}</string>
    <string>snapshot</string>
    <string>--vault</string>
    <string>${VAULT}</string>
  </array>
  <key>StartInterval</key>
  <integer>${INTERVAL_SEC}</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${VAULT}/.bloodnote/backup.log</string>
  <key>StandardErrorPath</key>
  <string>${VAULT}/.bloodnote/backup.log</string>
</dict>
</plist>
PLIST

  launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
  echo "LaunchAgent installed: $PLIST_PATH (every ${INTERVAL_SEC}s, local commits only)"
}

do_uninstall_launchd() {
  launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
  rm -f "$PLIST_PATH"
  echo "LaunchAgent removed: $PLIST_PATH"
}

do_status() {
  if [ ! -d "$VAULT/.git" ]; then
    echo "Vault Git backup is not initialized in $VAULT"
    exit 1
  fi
  echo "Vault: $VAULT"
  git -C "$VAULT" log -n 5 --oneline
  echo "---"
  git -C "$VAULT" status --short
  if [ -f "$PLIST_PATH" ]; then
    echo "LaunchAgent: installed ($PLIST_PATH)"
  else
    echo "LaunchAgent: not installed"
  fi
}

case "$CMD" in
  init) do_init ;;
  snapshot) do_snapshot ;;
  install-launchd) do_install_launchd ;;
  uninstall-launchd) do_uninstall_launchd ;;
  status) do_status ;;
  *)
    echo "Unknown command: $CMD" >&2
    usage >&2
    exit 2
    ;;
esac
