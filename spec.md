# `feishu` skill — Spec

**Status:** Draft v1 · 2026-04-10
**Owner:** David
**Delivery target:** working skill + successful port of `terminal-mode-ux-zh.md` to `https://yourdomain.feishu.cn/wiki/YOUR_WIKI_TOKEN`

---

## 1. What this is

A Claude Code skill that turns Feishu into David's primary scratch / working surface instead of local `.md` files.

> "You often output md to me, I don't want .md on my local machine, I want it all on my Feishu. I want you to be able to read my Feishu docs, and modify my Feishu docs. Ideally I can talk to you here and you can edit my doc in real time. Sometimes we will be working a bunch of docs all at the same time."

That's the goal. Concretely, after this ships:
- When I (Claude) want to give David a PRD / spec / report, I write it **directly into a Feishu doc** — no intermediate `.md` file.
- When David wants me to look at something, he pastes a Feishu URL and I can read the content back into the conversation.
- David can say "edit the section on error handling to say X" and I patch the relevant blocks in-place without rewriting the whole doc.
- We can have multiple Feishu docs "open" in one conversation (e.g. PRD + design review + OKR doc) and operate on any of them.

## 2. Goals

| # | Goal | Why |
|---|------|-----|
| G1 | **Write md → Feishu with full fidelity**: headings, tables, images, mermaid, bold/italic/links/code, lists, quotes, dividers, callouts | So my output is readable, not a broken markdown dump |
| G2 | **Native editable mermaid** (block_type 40 AddOn `blk_mermaid`, not rasterized images) | So David can tweak diagrams in Feishu without coming back to me |
| G3 | **Read Feishu → markdown** for any doc David points me at | So I can reason about existing docs |
| G4 | **Block-level edits** (replace section, append, insert after block X) without rewriting the whole doc | Preserves comment threads, revision history, collaborator cursors |
| G5 | **Snapshot + rollback** before any destructive op | So a bad replace doesn't nuke a doc |
| G6 | **Multi-doc session** — can operate on several docs in one conversation | Matches David's working style |
| G7 | **No local .md artifacts by default** — the canonical source is always the Feishu doc | Keeps `~/` clean |

## 3. Non-goals

- **Not a general Feishu SDK.** We only implement what the md↔feishu workflow needs.
- **Not a markdown editor.** We don't render markdown locally — Feishu is the rendering surface.
- **No Bitable / Sheet / Mindnote / Board manipulation.** Docx only. (Bitable support could come in v2 if needed for OKRs.)
- **No two-way live sync.** David edits in Feishu, I edit from here. No attempt to detect conflicts beyond the rollback safety net.
- **No Lark mobile / IM messaging** — that's what the existing `lark` MCP preset handles.

## 4. User-facing surface

### 4.1 Natural language (primary)

No special syntax. David says things like:
- *"Port this markdown to the PRD doc I showed you."* → Claude finds the URL from context, invokes `feishu replace`.
- *"What does the Q2 OKR doc say about the SF push?"* → `feishu read` + inline discussion.
- *"Update the 'Error states' section of that PRD to add E18 about double-tap disambiguation."* → `feishu patch` against the relevant block.
- *"Give me a mermaid for the voice input state machine, put it in the PRD after §5.3."* → `feishu insert --mermaid`.
- *"Create a new doc called 'Genesis Day timeline' with the schedule we discussed."* → `feishu new`.

Claude decides when to call the skill based on intent — it's not gated on slash commands.

### 4.2 Slash commands (explicit)

For when David wants to be precise:

| Slash | Action |
|---|---|
| `/feishu-read <url>` | Pull doc content into conversation as markdown |
| `/feishu-write <url>` | Replace entire doc content (with snapshot) |
| `/feishu-new <title>` | Create a new docx; returns URL |
| `/feishu-append <url>` | Append to end of doc |
| `/mermaid` | Insert a mermaid diagram block; if a URL is known from context, inserts there, else pastes into current conversation for later placement |
| `/feishu-snapshot <url>` | Manual snapshot before risky work |
| `/feishu-restore <url>` | Roll back to latest snapshot |

