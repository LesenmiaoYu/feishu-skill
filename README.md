# Feishu skill for Codex and Claude Code

Create, read and edit Feishu/Lark documents from Markdown. The installed skill shares the existing `lark-mcp` user login and renews it without requesting a new login when the refresh credential is still valid.

## Current capabilities

- Scoped append, insert and text patch operations, with snapshots where applicable.
- Markdown import with native tables, content-based column widths, local images and native editable Mermaid.
- Document creation under a Drive folder or wiki parent.
- Authorization checks, bounded expired-token recovery and shared credential-reference maintenance.
- Explicit temporary-document cleanup with a preview by default.

Document commands accept docx and docx-backed wiki URLs. Base and Sheets use their own APIs through connected tools or the shared authenticated Python client. No high-level Base/Sheets Markdown conversion is provided.

## Install or update

Requires macOS, Python 3.10+, Node.js 20+, and `lark-mcp`.

```bash
git clone https://github.com/LesenmiaoYu/feishu-skill.git ~/.agents/skills/feishu
cd ~/.agents/skills/feishu
./install.sh
```

The installer creates a local Python virtual environment and links the same checkout into Codex and Claude Code. It preserves existing installations that resolve to this checkout and refuses to replace a different checkout. Existing credentials and OAuth scopes are retained. The CLI selects the local virtual environment automatically.

For an existing checkout, inspect `git status` before pulling updates. Preserve local changes; do not use a hard reset. Restarting the host app is only necessary for skill discovery changes, and is a separate user action.

## First login and authorization recovery

Create a custom app in the [Feishu developer console](https://open.feishu.cn/app) or [Lark developer console](https://open.larksuite.com/app), enable the permissions needed for the requested operations, and complete the normal app approval process for your organization.

For document operations, the usual scopes are `docx:document`, `drive:drive`, `wiki:wiki`, and `offline_access`. Add `bitable:app`, `sheets:spreadsheet`, or messaging permissions only when needed and approved.

```bash
lark-mcp login -a <APP_ID> -s <APP_SECRET> \
  --scope "docx:document drive:drive wiki:wiki offline_access"
```

Use your local secret manager for real credentials. Never commit them or paste token output into reports. The encrypted OAuth cache is protected by a key in macOS Keychain.

Verify an existing login before asking the user to log in again:

```bash
./bin/feishu auth-check
./bin/feishu auth-check --path /open-apis/bitable/v1/apps/<APP_TOKEN>/tables
```

These checks renew the existing login if needed and print only verification status. Refresh rotation keeps the token entry, nested refresh metadata and app-to-login reference synchronized. Local skill processes serialize refreshes; a concurrent MCP refresh can be reused when detected.

User-mode MCP startup must include `--oauth`, for example:

```text
lark-mcp mcp --token-mode user_access_token --oauth ...existing app settings...
```

An already running MCP process may still use its previous startup settings. The skill's API client can continue authorized work without restarting the host app. A fresh MCP process uses the corrected configuration.

Multiple cached apps can be selected with `FEISHU_APP_ID`. Ambiguous accounts are not guessed. Missing consent, invalid refresh credentials and unsupported token identities are reported without silently expanding permissions.

## Commands

| Command | Behavior |
|---|---|
| `read <url>` | Print Markdown |
| `append <url> --from <md>` | Append to an existing document |
| `insert <url> --after <block-id> --from <md>` | Insert after a block |
| `patch <url> --block <id> --content "..."` | Update one text block |
| `new --title "..." [--parent-folder <token>] [--from <md>]` | Create a document; `--parent-wiki` is also supported |
| `mermaid <url> --source "..."` | Insert a native Mermaid AddOn and verify its record |
| `snapshot <url>` / `list-snapshots <url>` | Save or inspect backups |
| `restore <url> --snapshot <id>` | Restore the explicitly selected backup |
| `write <url> --from <md>` | Full replacement; use only for an empty document or an explicitly requested rewrite |
| `cleanup-temps` | Preview exact skill temp names older than 24 hours |
| `cleanup-temps --apply` | Delete the eligible temp documents |

Add `--include-legacy` to cleanup only when old temp documents at Drive root are in scope. Normal reads never perform global cleanup. Each modifying operation attempts to delete its own temporary import document on exit.

Successful commands except `read` return JSON. Warnings may indicate incomplete image binding or content conversion even when a call completed. Exit codes: 0 success, 1 general failure, 2 authorization, 3 URL parsing, 4 import, 5 rollback.

## Data preservation and limitations

Use scoped edits for existing documents. Full replacement changes block identities and can lose comments, image bindings and unsupported content. Snapshots are recovery aids, not a guarantee of lossless restoration. Restore validates the target tree before deleting anything. A preflight read failure never triggers a full rewrite.

The CLI does not provide complete protection against concurrent edits by other users. Read and compare the affected blocks immediately before writing. Refetch changed content afterward; separately verify the preview when visual output matters.

Mermaid uses component `blk_631fefbbae02400430b8f9f4` and record keys `data`, `theme`, `view`. The Markdown import and direct Mermaid command use this same native schema. No public diagram renderer receives the source.

Tables retain hand-tuned non-uniform widths; new uniform tables use measured content widths. Local image uploads occur after block creation and are bound by `replace_image`. Merged cells and some embedded block types may not round-trip.

The API client refreshes a confirmed expired-user-token rejection once, following [Feishu's error-code definitions](https://open.feishu.cn/document/server-docs/api-call-guide/generic-error-code). It does not refresh permission errors or unsupported identities. Multipart uploads and uncertain writes are not replayed automatically; read back the target before retrying such a write.

## Python API

```python
from feishu_skill.api import FeishuClient
client = FeishuClient.from_local_auth()
tables = client.get("/open-apis/bitable/v1/apps/<APP_TOKEN>/tables", page_size=100)
```

Run from the checkout or add the checkout to Python's module path. A caller supplying `FeishuClient(token)` owns that token's lifecycle; automatic renewal is enabled by `from_local_auth()`.

## Configuration and tests

| Variable | Purpose |
|---|---|
| `FEISHU_API_BASE` | Defaults to `https://open.feishu.cn`; international Lark uses `https://open.larksuite.com` |
| `FEISHU_APP_ID` | Select the intended cached app when multiple apps exist |
| `FEISHU_TENANT` | Tenant subdomain for snapshot links |

```bash
python3 tests/test_units.py
python3 -m unittest discover -s tests -p 'test_*.py'
./bin/feishu auth-check
```

The existing `tests/test_acceptance.py` is a destructive integration script. Run it only against an explicitly designated disposable document. Offline tests use synthetic credentials and mocked document operations.

`SKILL.md` is the agent entry point. `block-reference.md` describes the current native schema. `spec.md` is the historical initial design and may describe superseded behavior. Snapshots, virtual environments, temporary folder caches and private fixtures are ignored by Git.

MIT license. See [LICENSE](LICENSE).
