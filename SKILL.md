---
name: feishu
description: Read, create, and edit Feishu/Lark docx documents and docx-backed wiki pages, including tables, images, and native Mermaid. Use for requested Feishu document delivery and for expired Lark MCP authorization. Provides shared OAuth/API helpers for Base and Sheets; document commands accept docx/wiki URLs only.
---

# Feishu

Use the installed `bin/feishu` CLI. The shared installation is normally `~/.agents/skills/feishu`, available to Codex and Claude Code. Keep the user's existing Feishu document as the canonical artifact.

## Choose the operation

| Request | Operation |
|---|---|
| Read a docx or docx-backed wiki | `read <url>` |
| Add content to an existing document | `append <url> --from <md>` |
| Add content after a particular block | `insert <url> --after <block-id> --from <md>` |
| Change a particular text block | `patch <url> --block <block-id> --content "..."` |
| Create a document | `new --title "..." [--parent-wiki <token> | --parent-folder <token>] [--from <md>]` |
| Insert native Mermaid | `mermaid <url> [--after <block-id>] --source "..."` |
| Back up / inspect backups | `snapshot <url>` / `list-snapshots <url>` |
| Explicitly restore a chosen snapshot | `restore <url> --snapshot <id>` |
| Explicit full replacement or a new empty document | `write <url> --from <md>` |
| Verify existing authorization | `auth-check [--path /open-apis/...]` |
| Preview old temporary documents | `cleanup-temps [--include-legacy]` |
| Delete the reviewed temporary documents | `cleanup-temps --apply [--include-legacy]` |

`read` prints Markdown; other operations print JSON. Exit codes: 0 success, 1 general error, 2 authorization, 3 URL, 4 import, 5 rollback. Inspect warnings and read back changed blocks before reporting completion.

## Recover authorization first

1. On an expired or invalid Lark MCP token, run `bin/feishu auth-check`. This uses the existing login and renews it when needed; it prints no identity or credentials.
2. For a particular resource, pass a read-only OpenAPI path, for example `/open-apis/bitable/v1/apps/<app-token>/tables`. The command verifies access without printing the response body.
3. Retry the MCP read once. If that process still has stale state, continue through `FeishuClient.from_local_auth()` using the same authorized account. A newly started user-mode Lark MCP process needs `--oauth` to load and renew its cached login. Do not restart the user's app or widen scopes silently.
4. Ask for user intervention only when renewal fails, the intended cached account is ambiguous, or additional login/consent is required. Never request pasted content merely because the first MCP call failed.

`load_token()` serializes local refreshes, updates nested refresh metadata and `localTokens` references, and refuses to choose between ambiguous logins. Set `FEISHU_APP_ID` when multiple apps are configured. Do not print tokens, decrypted storage, or OAuth response bodies.

The authenticated API client retries a confirmed expired-user-token rejection once. Permission errors and unsupported identity types are not refreshed. Multipart uploads and uncertain write failures are not automatically replayed.

For Base/Sheets, prefer connected Lark tools. If they lack the operation or have stale authorization, use the shared Python client with the service's documented endpoints:

```python
from feishu_skill.api import FeishuClient
client = FeishuClient.from_local_auth()
data = client.get("/open-apis/bitable/v1/apps/<app-token>/tables", page_size=100)
```

The package must be importable from the installed skill directory. Base/Sheet content is not handled by the Markdown-to-docx converter. Preserve exact tables, ranges and fields, snapshot the targeted data before mutations, and refetch the affected records or cells afterward. IM messaging remains a separate Lark workflow and requires explicit send authorization.

## Preserve existing work

- Use block-level edits for existing documents. Full replacement destroys block identities, comments, image bindings and references. Use `write` only for an empty document or an explicit full rewrite.
- Read the affected blocks again immediately before mutation and compare with the snapshot. The CLI has no complete cross-user concurrency protection; stop if another edit overlaps the target.
- Snapshots do not guarantee lossless recovery. `restore` validates its target tree before deletion; image bindings and unsupported blocks can still need manual repair. Report the actual diff, warnings, document link and recovery snapshot after a destructive edit.
- Readback must verify content and preserved hierarchy. API success alone does not establish visual rendering; inspect the preview when layout or images matter and the user has authorized opening it.
- Automatic cleanup deletes only the temporary document created by that operation. Global cleanup is explicit, previews by default, and only selects exact skill temp names older than 24 hours. It skips unknown ages and non-document files.
- Keep temporary local artifacts in the user's designated output directory. Keep snapshots, tokens, private fixtures and cached folder references out of commits.

## Rich content

- Native Mermaid uses block type 40, component `blk_631fefbbae02400430b8f9f4`, and a JSON record containing `data`, `theme`, `view`. See [block-reference.md](block-reference.md). Refetch the created block and verify both the component ID and record. Mermaid source is not sent to public rendering services.
- Table widths use content measurements at creation time, with a 732 px target and 100 px minimum per column. Existing non-uniform widths are preserved. Update existing table properties only when requested.
- Local images must be uploaded after block creation with `parent_node=<image-block-id>`, then bound by `replace_image`. Refetch the binding and check the actual preview before claiming visual verification.
- Markdown import/readback is best-effort. Merged cells, complex embedded blocks, footnotes and HTML may not round-trip. Preserve unsupported existing content through scoped edits.

See [README.md](README.md) for installation, OAuth setup, diagnostics and tests. [spec.md](spec.md) records the original design; current code and this skill take precedence over its historical behavior.
