# Feishu Docx Block Reference (for the `feishu` skill)

Source: experimental probing + Zod schema in
`/opt/homebrew/lib/node_modules/@larksuiteoapi/lark-mcp/dist/mcp-tool/tools/en/gen-tools/zod/docx_v1.js`
(`docxV1DocumentBlockDescendantCreate`, line 9568; descendant block schema, line 11700-13497).
Tested against `yourdomain.feishu.cn` on 2026-04-10 with user OAuth token.

---

## 1. Mermaid support — VERDICT: AddOn (block_type 40), `blk_mermaid` component

Tested four candidates against `POST /docx/v1/documents/:id/blocks/:id/descendant`:

| Approach | Result |
|---|---|
| Markdown import of ` ```mermaid ` fenced block | Becomes a plain **Code block (type 14)** with no language set. NOT auto-converted. |
| `block_type: 21` (Diagram) with `diagram.diagram_type: "mermaid"` | `9499 Invalid parameter type in json: diagram_type` |
| `block_type: 21` (Diagram) with `diagram.diagram_type: 1/2/3` (int) | `1770029 block not support to create` |
| **`block_type: 40` (AddOn) `add_ons.component_type_id: "blk_mermaid"` `record: '{"code":"<mermaid src>"}'`** | **`code: 0` SUCCESS — block created and listed back with content intact** |

### Working create body

```json
{
  "index": 0,
  "children_id": ["tmp_mermaid_1"],
  "descendants": [{
    "block_id": "tmp_mermaid_1",
    "block_type": 40,
    "add_ons": {
      "component_type_id": "blk_mermaid",
      "record": "{\"code\":\"flowchart LR\\n  A --> B\\n  B --> C\"}"
    }
  }]
}
```

Key facts:
- `record` is a **JSON-encoded string** (not a nested object). Inside it: `{"code": "<mermaid source>"}`.
- Source is stored as **plain text**, not rasterized. The user can edit it inline in the Feishu UI.
- `component_id` is server-assigned (return value), do NOT set on create.
- The bare `add_ons: {component_type_id: "blk_mermaid"}` (no record) also creates successfully — round-trips as `record: "null"` (literal string). Use this for an empty placeholder; otherwise always pass `record`.
- Test doc: https://yourdomain.feishu.cn/docx/EXAMPLE_DOCX_TOKEN (2 mermaid AddOns visible). Visually verify if the user reports rendering issues — `blk_mermaid` is the public component_type_id Feishu uses for the native Mermaid AddOn shipped 2024-25.

> Recommendation: replace the `kroki → upload PNG → image block (27)` mermaid path in `lark_replace_doc.py` with `block_type 40 + blk_mermaid` for editable diagrams. Keep the kroki fallback for environments where the AddOn fails to render.

---

## 2. Block type map (1–52, markdown-relevant only)

`block_type` is an integer. Required fields shown as `field: type`. All fields are JSON-encoded inside the descendant object alongside `block_type`.

| # | Name | MD equivalent | Required field(s) on create | Notes |
|---|------|---------------|------------------------------|-------|
| 1 | Page | (root) | n/a — server creates one per doc | Don't try to create. Returned as the doc's root block. |
| 2 | Text | paragraph | `text.elements: []` | `text.style.align/folded/indentation_level` optional. |
| 3 | Heading1 | `#` | `heading1.elements: []` | Style same shape as Text. |
| 4 | Heading2 | `##` | `heading2.elements: []` | |
| 5 | Heading3 | `###` | `heading3.elements: []` | |
| 6 | Heading4 | `####` | `heading4.elements: []` | |
| 7 | Heading5 | `#####` | `heading5.elements: []` | |
| 8 | Heading6 | `######` | `heading6.elements: []` | |
| 9 | Heading7 | (none) | `heading7.elements: []` | MD only goes to 6; map h7-9 → text. |
| 10 | Heading8 | (none) | `heading8.elements: []` | |
| 11 | Heading9 | (none) | `heading9.elements: []` | |
| 12 | Bullet | `- item` | `bullet.elements: []` | Each list item is its own block. Indent via parent/child, NOT `indentation_level`. |
| 13 | Ordered | `1. item` | `ordered.elements: []` | Same as bullet; numbering is server-side. |
| 14 | Code | ` ```lang ` | `code.elements: []` | `code.style.language` is integer enum (1=PlainText … 75=TOML). **No "Mermaid" value** — see §1. `code.style.wrap: bool` optional. |
| 15 | Quote | `>` | `quote.elements: []` | Single-paragraph quote. For multi-paragraph use type 34. |
| 17 | Todo | `- [ ]` / `- [x]` | `todo.elements: []` + `todo.style.done: bool` | |
| 19 | Callout | `> [!NOTE]` (GFM) | `callout` object (all optional: `background_color`, `border_color`, `text_color` ints) | Container — actual text goes in child Text blocks. |
| 22 | Divider | `---` | `divider: {}` | Empty object — just the marker. |
| 23 | File | (linked file) | `file: {}` (or `{view_type: 1\|2}`) | File content is uploaded separately; descendant.create only declares the block. The actual file_token is set via the **media upload + block patch** flow, OR the inline `file_token` element on a text run. |
| 24 | Grid | (none, columns) | `grid.column_size: int` | Container; children must be type 25 (GridColumn). |
| 25 | GridColumn | (none) | `grid_column: {}` | Lives only inside a Grid. |
| 26 | Iframe | (HTML iframe) | `iframe.component: {iframe_type: int, url: string}` | iframe_type 1=Bilibili, 8=Figma, 99=Other. |
| 27 | Image | `![](url)` | `image: {}` (empty on create) | **The `token` is set via a separate flow:** create empty image block → upload via `drive/v1/medias/upload_all` with `parent_type=docx_image`, `parent_node=<doc_id>` → patch the block with `image.token` + optional `width`/`height`/`align`/`caption`. The current `lark_replace_doc.py` cheats by setting `image.token` directly on create and it works because the upload happened first with the same parent_node. |
| 31 | Table | `\| a \| b \|` | `table.property: {row_size: int, column_size: int}` | `column_width`, `header_row`, `header_column` optional. **`merge_info` is in the schema but is REJECTED in practice — strip it (see Gotchas).** Children must be type 32 (TableCell), exactly `row_size * column_size` of them, in row-major order. |
| 32 | TableCell | (none) | `table_cell: {}` | Children inside are Text blocks (type 2) for the cell content. |
| 33 | View | (none) | `view: {}` | Synced-block view container. Skip for MD port. |
| 34 | QuoteContainer | `>` (multi-line) | `quote_container: {}` | Container; children are normal blocks (Text, Code, etc.). Use this for multi-paragraph quotes instead of type 15. |
| 40 | AddOns | (mermaid, see §1) | `add_ons.component_type_id: string` | `record` is a JSON string (the addon's payload). Other component_type_ids may exist for other native widgets — `blk_mermaid` is the only one verified here. |
| 48 | LinkPreview | bare URL line | `link_preview: {url: string, url_type: "MessageLink"\|"Undefined"}` | Native link unfurl. For ordinary `[text](url)` use a text run with `link.url`. |

### Block types with NO markdown equivalent (do not handle)

These exist in the enum but a markdown porter should not emit them. List as no-op / convert to plain text + warning if encountered:

`18 Bitable`, `20 ChatCard`, `21 Diagram` (cannot be created at all — see §1), `28 ISV`, `29 Mindnote`, `30 Sheet`, `35 Task`, `36 Okr`, `37 OkrObjective`, `38 OkrKeyResult`, `39 OkrProgress`, `41 JiraIssue`, `42 WikiCatalog`, `43 Board`, `44 Agenda`, `45 AgendaItem`, `46 AgendaItemTitle`, `47 AgendaItemContent`, `49 SourceSynced`, `50 ReferenceSynced`, `51 SubPageList`, `52 AITemplate`, `999 Undefined`.

---

## 3. Image upload flow

```mermaid
sequenceDiagram
  Skill->>Drive: POST /drive/v1/medias/upload_all
  Note over Skill,Drive: parent_type=docx_image<br/>parent_node=<target_doc_id><br/>extra={"drive_route_token":"<target_doc_id>"}
  Drive-->>Skill: {file_token}
  Skill->>Docx: POST /docx/.../descendant
  Note over Skill,Docx: block_type=27,<br/>image: {token, width, height, scale}
  Docx-->>Skill: {block_id}
