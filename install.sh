#!/usr/bin/env bash
# install.sh — set up the feishu skill for Claude Code.
#
# Clones-in-place: this script assumes you cloned the repo somewhere (e.g.
# ~/dev/feishu-skill) and want Claude Code to load it from ~/.claude/skills/feishu.
#
# What it does:
#   1. Verifies prerequisites (python3, pip, node, npm, lark-mcp CLI)
#   2. Installs Python dependencies
#   3. Creates a symlink at ~/.claude/skills/feishu pointing to this repo
#      (or prints a notice if you're already there)
#   4. Prints next-step instructions for logging in with lark-mcp
#
# Re-runnable and idempotent.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="$HOME/.claude/skills/feishu"

log()   { printf "\033[36m[install]\033[0m %s\n" "$*"; }
ok()    { printf "\033[32m[ok]\033[0m %s\n" "$*"; }
warn()  { printf "\033[33m[warn]\033[0m %s\n" "$*"; }
fail()  { printf "\033[31m[fail]\033[0m %s\n" "$*" >&2; exit 1; }

# ---------- 1. platform check ----------
case "$(uname -s)" in
  Darwin) ;;
  *) fail "feishu skill v1 is macOS only (uses the Keychain for token storage). Linux/Windows support is not implemented." ;;
esac
ok "platform: macOS"

# ---------- 2. prerequisite checks ----------
require() {
  local bin="$1" hint="$2"
  if ! command -v "$bin" >/dev/null 2>&1; then
    fail "$bin not found. $hint"
  fi
  ok "$bin: $(command -v "$bin")"
}

require python3 "Install Python 3.9+ (https://www.python.org/downloads/ or brew install python)"
require pip3    "Comes with Python 3. Try 'python3 -m ensurepip --upgrade'"
require node    "Install Node.js 18+ (https://nodejs.org/ or brew install node)"
require npm     "Comes with Node.js."

if ! command -v lark-mcp >/dev/null 2>&1; then
  log "lark-mcp CLI not found — installing globally..."
  npm install -g @larksuiteoapi/lark-mcp
  ok "lark-mcp installed: $(command -v lark-mcp)"
else
  ok "lark-mcp: $(command -v lark-mcp)"
fi

# ---------- 3. python deps ----------
log "installing Python dependencies from requirements.txt"
pip3 install --user --quiet -r "$REPO_DIR/requirements.txt" || {
  warn "pip3 --user failed; trying without --user"
  pip3 install --quiet -r "$REPO_DIR/requirements.txt"
}
ok "python deps installed"

# ---------- 4. symlink into ~/.claude/skills/feishu ----------
mkdir -p "$HOME/.claude/skills"
if [[ -L "$TARGET" ]]; then
  cur="$(readlink "$TARGET")"
  if [[ "$cur" == "$REPO_DIR" ]]; then
    ok "symlink already correct: $TARGET -> $REPO_DIR"
  else
    warn "existing symlink $TARGET -> $cur; replacing"
    rm "$TARGET"
    ln -s "$REPO_DIR" "$TARGET"
    ok "linked $TARGET -> $REPO_DIR"
  fi
elif [[ -e "$TARGET" ]]; then
  if [[ "$TARGET" == "$REPO_DIR" ]]; then
    ok "repo is already installed in place at $TARGET"
  else
    fail "$TARGET exists and is not a symlink. Back it up and remove it, then re-run."
  fi
else
  ln -s "$REPO_DIR" "$TARGET"
  ok "linked $TARGET -> $REPO_DIR"
fi

# ---------- 5. make the CLI executable ----------
chmod +x "$REPO_DIR/bin/feishu"
ok "bin/feishu executable"

# ---------- 6. smoke test the imports ----------
log "running import smoke test"
(
  cd "$REPO_DIR"
  python3 -c "
import sys
sys.path.insert(0, '.')
import feishu_skill.auth
import feishu_skill.api
import feishu_skill.url_resolve
import feishu_skill.md_parser
import feishu_skill.doc_reader
import feishu_skill.snapshot
import feishu_skill.ops.write
import feishu_skill.ops.read
print('ok')
" >/dev/null
) && ok "imports clean" || fail "import smoke test failed — check the error above"

# ---------- 7. next steps ----------
cat <<'EONEXT'

-------------------------------------------------------------------------
Install complete. Next steps:
-------------------------------------------------------------------------
1. Create a Feishu/Lark app at:
     Feishu China:       https://open.feishu.cn/app
     International Lark: https://open.larksuite.com/app

   You'll need an internal/custom app (not a marketplace app). Copy:
     - App ID       (starts with cli_...)
     - App Secret

2. Enable these scopes on the app (Permissions & Scopes tab):
     docx:document
     drive:drive
     wiki:wiki
     bitable:app
     sheets:spreadsheet
     contact:user.base:readonly
     offline_access

   Publish the app for your own use (or have an admin approve it).

3. Log in with lark-mcp so the skill has a user access token:
     lark-mcp login -a <APP_ID> -s <APP_SECRET> \
       --scope "docx:document drive:drive wiki:wiki bitable:app sheets:spreadsheet contact:user.base:readonly offline_access"

   This will open a browser. Log in with the account whose docs you want
   to edit. The token is cached in the macOS Keychain.

4. (International Lark users only) Set the API region:
     export FEISHU_API_BASE=https://open.larksuite.com
   Add this to your shell rc file.

5. Restart Claude Code. The "feishu" skill should appear in /skills.

6. Try it:
     ~/.claude/skills/feishu/bin/feishu read <paste a Feishu doc URL>

Full usage, troubleshooting, and architecture details: README.md
EONEXT
