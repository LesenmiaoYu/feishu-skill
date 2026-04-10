# feishu — a Claude Code skill for Feishu / Lark docs

Claude writes your PRDs, specs, and reports directly into Feishu docs instead of producing `.md` files you have to copy-paste. It can also read existing Feishu docs back into the conversation, patch sections in place, and roll back any edit that goes wrong.

Built on top of the [`lark-mcp`](https://www.npmjs.com/package/@larksuiteoapi/lark-mcp) CLI's cached user token, so auth "just works" once you've logged in.

---

## What it does

| Operation | What it does |
|---|---|
| `feishu read <url>` | Pull any Feishu docx (or wiki node backed by docx) back as markdown. |
| `feishu write <url> --from <md>` | **Full replace** of a doc's content with a markdown file. Auto-snapshots first. |
| `feishu new --title "..." [--from <md>]` | Create a new docx at drive root. |
| `feishu append <url> --from <md>` | Append content to the end of a doc. |
| `feishu insert <url> --after <block_id> --from <md>` | Insert content after a specific block. |
| `feishu patch <url> --block <id> --content "..."` | Replace a single block's text content. |
| `feishu mermaid <url> --source "..."` | Insert a single mermaid diagram (rendered via kroki.io). |
| `feishu snapshot <url>` | Manual backup of a doc's current state. |
| `feishu restore <url>` | Roll back to the latest snapshot. |
| `feishu list-snapshots <url>` | Show all snapshots for a doc. |

All subcommands print JSON on stdout and human-readable errors on stderr. Exit codes: `0` success, `2` auth, `3` URL parse, `4` import, `5` rollback-triggered.

### What ports cleanly

- **Headings** (H1–H6)
- **Rich text** — bold, italic, strikethrough, inline code, links
- **Lists** — bullet, ordered, nested
- **Tables** — markdown tables → native Feishu tables (not spreadsheets)
- **Code blocks** — with language detection for 75+ languages
- **Mermaid diagrams** — rendered to PNG via [kroki.io](https://kroki.io) and embedded as images
- **Local images** — `![alt](local/file.png)` uploaded to Feishu drive and embedded inline
- **Blockquotes** (single-para and multi-para)
- **Dividers**, **todo lists**, **callouts**

### Known limitations (v1)

- **macOS only** — uses the macOS Keychain for token storage. Linux/Windows support needs a keychain-backend abstraction.
- **Mermaid is one-way** — rendered to PNG; to modify a diagram, ask Claude in conversation and it'll regenerate + re-upload.
- **Read is best-effort** — `feishu read` round-trips correctly for most cases but some complex block types (nested callouts, synced blocks, Bitable embeds) lose formatting.
- **No Bitable, Sheet, Mindnote, Board support** — docx only.
- **No concurrent-edit detection** — if a collaborator edits a doc while you're porting, their changes get overwritten.

---

## Prerequisites

1. **macOS** — Keychain integration is macOS-specific in v1.
2. **Python 3.9+** — `python3 --version`
3. **Node.js 18+** — for installing the `lark-mcp` CLI
4. **Claude Code** — the skill installs as a symlink into `~/.claude/skills/feishu/`
5. **A Feishu/Lark developer app** — one-time setup, see [Setting up the Feishu app](#setting-up-the-feishu-app) below.

---

## Install (5 minutes)

```bash
# 1. Clone this repo anywhere you like
git clone <repo-url> ~/dev/feishu-skill
cd ~/dev/feishu-skill

# 2. Run the installer — checks prereqs, installs Python deps,
#    symlinks into ~/.claude/skills/feishu, runs a smoke test
./install.sh

# 3. Set up your Feishu app (one-time, see next section), then log in:
lark-mcp login -a <APP_ID> -s <APP_SECRET> \
  --scope "docx:document drive:drive wiki:wiki bitable:app sheets:spreadsheet contact:user.base:readonly offline_access"

# 4. Restart Claude Code.
```

The installer is idempotent — re-run it any time you pull updates.

After restart, the `feishu` skill appears in Claude Code's skill list. Claude will auto-invoke it when you:

- Paste a Feishu URL and ask to edit it
- Say "port this to Feishu" / "update that Feishu doc"
- Ask for a PRD/report/spec to be written "in Feishu" instead of as a `.md`

You can also run the CLI directly:

```bash
~/.claude/skills/feishu/bin/feishu read https://yourdomain.feishu.cn/wiki/abc123
~/.claude/skills/feishu/bin/feishu write https://yourdomain.feishu.cn/docx/xyz --from ./my-spec.md
```

---

## Setting up the Feishu app

The skill talks to Feishu's OpenAPI on behalf of **you** (user OAuth), not a bot. You need a custom app to get an app_id/app_secret that `lark-mcp` can use to initiate the OAuth flow. The app itself has no permissions — the scopes come from the user's consent.

### 1. Create an internal/custom app

- **Feishu China** → https://open.feishu.cn/app → "Create Custom App"
- **International Lark** → https://open.larksuite.com/app → "Create Custom App"

Any name works (`feishu-skill` is fine). You'll get an **App ID** (starts with `cli_...`) and an **App Secret** — copy both.

### 2. Add the required scopes

On the app's "Permissions & Scopes" (权限管理) tab, enable:

```
docx:document                 # read + write docx
drive:drive                   # upload images, import markdown, delete temp docs
wiki:wiki                     # resolve wiki URLs to docx_id
bitable:app                   # (optional — reserved for future Bitable support)
sheets:spreadsheet            # (optional — reserved for future sheets support)
contact:user.base:readonly    # resolve @mentions on read
offline_access                # refresh tokens so you don't have to re-login
```

At minimum `docx:document`, `drive:drive`, `wiki:wiki`, and `offline_access` are required. Everything else is future-proofing.

### 3. Get the app approved

- **Self-use custom app** → click "Publish" on the app, then "Release for self" — instant, no admin approval needed.
- **Team-wide app** → submit for admin review; usually minutes to hours.

### 4. Log in with lark-mcp

```bash
lark-mcp login -a <APP_ID> -s <APP_SECRET> \
  --scope "docx:document drive:drive wiki:wiki bitable:app sheets:spreadsheet contact:user.base:readonly offline_access"
```

> **Critical:** you MUST pass `--scope` explicitly. Without it, `lark-mcp` silently falls back to a legacy OIDC path that only returns 5 read-only scopes. This is a known `lark-mcp` gotcha — see the comments in `feishu_skill/auth.py`.

This opens a browser for the OAuth consent flow. Log in with the account whose docs you want to edit. The token is cached in the macOS Keychain; the skill decrypts it on demand. You never handle the token yourself.

### 5. International Lark users only

If your tenant is on `open.larksuite.com` instead of `open.feishu.cn`, add to your shell rc:

```bash
export FEISHU_API_BASE=https://open.larksuite.com
```

Also optional, so snapshots store navigable URLs:

```bash
export FEISHU_TENANT=<yoursubdomain>   # e.g. "acme" if share URLs are acme.feishu.cn/...
```

---

## Usage examples

### Port a local markdown file into an existing doc

```bash
feishu write https://yourdomain.feishu.cn/wiki/ABC --from ./specs/v3.md
# {
#   "ok": true,
#   "url": "https://yourdomain.feishu.cn/wiki/ABC",
#   "doc_id": "xyz...",
#   "snapshot_path": "/.../snapshots/xyz/2026-04-10T13-21-59Z.json",
#   "blocks_created": 1262,
#   "images_uploaded": 23,
#   "mermaids_converted": 2,
#   "warnings": []
# }
```

### Read a doc back as markdown

```bash
feishu read https://yourdomain.feishu.cn/docx/xyz > ./local-copy.md
```

### Create a new doc from markdown

```bash
feishu new --title "Q3 Planning" --from ./q3-plan.md
# {"ok": true, "doc_id": "NEW_ID", "url": "https://yourdomain.feishu.cn/docx/NEW_ID"}
```

### Roll back a bad edit

```bash
feishu list-snapshots https://yourdomain.feishu.cn/docx/xyz
# [{"id": "2026-04-10T13-21-59Z", "timestamp": "...", "block_count": 205, ...}, ...]

feishu restore https://yourdomain.feishu.cn/docx/xyz
# Restores from the most recent snapshot. Pass --snapshot <id> for a specific one.
```

### Snapshot location

`~/.claude/skills/feishu/snapshots/<doc_id>/<timestamp>.json` — one JSON file per backup. Safe to delete manually.

---

## Architecture (brief)

**Hybrid md → blocks strategy:**

1. Upload the markdown file to Feishu's own `drive/v1/import_tasks` endpoint. Feishu does the heavy lifting for tables, lists, headings, code blocks, rich text formatting.
2. List the resulting blocks from the temp doc.
3. **Post-process** for what Feishu can't do:
   - **Local images** — Feishu's importer can't resolve local paths. Walk the temp doc, match image blocks to markdown refs by document order, zero them out, and schedule the real upload for post-create binding.
   - **Mermaid blocks** — detect by first-line keyword (`flowchart`, `stateDiagram`, etc.), render via kroki.io, schedule upload same as local images.
   - **Table fixups** — strip `table.cells` and `table.property.merge_info` (server-populated fields the create endpoint rejects despite being in the Zod schema).
4. Strip the 13 documented gotchas (`parent_id`, `revision_id`, `comment_ids`, …) from every block.
5. Snapshot the target doc's current state to local JSON.
6. Delete current children, then `descendant.create` in batches of ≤900 blocks.
7. For each image block the server just created, upload the local/rendered file with `parent_type=docx_image, parent_node=<image_block_id>` (binding is block-scoped, not doc-scoped), then PATCH the block with the returned `file_token`. This is the "strict flow" — the "cheat path" of setting `image.token` directly on create is rejected.
8. Delete the temp doc, clean up any mermaid tmp dir.

On any failure during steps 6–7, **auto-rollback from the snapshot** and raise `RollbackTriggered` (CLI exit code 5).

See [`spec.md`](spec.md) for the full design doc and [`block-reference.md`](block-reference.md) for the block type map + 13 documented gotchas.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `FeishuAuthError: keychain key not found` | Never ran `lark-mcp login` | Run the login command with `--scope` (see Install §4) |
| `1770001 invalid param` on descendant.create | Block with a create-rejected field (merge_info, cells, etc.) | Check `feishu_skill/fixups.py`; add the new field to the strip list and PR it |
| `1061004 forbidden` on upload_all | App is missing `drive:drive` scope | Re-login with the full scope list |
| `feishu read` returns empty / 1-char output | Doc is empty or you lack `docx:document:readonly` | Check app scopes + that your user has view access |
| Mermaid renders as a broken image | kroki.io unreachable or returned non-PNG | `curl https://kroki.io/mermaid/png -d 'graph TD; A-->B'`; set `FEISHU_KROKI_URL` to self-host |
| `expired_token` / `invalid_access_token` | Token expired AND refresh failed | `lark-mcp logout` then `lark-mcp login ...` again |
| Wiki URL returns `obj_type=doc` (legacy) | Old Feishu doc, not a docx | Handled automatically — "doc" is normalized to "docx" |
| Acceptance test fails but writes succeeded | Test fixture missing | Fixtures are gitignored; write your own in `tests/fixtures/` and update `tests/test_acceptance.py` |

### Debug mode

```bash
feishu -v <subcommand> ...   # verbose — per-batch progress, block counts, etc.
```

### Environment variables

| Var | Default | Purpose |
|---|---|---|
| `FEISHU_API_BASE` | `https://open.feishu.cn` | OpenAPI base URL. Set to `https://open.larksuite.com` for international Lark |
| `FEISHU_TENANT` | *(unset)* | Tenant subdomain (e.g. `acme`) — only affects snapshot metadata URLs |
| `FEISHU_KROKI_URL` | `https://kroki.io/mermaid/png` | Mermaid renderer endpoint. Point at your own kroki instance if you don't want to depend on the public service |

---

## Repo layout

```
feishu/
├── README.md               ← you are here
├── spec.md                 ← design doc
├── block-reference.md      ← Feishu block type map + 13 gotchas
├── SKILL.md                ← Claude Code skill manifest
├── install.sh              ← symlink installer
├── requirements.txt        ← Python deps (requests, pycryptodome)
├── bin/
│   └── feishu              ← CLI entry point
├── feishu_skill/           ← Python package
│   ├── auth.py             ← keychain decrypt + token refresh
│   ├── api.py              ← HTTP wrapper with retry + error classes
│   ├── url_resolve.py      ← wiki URL → docx_id, URL parsing
│   ├── md_parser.py        ← hybrid md → blocks pipeline (importer + post-process)
│   ├── fixups.py           ← the 13 strip/fix operations
│   ├── doc_reader.py       ← blocks → markdown
│   ├── snapshot.py         ← backup + restore + lock
│   ├── __main__.py         ← argparse dispatcher
│   └── ops/                ← per-subcommand modules
├── snapshots/              ← auto-generated, gitignored
└── tests/
    ├── test_units.py       ← unit tests (no network)
    ├── test_acceptance.py  ← end-to-end test (hits real Feishu)
    └── fixtures/           ← your own fixtures (gitignored)
```

---

## Contributing

Found a Feishu API gotcha that isn't in `block-reference.md`? Add it to the "Known gotchas" table with a concrete repro and submit a PR.

If you add support for a new block type, update:
1. `feishu_skill/md_parser.py` — if the markdown → block path needs special handling
2. `feishu_skill/fixups.py` — if list/create field sets differ for that type
3. `feishu_skill/doc_reader.py` — so `feishu read` round-trips it
4. `block-reference.md` — so the next person knows

---

## License

MIT — see [LICENSE](LICENSE).

---

## Origin

Built in a single evening as a 5-agent implementation team inside Claude Code: a research agent mapped Feishu's block model, then four parallel build agents (auth + api, md_parser + fixups, ops + CLI, reader + snapshot) wrote the code while a fifth wrote the skill manifest and tests. The spec was signed off before the build started and is preserved in [`spec.md`](spec.md) as an origin document.

One fun dead end: Feishu's `blk_mermaid` AddOn (block_type 40) accepts API writes but doesn't actually render as a diagram in their UI — the API call succeeds, the block exists, and the user sees a raw code block. If Feishu publishes a supported mermaid `component_type_id` later, swapping the kroki path for native AddOn rendering is a ~20-line change in `feishu_skill/md_parser.py`.
