#!/usr/bin/env bash
# Install one shared checkout for Codex and Claude Code; preserve other installs.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
fail() { printf '[install] %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == Darwin ]] || fail "macOS is required for the existing Keychain integration."
command -v python3 >/dev/null || fail "Install Python 3.10+."
command -v node >/dev/null || fail "Install Node.js 20+."
command -v lark-mcp >/dev/null || fail "Install @larksuiteoapi/lark-mcp, then rerun."
python3 -c 'import sys; sys.exit(sys.version_info < (3,10))' || fail "Python 3.10+ is required."
node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 20 ? 1 : 0)' || fail "Node.js 20+ must run successfully; set PATH to a working supported Node installation."

# Preflight every target before writing any link.
for target in "$HOME/.agents/skills/feishu" "$HOME/.claude/skills/feishu"; do
  if [[ -e "$target" || -L "$target" ]]; then
    resolved="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$target")"
    [[ "$resolved" == "$REPO_DIR" ]] || fail "Existing $target points elsewhere; preserve it and resolve the installation path explicitly."
  fi
done

if [[ ! -x "$REPO_DIR/.venv/bin/python" ]]; then
  python3 -m venv "$REPO_DIR/.venv"
fi
"$REPO_DIR/.venv/bin/python" -m pip install --quiet -r "$REPO_DIR/requirements.txt"

for target in "$HOME/.agents/skills/feishu" "$HOME/.claude/skills/feishu"; do
  if [[ ! -e "$target" && ! -L "$target" ]]; then
    mkdir -p "$(dirname "$target")"
    ln -s "$REPO_DIR" "$target"
  fi
done
chmod +x "$REPO_DIR/bin/feishu"
"$REPO_DIR/bin/feishu" --help >/dev/null

cat <<'NEXT'
Installed the shared skill for Codex and Claude Code.
Existing login and scopes were preserved.

Verify authorization:
  ~/.agents/skills/feishu/bin/feishu auth-check

If no login exists, complete the setup in README.md.
For user-mode Lark MCP, retain existing app settings and include --oauth.
The installer does not restart applications or start a login flow.
NEXT
