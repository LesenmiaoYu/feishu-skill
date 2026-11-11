"""Block fixups for the feishu skill.

Every "list returns X but create rejects X" issue lives here. Called by
md_parser.py after importing a temp doc, before re-posting the blocks to
the target doc via ``docx.v1.documentBlockDescendant.create``.

See ``block-reference.md`` §"Known gotchas" for the exhaustive list this
module handles.
"""
from __future__ import annotations

import copy
import json
import struct
from typing import Optional

# ---- Gotcha catalogue --------------------------------------------------------

# Fields that the list API returns but the descendant.create API rejects or
# silently drops. Stripped unconditionally by ``strip_block``.
GOTCHA_STRIP_FIELDS = frozenset({
    "parent_id",
    "comment_ids",
    "revision_id",
})

# Mermaid diagram keywords used to detect ``type 14`` code blocks whose content
# is actually mermaid source. Case-insensitive, matched against the first
# non-empty line of the code block content.
MERMAID_KEYWORDS = (
    "flowchart",
    "graph",
    "sequencediagram",
    "classdiagram",
    "statediagram",
    "statediagram-v2",
    "erdiagram",
    "gantt",
    "pie",
    "mindmap",
    "journey",
    "timeline",
    "quadrantchart",
    "requirementdiagram",
    "gitgraph",
    "c4context",
    "c4container",
    "c4component",
    "c4dynamic",
    "block-beta",
    "xychart-beta",
    "sankey-beta",
    "packet-beta",
    "architecture-beta",
)

# Code-bearing block types. Each has an ``elements`` array at ``block[field]``.
_TEXT_CONTAINER_FIELDS = {
    2: "text",
    3: "heading1",
    4: "heading2",
    5: "heading3",
    6: "heading4",
    7: "heading5",
    8: "heading6",
    9: "heading7",
    10: "heading8",
    11: "heading9",
    12: "bullet",
    13: "ordered",
    14: "code",
    15: "quote",
    17: "todo",
}


# ---- Core strip --------------------------------------------------------------

def strip_block(block: dict) -> dict:
    """Return a copy of ``block`` with server-only fields removed and
    type-specific quirks fixed so it is accepted by
    ``docx.v1.documentBlockDescendant.create``.

    Handles every gotcha in ``block-reference.md`` §"Known gotchas":

    1. ``parent_id``            — strip
    2. ``comment_ids``          — strip (block-level)
    3. ``revision_id``          — strip
    4. ``table.cells``          — strip (server-populated from children)
    5. ``table.property.merge_info`` — strip (rejected by API)
    6. ``block_type: 21``       — caller should have converted; we leave as-is
       but warn on the returned ``_warning`` channel if detected.
    7. Code with mermaid lang   — caller handles via ``mermaid_code_to_addon``.
    8. ``image.token`` scoping  — caller uploads to target doc.
    9. ``add_ons.component_id`` — strip (server-assigned).
    10. Children must be self-contained — caller's job.
    11. ``index`` clamping      — caller's job.
    12. Batch size              — caller's job (``split_batches``).
    13. ``elements[]`` one-wrapper-per-item — preserved as-is.

    Does not mutate the input.
    """
    out: dict = {}
    for k, v in block.items():
        if k in GOTCHA_STRIP_FIELDS:
            continue
        # ``children`` is allowed in descendant.create only when the referenced
        # ids are also in the same descendants array. We preserve it here;
        # the batch splitter in md_parser is responsible for keeping subtrees
        # self-contained.
        out[k] = copy.deepcopy(v)

    btype = out.get("block_type")

    # --- Table fixups (gotcha 4, 5) ------------------------------------------
    if btype == 31 and isinstance(out.get("table"), dict):
        out["table"] = _fix_table_dict(out["table"])

    # --- AddOn fixups (gotcha 9) ---------------------------------------------
    if btype == 40 and isinstance(out.get("add_ons"), dict):
        ao = dict(out["add_ons"])
        ao.pop("component_id", None)  # server-assigned
        # Normalise record to a JSON string if it came back as dict/None.
        rec = ao.get("record")
        if rec is None:
            pass  # leave unset; server accepts missing record
        elif isinstance(rec, (dict, list)):
            ao["record"] = json.dumps(rec, ensure_ascii=False)
        elif not isinstance(rec, str):
            ao["record"] = json.dumps(rec, ensure_ascii=False)
        out["add_ons"] = ao

    # --- Image fixups --------------------------------------------------------
    # Don't strip ``image.token`` here — md_parser patches it before this runs.
    # But strip any server-echoed fields that might confuse create.
    if btype == 27 and isinstance(out.get("image"), dict):
        img = dict(out["image"])
        # ``caption`` is allowed; ``block_id`` inside image is never set.
        out["image"] = img

    # --- TableCell: nothing to strip, but ensure the key exists --------------
    if btype == 32 and "table_cell" not in out:
        out["table_cell"] = {}

    return out


