---
name: feishu
description: Read and write Feishu (Lark) docx documents from the conversation. Replaces, appends, patches, or reads Feishu doc content with full rich-text fidelity including tables, mermaid diagrams, images, and inline formatting. Use whenever the user shares a feishu.cn/docx/ or feishu.cn/wiki/ URL and asks to read, edit, or port content into it, or when the user asks for output to land "in Feishu" instead of as a local markdown file. Trigger phrases include "port md to feishu", "write to the feishu doc", "read the feishu doc at <URL>", "update the feishu section on X", "append to that feishu doc", "make a new feishu doc", or any request where the user wants a PRD/report/spec delivered directly into Feishu instead of as a .md file.
---

# feishu

Turns Feishu into the primary working surface for docs instead of local `.md` files. Writes markdown to Feishu docx with full fidelity (headings, tables, native editable mermaid, images, rich text), reads Feishu docx back as markdown, and supports block-level edits with automatic snapshot/rollback.

## What this skill does

- Writes local markdown into a Feishu docx with full rich-text fidelity
- Reads any Feishu docx/wiki URL back into the conversation as markdown
- Patches individual blocks or appends/inserts content without rewriting the whole doc
- Creates new docx documents, optionally under a wiki parent
- Converts ` ```mermaid ` fences into native editable Feishu AddOn blocks (block_type 40, `blk_mermaid`), not rasterized images
- Snapshots the doc before every destructive operation and supports rollback

## When to invoke

Invoke this skill whenever any of the following is true:

- The user pastes a `feishu.cn/docx/...` or `feishu.cn/wiki/...` URL and wants to read, edit, or write to it
- The user says things like "port this to feishu", "write this into that feishu doc", "update the PRD doc on feishu", "append to the feishu doc", "make a new feishu doc called X", "what does the feishu doc at <URL> say", "replace the section on X in that feishu doc"
- The user asks for any PRD, spec, report, timeline, or long-form output to go "into feishu" instead of as a local `.md` file
- The user asks for a mermaid diagram to be inserted into a known Feishu doc
- The user asks to roll back or snapshot a Feishu doc

Do NOT invoke this skill for:

- IM messaging (use the existing `lark` MCP preset)
- Bitable / Sheet / Mindnote / Board manipulation (v1 is docx-only)
- Local markdown rendering (this skill writes to Feishu, it doesn't render locally)

## Available operations

All operations run through a single CLI at `~/.claude/skills/feishu/bin/feishu` and emit JSON on stdout.

| Subcommand | Purpose |
|---|---|
| `read <url>` | Pull Feishu doc content back as markdown (images/mermaid sources preserved) |
| `write <url> --from <md>` | Replace entire doc content from a markdown file (auto-snapshots first) |
| `new --title "..." [--parent-wiki <node-token>] [--from <md>]` | Create a new docx and optionally seed with markdown |
| `append <url> --from <md>` | Append markdown to the end of a doc |
| `insert <url> --after <block-id> --from <md>` | Insert markdown after a specific block |
| `patch <url> --block <block-id> --content "..."` | Replace the content of a single block (auto-snapshots first) |
| `mermaid <url> [--after <block-id>] --source "..."` | Insert a native editable mermaid AddOn block |
| `snapshot <url>` | Manual snapshot of current doc state |
| `restore <url> --snapshot <id>` | Roll back to a snapshot (creates a safety snapshot first) |
| `list-snapshots <url>` | List all snapshots for a doc |

## Invocation

Use the Bash tool to call the CLI directly. Examples:

```bash
~/.claude/skills/feishu/bin/feishu write https://yourdomain.feishu.cn/wiki/YOUR_WIKI_TOKEN --from /path/to/your/fixture.md
```

```bash
~/.claude/skills/feishu/bin/feishu read https://yourdomain.feishu.cn/docx/YOUR_DOCX_TOKEN
```

```bash
~/.claude/skills/feishu/bin/feishu new --title "Genesis Day timeline" --from /tmp/schedule.md
```

```bash
~/.claude/skills/feishu/bin/feishu mermaid https://yourdomain.feishu.cn/wiki/ABC --after abcdef123 --source "flowchart LR\n  A --> B"
```

```bash
~/.claude/skills/feishu/bin/feishu restore https://yourdomain.feishu.cn/wiki/ABC --snapshot 2026-04-10T20-45-12Z
```

Parse the JSON from stdout. On non-zero exit, read stderr for the error message.

## Output format

- **Success:** JSON document on stdout, exit code 0. Common fields: `ok`, `url`, `doc_id`, `snapshot_id`, `snapshot_path`, `blocks_created`, `blocks_appended`, `blocks_inserted`, `images_uploaded`, `mermaids_converted`, `block_id`.
- **`read`:** emits raw markdown on stdout (not JSON), exit code 0.
- **Errors:** human-readable message on stderr; structured exit codes:
  - `2` — auth failure (token expired or missing scopes)
  - `3` — URL parse failure (not a recognizable Feishu URL)
  - `4` — import task failure (Feishu rejected the markdown)
  - `5` — mid-batch failure, rollback triggered from snapshot
  - `1` — generic error

## Known limitations (v1)

- **Docx only.** No Bitable, Sheet, Mindnote, or Board support.
- **No concurrent edit detection.** If a collaborator edited the doc between read and write, the write will overwrite their change. Always snapshot first; restore if needed.
- **Read is best-effort.** Round-tripping (`read` → `write`) may drop some formatting edge cases. Do not rely on read output being byte-identical.
- **Merged table cells are stripped on create.** Feishu's API rejects `merge_info` on creation; cells are flattened.
- **Footnotes, definition lists, exotic HTML passthrough** are degraded to plain text.
- **No Lark IM messaging** — use the existing `lark` MCP preset for chats.

## Critical rules

- **IMPORTANT:** Every destructive operation (`write`, `patch`, `restore`) auto-snapshots the target doc before making any change. Snapshots live at `~/.claude/skills/feishu/snapshots/<doc_id>/<iso-timestamp>.json`. If a write fails mid-batch, the CLI auto-rolls back from the snapshot.
- **IMPORTANT:** URL resolution handles both `feishu.cn/docx/<docx_id>` and `feishu.cn/wiki/<node_token>` forms. Wiki URLs are resolved to their underlying docx via `wiki.v2.space.getNode` before any operation.
- **IMPORTANT:** Mermaid code fences are converted to **native editable AddOn blocks** (block_type 40, `component_type_id: blk_mermaid`), never rasterized images. This lets David tweak diagrams in Feishu without coming back to Claude. If the AddOn create fails for a specific diagram, the CLI falls back to a plain Code block with language=Markdown and emits a warning.
- **IMPORTANT:** Auth uses the cached `lark-mcp` OAuth token decrypted from `~/Library/Application Support/lark-mcp-nodejs/storage.json`. On auth failure, tell the user to run `lark-mcp login` with the documented scopes (see `reference_lark_mcp.md` in memory).
- **IMPORTANT:** Never write intermediate `.md` files to `~/` as a side effect of a Feishu operation. The canonical source is the Feishu doc itself.
- **IMPORTANT:** After every destructive operation, confirm success by parsing the JSON result and reporting the snapshot path and URL back to the user — so rollback is always one command away.
