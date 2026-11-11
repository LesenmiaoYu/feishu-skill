"""Feishu blocks → markdown.

Exposes:
    list_all_blocks(client, doc_id) -> list[dict]
    blocks_to_markdown(blocks, *, client=None, include_image_urls=False) -> str
    block_elements_to_md(elements) -> str
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)

# Language enum (int → markdown fence tag). Sourced from
# docxV1DocumentBlockDescendantCreate Zod schema (docx_v1.js ~line 13209).
# Only a subset — unknowns yield empty string.
CODE_LANGUAGE_MAP: Dict[int, str] = {
    1: "",  # PlainText
    2: "abap",
    3: "ada",
    4: "apache",
    5: "apex",
    6: "assembly",
    7: "bash",
    8: "csharp",
    9: "cpp",
    10: "c",
    11: "cobol",
    12: "css",
    13: "coffeescript",
    14: "d",
    15: "dart",
    16: "delphi",
    17: "django",
    18: "dockerfile",
    19: "erlang",
    20: "fortran",
    21: "foxpro",
    22: "go",
    23: "groovy",
    24: "html",
    25: "htmlbars",
    26: "http",
    27: "haskell",
    28: "json",
    29: "java",
    30: "javascript",
    31: "julia",
    32: "kotlin",
    33: "latex",
    34: "lisp",
    35: "logo",
    36: "lua",
    37: "matlab",
    38: "makefile",
    39: "markdown",
    40: "nginx",
    41: "objectivec",
    42: "openedgeabl",
    43: "php",
    44: "perl",
    45: "postscript",
    46: "powershell",
    47: "prolog",
    48: "protobuf",
    49: "python",
    50: "r",
    51: "rpg",
    52: "ruby",
    53: "rust",
    54: "scala",
    55: "scheme",
    56: "scss",
    57: "sql",
    58: "swift",
    59: "shell",
    60: "tex",
    61: "tcl",
    62: "typescript",
    63: "typescript",
    64: "vbscript",
    65: "visualbasic",
    66: "xml",
    67: "yaml",
    68: "cmake",
    69: "diff",
    70: "gherkin",
    71: "graphql",
    72: "opengl",
    73: "openqasm",
    74: "solidity",
    75: "toml",
}

# Block-level style background color enum (string form)
# Not currently rendered in markdown, but documented here for reference.


def list_all_blocks(client, doc_id: str) -> List[Dict[str, Any]]:
    """Paginated fetch of all blocks in a docx.

    Uses page_size=500 and follows page_token until done.
    """
    path = f"/open-apis/docx/v1/documents/{doc_id}/blocks"
    blocks: List[Dict[str, Any]] = []
    page_token: Optional[str] = None
    while True:
        params: Dict[str, Any] = {"page_size": 500, "document_revision_id": -1}
        if page_token:
            params["page_token"] = page_token
        data = client.get(path, **params)
        items = (data or {}).get("items") or []
        blocks.extend(items)
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
        if not page_token:
            break
    return blocks


# ---------- rich text elements ----------

def _apply_styles(content: str, style: Optional[Dict[str, Any]]) -> str:
    """Wrap ``content`` with inline markdown markers per ``text_element_style``.

    Order (outer → inner): link, bold, italic, strikethrough, inline_code,
    underline. Underline uses HTML because markdown has no native syntax.
    """
    if not content:
        return content
    s = style or {}
    out = content

    # innermost first
    if s.get("underline"):
        out = f"<u>{out}</u>"
    if s.get("inline_code"):
        # Avoid wrapping empty
        out = f"`{out}`"
    if s.get("strikethrough"):
        out = f"~~{out}~~"
    if s.get("italic"):
        out = f"*{out}*"
    if s.get("bold"):
        out = f"**{out}**"
    link = s.get("link") or {}
    url = link.get("url") if isinstance(link, dict) else None
    if url:
        # Feishu URL-encodes link.url — decode for readability
        try:
            from urllib.parse import unquote
            url = unquote(url)
        except Exception:
            pass
        out = f"[{out}]({url})"
    return out


def _element_to_md(el: Dict[str, Any]) -> str:
    """Convert a single element wrapper to markdown."""
    if not isinstance(el, dict):
        return ""

    if "text_run" in el:
        run = el["text_run"] or {}
        content = run.get("content") or ""
        style = run.get("text_element_style") or {}
        return _apply_styles(content, style)

    if "mention_user" in el:
        mu = el["mention_user"] or {}
        uid = mu.get("user_id") or ""
        style = mu.get("text_element_style") or {}
        return _apply_styles(f"@{uid}", style)

    if "mention_doc" in el:
        md = el["mention_doc"] or {}
        token = md.get("token") or ""
        obj_type = md.get("obj_type") or 0
        title = md.get("title") or token
        style = md.get("text_element_style") or {}
        return _apply_styles(f"[{title}](feishu://{obj_type}/{token})", style)

    if "equation" in el:
        eq = el["equation"] or {}
        content = (eq.get("content") or "").rstrip("\n")
        return f"${content}$"

    if "file" in el:
        f = el["file"] or {}
        token = f.get("file_token") or ""
        return f"[file: {token}]"

    if "inline_block" in el:
        ib = el["inline_block"] or {}
        bid = ib.get("block_id") or ""
        return f"[inline_block: {bid}]"

    if "reminder" in el:
        return "[reminder]"

    # Unknown wrapper — stringify keys for debugging
    return ""


def block_elements_to_md(elements: List[Dict[str, Any]]) -> str:
    """Walk a text-bearing block's elements[] and emit inline markdown."""
    if not elements:
        return ""
    return "".join(_element_to_md(e) for e in elements)