### 4.3 Skill invocation

Invoked via Claude Code's `Skill` tool: `skill: "feishu", args: "<subcommand> [flags]"`. The `SKILL.md` manifest contains trigger guidance so Claude auto-invokes on intent match.

## 5. Operations (CLI subcommands)

All operations are exposed by a single Python CLI at `~/.claude/skills/feishu/bin/feishu`. Claude invokes the CLI via Bash; the CLI handles auth + API calls + all the gotchas from `block-reference.md`.

| Subcommand | Inputs | Outputs | Destructive? |
|---|---|---|---|
| `read <url>` | Feishu URL (wiki or docx) | Stdout: markdown with image & mermaid source preserved | No |
| `write <url> --from <md-path-or-stdin>` | URL + markdown | JSON: `{snapshot_id, blocks_created, url}` | **Yes** — auto-snapshots first |
| `new --title "..." [--parent-wiki <node-token>] [--from <md>]` | Title, optional wiki parent, optional content | JSON: `{doc_id, url}` | No |
| `append <url> --from <md>` | URL + content | JSON: `{blocks_appended}` | No (additive) |
| `insert <url> --after <block-id> --from <md>` | URL + anchor + content | JSON: `{blocks_inserted}` | No (additive) |
| `patch <url> --block <block-id> --content "new text"` | Specific block | JSON: `{ok: true}` | **Yes** — auto-snapshots first |
| `mermaid <url> [--after <block-id>] --source "..."` | URL + mermaid source | JSON: `{block_id}` | No |
| `snapshot <url>` | URL | JSON: `{snapshot_id, path}` | No |
| `restore <url> --snapshot <id>` | URL + snapshot ID | JSON: `{restored: true}` | **Yes** — creates a secondary snapshot before restore |
| `list-snapshots <url>` | URL | JSON array of `{id, timestamp, block_count, size}` | No |

## 6. Architecture

```mermaid
flowchart LR
  Claude["Claude (main conversation)"]
  CLI["feishu CLI<br/>(Python, stdio)"]
  Lib["lib/"]
  Cache["~/.claude/skills/feishu/<br/>snapshots/"]
  LarkAuth["~/Library/Application Support/<br/>lark-mcp-nodejs/storage.json"]
  Feishu["Feishu OpenAPI<br/>open.feishu.cn"]

  Claude -->|Bash: feishu <cmd>| CLI
  CLI --> Lib
  Lib -->|AES-decrypt| LarkAuth
  Lib -->|REST| Feishu
  CLI -->|write .json| Cache
```

### 6.1 File layout

```
~/.claude/skills/feishu/
├── SKILL.md                    # skill manifest (Claude auto-loads)
├── spec.md                     # this doc (copy)
├── block-reference.md          # block type map + gotchas (from research agent)
├── bin/
│   └── feishu                  # main CLI, `python3 -m feishu_skill` shim
├── feishu_skill/               # python package
│   ├── __init__.py
│   ├── __main__.py             # CLI entry, argparse dispatcher
│   ├── auth.py                 # keychain token decrypt + refresh
│   ├── api.py                  # thin requests wrapper with error handling
│   ├── url_resolve.py          # wiki_token <-> docx_id, URL parsing
│   ├── md_parser.py            # markdown → block tree (mistune AST walker)
│   ├── doc_reader.py           # blocks → markdown (for read command)
│   ├── ops/
│   │   ├── read.py
│   │   ├── write.py            # full replace w/ snapshot
│   │   ├── create.py
│   │   ├── append.py
│   │   ├── insert.py
│   │   ├── patch.py
│   │   ├── mermaid.py
│   │   └── snapshot.py
│   └── fixups.py               # strip_block(), the 13 gotcha fixers
├── snapshots/                  # JSON dumps, keyed by doc_id + timestamp
│   └── <doc_id>/
│       └── 2026-04-10T20-45-12.json
└── tests/
    └── fixtures/
        └── terminal-ux-prd-v3.md  # the actual PRD, as acceptance test
```

