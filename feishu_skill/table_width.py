"""Content-proportional column widths for imported tables.

Feishu's markdown importer gives every column the same width (732px split
``column_size`` ways, floored at 100px). A table whose first column holds
``I1``..``I6`` therefore burns 244px on two characters while the prose column
next to it wraps to six lines.

This module measures what each column actually holds and hands the width to
the columns that need it, so rows stay short.

Called from ``md_parser._build_descendants`` after the temp doc is walked and
before ``fixups.strip_block`` flattens the tree.
"""
from __future__ import annotations

import unicodedata
from typing import Dict, List, Optional, Sequence

# Page content width the importer targets: 365*2, 244*3, 183*4, 146*5, 122*6
# all land within a few px of this.
TOTAL_WIDTH = 732
# The importer's own floor — an 8-column table comes back as 100px per column
# even though that overflows the page.
MIN_WIDTH = 100
# A half-width character at Feishu's 14px body size; CJK counts as two.
PX_PER_UNIT = 7.0
# Inline code renders monospace, which is wider than the body face.
MONO_RATIO = 1.2
# A mention chip renders about this wide, in units.
MENTION_UNITS = 4.0
# Cell padding plus borders, subtracted from the usable text area.
CELL_PADDING = 18
# A header may claim this much to stay on one line, no more.
HEADER_FLOOR_CAP = 170