```

### Upload endpoint
- `POST https://open.feishu.cn/open-apis/drive/v1/medias/upload_all`
- multipart/form-data fields:
  - `file_name` (string) — basename
  - `parent_type` = `"docx_image"`
  - `parent_node` = the **target docx_id** (NOT the temp doc)
  - `size` = byte length
  - `file` = file bytes with mime (e.g. `image/png`)
  - `extra` = `'{"drive_route_token":"<target_docx_id>"}'` — **required** when `parent_type=docx_image`
- Response: `data.file_token`

### Constructing the image block

```json
{
  "block_type": 27,
  "image": {
    "token": "<file_token from upload>",
    "width": 800,
    "height": 600,
    "scale": 1,
    "align": 1,
    "caption": {"content": "optional caption"}
  }
}
```

- **`token` is required** for the image to render (otherwise you get a placeholder).
- `width`/`height` are **optional** — Feishu will infer them if omitted, but supplying them prevents reflow on first load. For PNGs, parse the IHDR (`png_dims()` in `lark_replace_doc.py`).
- `scale` defaults to 1; values <1 shrink.
- `align`: 1=Left, 2=Center, 3=Right.
- `caption.content` is optional plain text shown below the image.

### Strict-flow alternative (if direct `token` on create fails)
1. Create empty `{block_type: 27, image: {}}` and grab the returned `block_id`.
2. PATCH the block: `POST /docx/v1/documents/:doc_id/blocks/:block_id` with `{replace_image: {token: "..."}}` (note the `replace_image` action, not `image`).
3. Use this if the descendant flow rejects `image.token` on create. Current production script does NOT need this — direct create works because upload already pinned the token to the same `parent_node`.