### 6.2 Auth strategy

Reuse the lark-mcp cached OAuth user token:

1. Decrypt `~/Library/Application Support/lark-mcp-nodejs/storage.json` with the AES-256-CBC key from macOS Keychain (`security find-generic-password -s lark-mcp -w`).
2. Extract `tokens.<access_token>.token` — the current access token.
3. Check `expiresAt` (unix seconds). If within 5 minutes of expiry, use the `refreshToken` to mint a new one via `/open-apis/authen/v2/oauth/token`.
4. On auth failure, print a clear message telling David to run `lark-mcp login ...` with the documented scopes (see `reference_lark_mcp.md`).

This avoids asking David to re-auth or manage a separate credentials file.

### 6.3 MD → blocks strategy

**Hybrid approach** (decided based on research):

1. **Primary path:** Let Feishu's own `docx.builtin.import` API convert markdown to blocks. Feishu handles tables, lists, headings, rich text formatting correctly out of the box.
2. **Post-process pass** on the imported temp doc:
   - **Images:** The importer creates Image blocks (type 27) with placeholder tokens. Walk the temp doc in document order, match to markdown `![alt](path)` references in order, upload each local file to `drive/v1/medias/upload_all` with `parent_type=docx_image, parent_node=<target_doc>, extra={"drive_route_token":"<target_doc>"}`, patch the image block's token.
   - **Mermaid:** The importer treats ` ```mermaid ` as a plain Code block (type 14, language=PlainText). Detect these by scanning the first line for mermaid keywords (`flowchart`, `graph`, `stateDiagram`, etc.) OR by matching against mermaid sources extracted from the original markdown in order. Replace the Code block with an AddOn block (type 40, `component_type_id: blk_mermaid`, `record: '{"code":"<source>"}'`).
   - **Table fixups:** Strip `table.cells` (server-returned only) and `table.property.merge_info` (rejected on create — see gotcha #5).
3. **Copy the fixed-up block tree** from the temp doc into the target doc using `documentBlockDescendant.create`, batched at ≤900 blocks per call (server limit is 1000, keep a safety margin).
4. **Delete the temp doc** after successful copy.

**Why not a pure-Python markdown parser?** Feishu's importer correctly handles all the finicky bits (nested lists, multi-paragraph quotes, inline styling, fenced code) and its output is already a valid block tree. Writing those from scratch would duplicate its logic and break on the edges. The post-process pass is a thin correction layer for the two things Feishu's importer can't handle locally (local images, mermaid native conversion).

### 6.4 Blocks → MD strategy

Reverse of above:

1. List all blocks via `documentBlock.list` with pagination.
2. Build a tree from parent/child references.
3. Walk the tree in document order, emit markdown for each block type per the mapping in §2 of `block-reference.md`.
4. **Mermaid AddOns** (type 40 `blk_mermaid`) → decode `add_ons.record` JSON, emit ` ```mermaid\n<code>\n``` `.
5. **Image blocks** → emit `![](feishu://<file_token>)` (or optionally download the image to a tmp dir and emit a local path — flag-gated, off by default to keep `~/` clean).
6. **Tables** → reconstruct cell order from row_size/column_size, emit markdown table.
7. **Rich text** → walk `elements[]`, emit markdown with style markers.

### 6.5 Snapshot format

Before any destructive operation, dump the doc state to:
```
~/.claude/skills/feishu/snapshots/<doc_id>/<iso-timestamp>.json
```

Snapshot content:
```json
{
  "doc_id": "YOUR_DOCX_TOKEN",
  "url": "https://yourdomain.feishu.cn/docx/...",
  "timestamp": "2026-04-10T20-45-12Z",
  "blocks": [<raw GET /blocks response>],
  "metadata": {
    "title": "...",
    "block_count": 205
  }
}
```

Restore replays by:
1. Reading the snapshot
2. Snapshotting current state (safety)
3. Deleting current children
4. Recreating blocks via `descendant.create` with the same fixups

Snapshots are append-only. Cleanup is manual for v1 (document in SKILL.md); v2 can add TTL.

## 7. Block fidelity matrix

| Markdown feature | Feishu block | Fidelity | Notes |
|---|---|---|---|
| `# H1` … `###### H6` | Heading1-6 (type 3-8) | 1:1 | H7-9 exist in Feishu but aren't in markdown |
| Paragraph | Text (2) | 1:1 | |
| `**bold**`, `*italic*`, `~~strike~~`, `` `code` ``, `[text](url)` | `text_element_style` flags on `text_run` | 1:1 | |
| `<u>underline</u>` | `text_element_style.underline` | 1:1 | HTML passthrough |
| `- bullet` | Bullet (12) | 1:1 | |
| `1. ordered` | Ordered (13) | 1:1 | |
| `- [ ]` / `- [x]` | Todo (17) | 1:1 | |
| `> quote` (single para) | Quote (15) | 1:1 | |
| `> quote` (multi para) | QuoteContainer (34) | 1:1 | |
| ` ```lang ` code block | Code (14) + language enum | 1:1 for mapped langs; PlainText fallback | |
| ` ```mermaid ` | **AddOn (40) `blk_mermaid`** | 1:1 editable | Post-process, not importer default |
| `\| t \| a \| b \|` table | Table (31) + TableCell (32) | 1:1 | `merge_info` stripped — no merged cells on create |
| `---` / `***` divider | Divider (22) | 1:1 | |
| `![alt](local/file.png)` | Image (27) + upload | 1:1 | PNG/JPG/GIF/WebP |
| `![alt](https://...)` | Image (27) + download + upload | 1:1 | v1 supports both local and remote |
| `[text](url)` inline link | `text_run.text_element_style.link` | 1:1 | |
| Bare URL | LinkPreview (48) | 1:1 | Feishu unfurls |
| `> [!NOTE]` GFM callout | Callout (19) container | Partial | Color mapping approximate |
| Footnotes | Text with superscript marker | Degraded | v2 target |
| Definition lists | Text blocks with bold term | Degraded | Markdown spec ambiguous anyway |
| HTML passthrough (beyond `<u>`, `<br>`) | Text | Degraded | Warn |

## 8. Error handling & rollback

| Error class | Behavior |
|---|---|
| Auth failure (token expired, bad scopes) | Print clear message with `lark-mcp login ...` command; exit 2 |
| URL parse failure (not a Feishu URL) | Exit 3 with explanation |
| Import task failure (Feishu can't parse markdown) | Exit 4 with Feishu's error; no destructive action taken |
| Upload failure (image) | Continue but warn; image block gets a placeholder + alt text |
| Mermaid AddOn create failure on specific block | Fall back to Code block (14) with language=Markdown; warn |
| Batch descendant.create failure mid-way | **Trigger automatic rollback** from snapshot; exit 5 |
| Kill signal / crash | Next invocation detects incomplete op via lock file, offers rollback |

Every operation that modifies a doc acquires a lock file at `~/.claude/skills/feishu/snapshots/<doc_id>/.lock` during the operation. Stale locks (> 5 min) are auto-cleared on the next run with a warning.

## 9. Testing strategy

### 9.1 Acceptance test (the one that matters)

**The Terminal UX PRD v3 must fully port** to `https://yourdomain.feishu.cn/wiki/YOUR_WIKI_TOKEN` with:
- All 21 local figma-export images visible and correctly placed
- Both mermaid diagrams (flowchart + stateDiagram) as editable `blk_mermaid` AddOns
- All 16 markdown tables as native Feishu tables
- Rich text formatting (bold, italic, inline code, links) preserved
- Section numbering and headings intact

The fixture is `/path/to/your/fixture.md`. The skill is "done" when `feishu write <url> --from <that md>` succeeds with no warnings.

### 9.2 Unit tests

- `md_parser.py`: fixture markdown → expected block tree
- `fixups.py`: each of the 13 gotchas has a test case that would fail without the fix
- `url_resolve.py`: wiki URL → docx_id, docx URL → docx_id, invalid URLs

### 9.3 Smoke tests

After every destructive change in the CLI, re-read the target doc and verify:
- Block count matches expected
- First / last blocks match expected content
- No block_type 999 (undefined) appeared

## 10. Out of scope for v1 (roadmap)

- **v2:** Read command with full markdown fidelity (v1 read is best-effort — may drop some formatting on round-trip)
- **v2:** `feishu edit <url> --section "Error states"` — find heading, patch just that section
- **v2:** Bitable support for OKRs / Genesis tracking
- **v3:** Multi-doc session state (remember which docs are "open" across invocations)
- **v3:** Concurrent edit detection (warn if doc changed since last read)
- **v4:** Collaborator awareness (show Mika's comments when reading)

## 11. Open questions

| # | Q | Pending decision by |
|---|---|---|
| Q1 | Should the skill reach into Feishu wiki and modify a wiki node's underlying docx, or only work on the docx directly? (Current plan: wiki URLs resolve to docx_id via `wiki.v2.space.getNode`, then operate on the docx.) | Implementation — default yes, no user decision needed |
| Q2 | Should snapshots be kept forever or auto-cleaned after N days? | David — default: keep forever, cleanup is manual |
| Q3 | If David asks for a "new doc", where does it land? Drive root? A specific wiki space? Configurable? | David — default: drive root unless `--parent-wiki` passed |
| Q4 | Rich-text mermaid fallback: if `blk_mermaid` AddOn fails to render for some reason, should we rasterize via kroki as a safety net, or just fail? | David — default: fail (editable > rendered) |

## 12. Implementation plan

This spec is split into ~5 agent tasks that can run in parallel after sign-off:

1. **Agent A — auth + api + url_resolve.** Owns `auth.py`, `api.py`, `url_resolve.py`. Deliverable: library you can `import feishu_skill` and authenticate against Feishu.
2. **Agent B — md_parser + fixups.** Owns `md_parser.py`, `fixups.py`, the hybrid importer-then-post-process pipeline. Deliverable: given a md file and a target doc_id, produce a ready-to-post descendants payload with all 13 gotchas handled.
3. **Agent C — ops + CLI.** Owns `__main__.py`, `ops/*.py`. Depends on A and B. Deliverable: working `feishu` CLI with all subcommands.
4. **Agent D — doc_reader + snapshot.** Owns `doc_reader.py`, `snapshot.py`. Deliverable: read/write JSON snapshots and reverse-convert blocks to markdown.
5. **Agent E — SKILL.md + tests.** Owns the skill manifest, acceptance test runner, fixture wiring. Deliverable: `Skill` tool can invoke the skill; running it against the Terminal PRD fixture passes.

Each agent gets a self-contained prompt with context from this spec. They run in parallel and hand off artifacts via the file layout in §6.1.

---

## Sign-off checklist (for David before implementation)

- [ ] Goals in §2 match what you want
- [ ] Operations in §5 cover your workflows
- [ ] §6.3 hybrid approach (Feishu importer + post-process) is acceptable vs. a pure-Python parser
- [ ] §7 fidelity matrix — any features you need that I marked "degraded" or "v2"?
- [ ] §11 open questions — answers or accept the defaults?
- [ ] Skill name `feishu` OK, or prefer something else?