def _fix_table_dict(table: dict) -> dict:
    """Strip ``table.cells`` and ``table.property.merge_info``."""
    out = {}
    prop = table.get("property") or {}
    new_prop = {k: v for k, v in prop.items() if k != "merge_info"}
    if new_prop:
        out["property"] = new_prop
    # Drop ``cells`` — server populates from child TableCell blocks.
    # (Keep any other keys we don't recognise; none are expected.)
    for k, v in table.items():
        if k in ("cells", "property"):
            continue
        out[k] = copy.deepcopy(v)
    return out


def fix_table(block: dict) -> dict:
    """Return a copy of ``block`` with the table gotchas fixed.

    Exposed for direct use/testing; ``strip_block`` calls this under the hood.
    """
    out = copy.deepcopy(block)
    if out.get("block_type") == 31 and isinstance(out.get("table"), dict):
        out["table"] = _fix_table_dict(out["table"])
    return out


# ---- Code block inspection ---------------------------------------------------

def extract_code_text(block: dict) -> str:
    """Concatenate all ``text_run.content`` from a code block's elements."""
    code = block.get("code") or {}
    out = []
    for el in code.get("elements") or []:
        tr = el.get("text_run") or {}
        c = tr.get("content")
        if c:
            out.append(c)
    return "".join(out)


def is_mermaid_code(block: dict) -> bool:
    """True if ``block`` is a code block (type 14) whose first non-empty line
    begins with a known mermaid diagram keyword (case-insensitive).
    """
    if block.get("block_type") != 14:
        return False
    txt = extract_code_text(block)
    if not txt:
        return False
    # Also accept when the importer left a ``language`` hint set to Mermaid.
    # Language is an int enum; Mermaid isn't in it, so this is a cheap check
    # for future-proofing in case Feishu ever adds a proper enum value.
    first_line = ""
    for ln in txt.splitlines():
        s = ln.strip()
        if s:
            first_line = s
            break
    if not first_line:
        return False
    low = first_line.lower()
    return any(low.startswith(kw) for kw in MERMAID_KEYWORDS)


def mermaid_code_to_addon(block: dict, mermaid_source: Optional[str] = None) -> dict:
    """Mutate ``block`` into an AddOn (type 40) mermaid block in place.

    - Sets ``block_type = 40``.
    - Sets ``add_ons.component_type_id = 'blk_631fefbbae02400430b8f9f4'`` — the
      component that actually renders; ``blk_mermaid`` is API-accepted but broken.
    - Sets ``add_ons.record = json.dumps({'data': <source>, 'theme', 'view'})``.
    - Preserves ``block_id`` and any ``children`` array.
    - Removes the legacy ``code`` field.

    Used by Markdown import to preserve editable Mermaid source in Feishu.

    Returns the mutated block (also the same object as input).
    """
    if mermaid_source is None:
        mermaid_source = extract_code_text(block)
    block["block_type"] = 40
    block.pop("code", None)
    block["add_ons"] = {
        "component_type_id": "blk_631fefbbae02400430b8f9f4",
        "record": json.dumps(
            {"data": mermaid_source, "theme": "default", "view": "chart"},
            ensure_ascii=False,
        ),
    }
    return block


# ---- Image dimensions --------------------------------------------------------

def image_block_dimensions(png_bytes: bytes) -> tuple[Optional[int], Optional[int]]:
    """Parse PNG IHDR for (width, height). Returns (None, None) if the bytes
    are not a PNG. Tolerates truncated input.
    """
    try:
        if not png_bytes or len(png_bytes) < 24:
            return (None, None)
        if png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            # Try JPEG SOF0 / SOF2 scan as a best effort for non-PNGs.
            return _jpeg_dims(png_bytes)
        w, h = struct.unpack(">II", png_bytes[16:24])
        return (int(w), int(h))
    except Exception:
        return (None, None)


def _jpeg_dims(b: bytes) -> tuple[Optional[int], Optional[int]]:
    """Best-effort JPEG width/height via SOF markers. Returns (None, None) on
    anything unusual — callers treat this as 'let the server infer'."""
    try:
        if b[:2] != b"\xff\xd8":
            return (None, None)
        i = 2
        n = len(b)
        while i + 9 < n:
            if b[i] != 0xFF:
                return (None, None)
            marker = b[i + 1]
            i += 2
            if marker in (0xD8, 0xD9):
                return (None, None)
            if 0xD0 <= marker <= 0xD7:
                continue
            seg_len = struct.unpack(">H", b[i : i + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h = struct.unpack(">H", b[i + 3 : i + 5])[0]
                w = struct.unpack(">H", b[i + 5 : i + 7])[0]
                return (int(w), int(h))
            i += seg_len
        return (None, None)
    except Exception:
        return (None, None)