# Blocks whose ``elements`` array carries the cell's text, keyed by block_type.
_TEXT_FIELDS = {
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


def display_units(text: str) -> float:
    """Width of ``text`` in half-width character units (CJK counts as two)."""
    total = 0.0
    for ch in text:
        if ch == "\t":
            total += 4.0
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            total += 2.0
        else:
            total += 1.0
    return total


def line_px(text: str, *, mono: bool = False) -> float:
    """Rendered width of one line of cell text, padding included."""
    ratio = MONO_RATIO if mono else 1.0
    return display_units(text) * PX_PER_UNIT * ratio + CELL_PADDING


def _block_line_px(block: dict) -> List[float]:
    """Rendered width of every line in one text-bearing block."""
    field = _TEXT_FIELDS.get(block.get("block_type"))
    if not field:
        return []
    body = block.get(field) or {}
    lines: List[float] = [0.0]
    for el in body.get("elements") or []:
        run = el.get("text_run") or el.get("equation") or {}
        content = run.get("content")
        if content is None:
            # mention_user / mention_doc / reminder / file render as a chip
            lines[-1] += MENTION_UNITS * PX_PER_UNIT
            continue
        style = (el.get("text_run") or {}).get("text_element_style") or {}
        ratio = MONO_RATIO if style.get("inline_code") else 1.0
        for i, part in enumerate(content.split("\n")):
            if i:
                lines.append(0.0)
            lines[-1] += display_units(part) * PX_PER_UNIT * ratio
    return [px + CELL_PADDING for px in lines]


def _cell_line_px(cell_id: str, by_id: Dict[str, dict]) -> List[float]:
    """Rendered width of every line inside one table cell, in document order."""
    out: List[float] = []
    queue = [cell_id]
    seen = set()
    while queue:
        bid = queue.pop(0)
        if bid in seen:
            continue
        seen.add(bid)
        block = by_id.get(bid)
        if block is None:
            continue
        out.extend(_block_line_px(block))
        queue = list(block.get("children") or []) + queue
    return out


def _widths_from_px(
    columns: Sequence[Sequence[float]], *, total: int, min_width: int
) -> List[int]:
    """Split ``total`` px across columns given each column's per-line widths."""
    n = len(columns)
    if n == 0:
        return []
    if n * min_width >= total:
        return [min_width] * n

    natural: List[float] = []
    mass: List[float] = []
    floors: List[float] = []
    for col in columns:
        widths = list(col) or [float(min_width)]
        nat = max(max(widths), float(min_width))
        natural.append(nat)
        mass.append(max(sum(widths), 1.0))
        header = widths[0]
        floors.append(max(float(min_width), min(nat, header, float(HEADER_FLOOR_CAP))))

    if sum(floors) > total:
        floors = [float(min_width)] * n

    out: List[Optional[float]] = [None] * n
    pool = list(range(n))
    remaining = float(total)
    while pool:
        pool_mass = sum(mass[c] for c in pool)
        clamped = False
        for c in pool:
            share = remaining * mass[c] / pool_mass if pool_mass else remaining / len(pool)
            if share <= floors[c]:
                out[c] = floors[c]
            elif share >= natural[c]:
                out[c] = natural[c]
            else:
                continue
            remaining -= out[c]
            pool.remove(c)
            clamped = True
            break
        if not clamped:
            break

    if pool:
        pool_mass = sum(mass[c] for c in pool)
        for c in pool:
            out[c] = remaining * mass[c] / pool_mass if pool_mass else remaining / len(pool)
    else:
        # Every column hit its natural cap — hand the slack back so the table
        # still spans the page instead of hugging the text.
        slack = total - sum(w or 0.0 for w in out)
        if slack > 0:
            total_mass = sum(mass)
            for c in range(n):
                out[c] = (out[c] or 0.0) + slack * mass[c] / total_mass

    final = [max(min_width, int(round(w or min_width))) for w in out]
    drift = total - sum(final)
    if drift:
        widest = max(range(n), key=lambda c: final[c])
        final[widest] = max(min_width, final[widest] + drift)
    return final


def compute_column_widths(
    columns: Sequence[Sequence[str]],
    *,
    total: int = TOTAL_WIDTH,
    min_width: int = MIN_WIDTH,
) -> List[int]:
    """Split ``total`` px across columns in proportion to the text they hold.

    ``columns[c]`` is every rendered line in column ``c``, header first.

    Each column is capped at the width that renders its longest line on one
    line, and floored at ``min_width`` (raised to fit the header when that is
    cheap). Whatever is left over is shared out in proportion to total text
    mass, which equalises the expected line count across columns — the column
    that would otherwise wrap six times is the one that gets the space.
    """
    return _widths_from_px(
        [[line_px(ln) for ln in col] for col in columns],
        total=total,
        min_width=min_width,
    )


def _is_uniform(widths: Optional[Sequence[int]]) -> bool:
    """True when the widths came straight from the importer (all equal)."""
    if not widths:
        return True
    return len(set(widths)) == 1


def apply_table_widths(
    blocks: Sequence[dict], by_id: Dict[str, dict], warnings: List[str]
) -> int:
    """Rewrite ``column_width`` on every imported table in ``blocks``.

    Tables whose widths are already non-uniform are left alone — those came
    from a hand-tuned source, not the importer. Returns the number of tables
    adjusted; mutates the table blocks in place.
    """
    adjusted = 0
    for block in blocks:
        if block.get("block_type") != 31:
            continue
        table = block.get("table") or {}
        prop = table.get("property") or {}
        ncols = prop.get("column_size") or 0
        nrows = prop.get("row_size") or 0
        if ncols <= 0 or nrows <= 0:
            continue
        if not _is_uniform(prop.get("column_width")):
            continue

        cell_ids = list(block.get("children") or [])
        if len(cell_ids) != ncols * nrows:
            warnings.append(
                f"table {block.get('block_id')} has {len(cell_ids)} cells for a "
                f"{nrows}x{ncols} grid — column widths left at the importer default"
            )
            continue

        columns: List[List[float]] = [[] for _ in range(ncols)]
        for i, cell_id in enumerate(cell_ids):
            columns[i % ncols].extend(_cell_line_px(cell_id, by_id))

        new_prop = dict(prop)
        new_prop["column_width"] = _widths_from_px(
            columns, total=TOTAL_WIDTH, min_width=MIN_WIDTH
        )
        block["table"] = {**table, "property": new_prop}
        adjusted += 1
    return adjusted