---

## 4. Rich text — `elements[]` array

Every text-bearing block (Text, Heading1-9, Bullet, Ordered, Code, Quote, Todo, Callout's children, etc.) has an `elements: []` array of inline runs. Each element is **exactly one** of these wrappers:

| Wrapper | Purpose | Required fields |
|---|---|---|
| `text_run` | plain styled text | `content: string` |
| `mention_user` | `@user` | `user_id: string` (open_id by default; control via `params.user_id_type`) |
| `mention_doc` | doc link card | `token: string`, `obj_type: int` (1=Doc, 3=Sheet, 8=Bitable, 11=Mindnote, 12=File, 15=Slide, 16=Wiki, 22=Docx) |
| `reminder` | inline `@time` reminder | `create_user_id`, `expire_time`, `notify_time` |
| `file` | inline file chip | `file_token: string` |
| `inline_block` | inline reference | `block_id: string` |
| `equation` | LaTeX inline | `content: string` |

All wrappers accept the same nested `text_element_style` block:

```json
{
  "bold": true,
  "italic": true,
  "strikethrough": true,
  "underline": true,
  "inline_code": true,
  "background_color": 5,
  "text_color": 4,
  "link": {"url": "https://example.com"},
  "comment_ids": ["..."]
}
```

### Markdown → element mapping

| Markdown | Element |
|---|---|
| `**bold**` | `text_run` + `text_element_style.bold: true` |
| `*italic*` / `_italic_` | `text_run` + `text_element_style.italic: true` |
| `~~strike~~` | `text_run` + `text_element_style.strikethrough: true` |
| `<u>under</u>` | `text_run` + `text_element_style.underline: true` |
| `` `code` `` | `text_run` + `text_element_style.inline_code: true` |
| `[text](url)` | `text_run` with `content: "text"` and `text_element_style.link: {url: "url"}` |
| `@user` (skill-resolved) | `mention_user` with `user_id` |
| `$E=mc^2$` | `equation` with `content: "E=mc^2"` |

### Color enums (text_element_style)

`text_color`: `1 Pink, 2 Orange, 3 Yellow, 4 Green, 5 Blue, 6 Purple, 7 Gray`

`background_color`: `1 LightPink, 2 LightOrange, 3 LightYellow, 4 LightGreen, 5 LightBlue, 6 LightPurple, 7 LightGray, 8 DarkPink, 9 DarkOrange, 10 DarkYellow, 11 DarkGreen, 12 DarkBlue, 13 DarkPurple, 14 DarkGray, 15 DarkSlightGray`

> Note: Callout's own `background_color` uses a DIFFERENT enum (1 LightRed, 2 LightOrange…), and block-level `style.background_color` (Text, Heading*, Bullet, Ordered, Code, Quote, Todo) uses string enums (`LightGrayBackground`, `LightRedBackground`, … `DarkPurpleBackground`). Don't mix them up.

### Multi-style runs

To bold-and-link a phrase, set multiple flags on the same `text_element_style`:

```json
{"text_run": {
  "content": "click here",
  "text_element_style": {"bold": true, "link": {"url": "https://x"}}
}}
```

To mix styles within one paragraph, emit multiple `text_run` elements in the same `elements` array.

---

## Known gotchas (every "list returns X but create rejects X" issue)

| Field | Returned by `GET /blocks` | Accepted by `POST .../descendant` | Workaround |
|---|---|---|---|
| `parent_id` | yes | NO — silently ignored or rejects | Strip before re-posting (already in `strip_block`). |
| `comment_ids` (block-level) | yes | NO | Strip. |
| `revision_id` | yes | NO | Strip. |
| `block_id` | yes | yes (treated as temporary id, server reassigns) | Keep, but use as `temporary_block_id` only. |
| `table.cells` | yes (array of TableCell block_ids) | NO — error 1770003 / parameter error | Strip; child cells go in the `descendants` array as separate blocks. |
| `table.property.merge_info` | yes (when cells were merged in the UI) | NO — listed in zod schema but the API rejects it on create. Confirmed by current `lark_replace_doc.py` workaround at line 207-208 | Strip. Merging cells must be done via a separate `documentBlock.patch` after create. |
| `block_type: 21` (Diagram) | yes (when present in source) | NO — `1770029 block not support to create` regardless of payload shape | Convert to AddOn 40 (mermaid) or to image (27). |
| `code.style.language: <Mermaid>` | n/a | NO — Mermaid not in language enum | Use AddOn 40 + `blk_mermaid` (see §1). |
| `image.token` set on create with token from a DIFFERENT parent_node | n/a | rejects (cross-doc tokens are scoped) | Always upload with `parent_node=<target_doc>`, never the temp doc. |
| `text_element_style` with `bold:false`, `italic:false`, etc. (defaults) | listed endpoint returns these explicitly | accepted but bloats payload | Optional cleanup: strip falsy default styles to halve payload size. |
| `add_ons.component_id` set on create | yes (server-populated) | accepted but ignored — server reassigns | Don't set; let server populate. |
| `add_ons.record: "null"` (string) | yes (when no record set) | accepted | Cosmetic; if stripped, record stays null. |
| Top-level `children: [block_id, ...]` array | yes | accepted only when those ids are also in `descendants` | Tree must be self-contained per request. |
| `index` outside `[0, current_child_count]` | n/a | rejects | Always clamp. |
| Batch > ~1000 descendants | n/a | server timeout / rejects | Current script caps at 900; keep that. |
| `code.elements` containing more than one `text_run` per element object | yes (as separate elements) | accepted | Each `elements[]` item is one wrapper; don't try to nest multiple wrappers in one element. |

---

## Quick reference: minimal valid descendant payloads

```json
// Paragraph
{"block_type": 2, "text": {"elements": [{"text_run": {"content": "Hello"}}]}}

// H1
{"block_type": 3, "heading1": {"elements": [{"text_run": {"content": "Title"}}]}}

// Bullet item
{"block_type": 12, "bullet": {"elements": [{"text_run": {"content": "Item"}}]}}

// Code block (Python)
{"block_type": 14, "code": {
  "style": {"language": 49, "wrap": false},
  "elements": [{"text_run": {"content": "print('hi')"}}]
}}

// Divider
{"block_type": 22, "divider": {}}

// Image (token from prior upload)
{"block_type": 27, "image": {"token": "boxXYZ", "width": 800, "height": 600, "scale": 1}}

// Table 2x2 (parent only — must also send 4 TableCell descendants as children)
{"block_type": 31, "table": {"property": {"row_size": 2, "column_size": 2, "header_row": true}}}

// Mermaid diagram (AddOn) — see §1
{"block_type": 40, "add_ons": {
  "component_type_id": "blk_mermaid",
  "record": "{\"code\":\"flowchart LR\\n  A --> B\"}"
}}

// Quote container (children = normal blocks)
{"block_type": 34, "quote_container": {}}
```