# ---------- block rendering ----------

def _build_tree(blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Index blocks by id and determine roots."""
    by_id: Dict[str, Dict[str, Any]] = {}
    for b in blocks:
        bid = b.get("block_id")
        if bid:
            by_id[bid] = b

    # Find roots: type 1 (Page) or blocks whose parent_id is absent from by_id
    roots: List[str] = []
    for b in blocks:
        if b.get("block_type") == 1:
            roots.append(b["block_id"])
    if not roots:
        # Fallback: blocks with no parent in set
        for b in blocks:
            pid = b.get("parent_id")
            if not pid or pid not in by_id:
                roots.append(b["block_id"])
    return {"by_id": by_id, "roots": roots}


def _get_text_field(block: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    obj = block.get(key) or {}
    return obj.get("elements") or []


def _indent(md: str, prefix: str) -> str:
    """Prefix every line of md with prefix."""
    if not md:
        return md
    return "\n".join(prefix + line if line else prefix.rstrip() for line in md.split("\n"))


def _render_children(
    block_ids: List[str],
    by_id: Dict[str, Dict[str, Any]],
    depth: int,
    ctx: Dict[str, Any],
) -> List[str]:
    out: List[str] = []
    for bid in block_ids or []:
        b = by_id.get(bid)
        if not b:
            continue
        rendered = _render_block(b, by_id, depth, ctx)
        if rendered is not None:
            out.append(rendered)
    return out


def _render_block(
    block: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
    depth: int,
    ctx: Dict[str, Any],
) -> Optional[str]:
    bt = block.get("block_type")
    children = block.get("children") or []

    # Page — skip, render its children
    if bt == 1:
        parts = _render_children(children, by_id, depth, ctx)
        return "\n\n".join(p for p in parts if p)

    # Text (paragraph)
    if bt == 2:
        md = block_elements_to_md(_get_text_field(block, "text"))
        # children? Usually none, but render nested if any
        child_md = "\n\n".join(_render_children(children, by_id, depth + 1, ctx))
        if child_md:
            return md + ("\n\n" + child_md if md else child_md)
        return md

    # Headings H1-H6 (3-8)
    if bt in (3, 4, 5, 6, 7, 8):
        level = bt - 2
        key = f"heading{level}"
        md = block_elements_to_md(_get_text_field(block, key))
        head = f"{'#' * level} {md}".rstrip()
        child_md = "\n\n".join(_render_children(children, by_id, depth, ctx))
        return head + ("\n\n" + child_md if child_md else "")

    # H7-H9 → degrade to bold text
    if bt in (9, 10, 11):
        level = bt - 2
        key = f"heading{level}"
        md = block_elements_to_md(_get_text_field(block, key))
        return f"**{md}**"

    # Bullet
    if bt == 12:
        md = block_elements_to_md(_get_text_field(block, "bullet"))
        line = f"- {md}"
        child_lines = _render_children(children, by_id, depth + 1, ctx)
        if child_lines:
            child_md = "\n".join(child_lines)
            line = line + "\n" + _indent(child_md, "  ")
        return line

    # Ordered
    if bt == 13:
        md = block_elements_to_md(_get_text_field(block, "ordered"))
        line = f"1. {md}"
        child_lines = _render_children(children, by_id, depth + 1, ctx)
        if child_lines:
            child_md = "\n".join(child_lines)
            line = line + "\n" + _indent(child_md, "   ")
        return line

    # Code
    if bt == 14:
        code = block.get("code") or {}
        style = code.get("style") or {}
        lang_id = style.get("language") or 1
        lang = CODE_LANGUAGE_MAP.get(lang_id, "")
        content = block_elements_to_md(code.get("elements") or [])
        # Strip markdown styling from code content — raw text only
        raw = "".join(
            (e.get("text_run") or {}).get("content") or ""
            for e in (code.get("elements") or [])
            if isinstance(e, dict) and "text_run" in e
        )
        return f"```{lang}\n{raw}\n```"

    # Quote (single-paragraph)
    if bt == 15:
        md = block_elements_to_md(_get_text_field(block, "quote"))
        return "> " + md

    # Todo
    if bt == 17:
        todo = block.get("todo") or {}
        done = (todo.get("style") or {}).get("done")
        mark = "[x]" if done else "[ ]"
        md = block_elements_to_md(todo.get("elements") or [])
        line = f"- {mark} {md}"
        child_lines = _render_children(children, by_id, depth + 1, ctx)
        if child_lines:
            child_md = "\n".join(child_lines)
            line = line + "\n" + _indent(child_md, "  ")
        return line

    # Callout — container; render children as quoted content with callout header
    if bt == 19:
        child_parts = _render_children(children, by_id, depth + 1, ctx)
        body = "\n\n".join(p for p in child_parts if p)
        quoted = _indent(body, "> ") if body else ">"
        return "> [!NOTE]\n" + quoted

    # Divider
    if bt == 22:
        return "---"

    # Image
    if bt == 27:
        img = block.get("image") or {}
        token = img.get("token") or ""
        cap = ((img.get("caption") or {}).get("content")) or ""
        if ctx.get("include_image_urls") and ctx.get("client") and token:
            # v1: always pseudo-URL (data URIs too large)
            pass
        return f"![{cap}](feishu://{token})"

    # Table
    if bt == 31:
        return _render_table(block, by_id, depth, ctx)

    # TableCell — only reachable when rendering standalone; usually handled by table
    if bt == 32:
        child_parts = _render_children(children, by_id, depth + 1, ctx)
        return "\n\n".join(p for p in child_parts if p)

    # QuoteContainer — multi-paragraph quote
    if bt == 34:
        child_parts = _render_children(children, by_id, depth + 1, ctx)
        body = "\n\n".join(p for p in child_parts if p)
        return _indent(body, "> ") if body else ">"

    # AddOn (40) — mermaid or other component
    if bt == 40:
        ao = block.get("add_ons") or {}
        cid = ao.get("component_type_id") or ""
        record = ao.get("record")
        if cid in ("blk_mermaid", "blk_631fefbbae02400430b8f9f4"):
            # blk_631fefbbae02400430b8f9f4 = the real Feishu mermaid component
            # (source under "data"); blk_mermaid is a legacy id this skill once
            # wrote — it stores under "code" and does NOT render in Feishu.
            code = ""
            if record and record != "null":
                try:
                    obj = json.loads(record)
                    code = obj.get("data") or obj.get("code") or ""
                except Exception:
                    code = record
            return f"```mermaid\n{code}\n```"
        return f"<!-- unsupported addon: {cid} -->"

    # LinkPreview
    if bt == 48:
        lp = block.get("link_preview") or {}
        url = lp.get("url") or ""
        return url

    # Grid / GridColumn — render children concatenated
    if bt in (24, 25):
        child_parts = _render_children(children, by_id, depth, ctx)
        return "\n\n".join(p for p in child_parts if p)

    # File
    if bt == 23:
        f = block.get("file") or {}
        token = f.get("token") or ""
        name = f.get("name") or "file"
        return f"[{name}](feishu://{token})"

    # Iframe
    if bt == 26:
        ifr = ((block.get("iframe") or {}).get("component") or {})
        url = ifr.get("url") or ""
        return f"<iframe src=\"{url}\"></iframe>"

    # Unknown — comment
    return f"<!-- unsupported block_type {bt} -->"


def _render_table(
    block: Dict[str, Any],
    by_id: Dict[str, Dict[str, Any]],
    depth: int,
    ctx: Dict[str, Any],
) -> str:
    table = block.get("table") or {}
    prop = table.get("property") or {}
    rows = prop.get("row_size") or 0
    cols = prop.get("column_size") or 0
    header_row = prop.get("header_row")

    # Children are TableCell block_ids in row-major order (row 0 col 0, row 0 col 1, ...)
    children = block.get("children") or []
    # Alternative: table.cells is the server-returned array of cell block_ids
    if not children:
        children = table.get("cells") or []

    if not rows or not cols:
        return "<!-- empty table -->"

    def _cell_md(cell_id: str) -> str:
        cell = by_id.get(cell_id) or {}
        cell_children = cell.get("children") or []
        parts: List[str] = []
        for cid in cell_children:
            cb = by_id.get(cid)
            if not cb:
                continue
            r = _render_block(cb, by_id, depth + 1, ctx) or ""
            # Inline — collapse newlines, strip pipes
            r = r.replace("\n", " ").replace("|", "\\|").strip()
            if r:
                parts.append(r)
        return " ".join(parts)

    grid: List[List[str]] = []
    idx = 0
    for r in range(rows):
        row_cells: List[str] = []
        for c in range(cols):
            if idx < len(children):
                row_cells.append(_cell_md(children[idx]))
            else:
                row_cells.append("")
            idx += 1
        grid.append(row_cells)

    # Emit markdown
    if not grid:
        return "<!-- empty table -->"

    lines: List[str] = []
    if header_row:
        header = grid[0]
        body = grid[1:]
    else:
        header = [f"col {i + 1}" for i in range(cols)]
        body = grid

    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join(["---"] * cols) + " |")
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def blocks_to_markdown(
    blocks: List[Dict[str, Any]],
    *,
    client=None,
    include_image_urls: bool = False,
) -> str:
    """Flat block list → markdown string.

    Walks parent/child tree starting from Page blocks (or orphan roots).
    Unknown block types emit HTML comment markers rather than crashing.
    """
    if not blocks:
        return ""
    tree = _build_tree(blocks)
    by_id = tree["by_id"]
    roots = tree["roots"]
    ctx = {"client": client, "include_image_urls": include_image_urls}

    parts: List[str] = []
    for rid in roots:
        rb = by_id.get(rid)
        if not rb:
            continue
        md = _render_block(rb, by_id, 0, ctx)
        if md:
            parts.append(md)
    return "\n\n".join(parts).rstrip() + "\n"
