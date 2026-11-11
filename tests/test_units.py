#!/usr/bin/env python3
"""Unit tests for stable pieces of the feishu skill.

Does not hit the Feishu API. Covers:
  - fixups.strip_block (the 13 gotchas)
  - fixups.is_mermaid_code (mermaid keyword detection)
  - url_resolve.parse_feishu_url (wiki/docx/sheet URL parsing)
  - doc_reader.block_elements_to_md (text element style -> markdown)

Run with:
    python3 ~/.agents/skills/feishu/tests/test_units.py
"""
import sys
from pathlib import Path

SKILL_ROOT = Path.home() / ".agents/skills/feishu"
sys.path.insert(0, str(SKILL_ROOT))

_FAILURES = []


def _fail(name, err):
    _FAILURES.append((name, err))
    print(f"[FAIL] {name}: {err}")


def _ok(name):
    print(f"[ok] {name}")


def _safe(name, fn):
    try:
        fn()
        _ok(name)
    except AssertionError as e:
        _fail(name, str(e) or "assertion failed")
    except ImportError as e:
        _fail(name, f"import error (other agent's module not ready): {e}")
    except Exception as e:
        _fail(name, f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------------------
# fixups.strip_block — the 13 gotchas
# ---------------------------------------------------------------------------

def test_strip_block_removes_server_only_fields():
    from feishu_skill import fixups
    b = {
        "block_id": "abc123",
        "parent_id": "root",
        "block_type": 2,
        "children": ["c1", "c2"],
        "revision_id": 7,
        "comment_ids": ["c_1"],
        "text": {"elements": [{"text_run": {"content": "hi"}}]},
    }
    out = fixups.strip_block(b)
    # block_id is preserved as the temp id for parent-child linking;
    # children is preserved so Feishu knows the tree shape.
    # The gotchas that must be stripped: parent_id, revision_id, comment_ids.
    assert "parent_id" not in out, "parent_id should be stripped"
    assert "revision_id" not in out, "revision_id should be stripped"
    assert "comment_ids" not in out, "comment_ids should be stripped"
    assert out["block_id"] == "abc123", "block_id is the temp id — preserve it"
    assert out["children"] == ["c1", "c2"], "children list must be preserved for tree linking"
    assert out["block_type"] == 2
    assert out["text"]["elements"][0]["text_run"]["content"] == "hi"


def test_strip_block_strips_table_cells_array():
    from feishu_skill import fixups
    b = {
        "block_type": 31,
        "table": {
            "cells": ["cell_token_1", "cell_token_2"],  # server-only
            "property": {"row_size": 2, "column_size": 2},
        },
    }
    out = fixups.strip_block(b)
    assert "cells" not in out["table"], "table.cells must be stripped"
    assert out["table"]["property"]["row_size"] == 2


def test_strip_block_strips_merge_info():
    from feishu_skill import fixups
    b = {
        "block_type": 31,
        "table": {
            "property": {
                "row_size": 2,
                "column_size": 2,
                "merge_info": [{"row_span": 2, "col_span": 1}],  # rejected
            }
        },
    }
    out = fixups.strip_block(b)
    assert "merge_info" not in out["table"]["property"], (
        "merge_info must be stripped"
    )


def test_strip_block_preserves_text_element_style():
    from feishu_skill import fixups
    b = {
        "block_type": 2,
        "text": {
            "elements": [
                {
                    "text_run": {
                        "content": "bold",
                        "text_element_style": {"bold": True},
                    }
                }
            ]
        },
    }
    out = fixups.strip_block(b)
    style = out["text"]["elements"][0]["text_run"]["text_element_style"]
    assert style["bold"] is True


# ---------------------------------------------------------------------------
# fixups.is_mermaid_code — keyword detection
# ---------------------------------------------------------------------------

def _code_block(content):
    """Build a minimal Feishu code block dict with the given text content."""
    return {
        "block_type": 14,
        "code": {"elements": [{"text_run": {"content": content}}]},
    }


def test_is_mermaid_code_flowchart():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("flowchart LR\n  A --> B")) is True


def test_is_mermaid_code_graph_with_leading_ws():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("   graph TD\n  A --> B")) is True


def test_is_mermaid_code_state_diagram_mixed_case():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("stateDiagram-v2\n  [*] --> Idle")) is True


def test_is_mermaid_code_sequence_diagram():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("sequenceDiagram\n  A->>B: hi")) is True


def test_is_mermaid_code_negative_python():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("def foo():\n  return 1")) is False


def test_is_mermaid_code_negative_empty():
    from feishu_skill import fixups
    assert fixups.is_mermaid_code(_code_block("")) is False


def test_is_mermaid_code_non_code_block():
    from feishu_skill import fixups
    # A heading that happens to start with "flowchart" is NOT a mermaid block
    b = {"block_type": 3, "heading1": {"elements": [{"text_run": {"content": "flowchart LR"}}]}}
    assert fixups.is_mermaid_code(b) is False


# ---------------------------------------------------------------------------
# url_resolve.parse_feishu_url
# ---------------------------------------------------------------------------

def test_parse_url_docx():
    from feishu_skill import url_resolve
    r = url_resolve.parse_feishu_url(
        "https://example.feishu.cn/docx/Sp3cI4lDocxT0keN3xAmpl3Fake"
    )
    assert r["type"] == "docx"
    assert r["token"] == "Sp3cI4lDocxT0keN3xAmpl3Fake"


def test_parse_url_wiki():
    from feishu_skill import url_resolve
    r = url_resolve.parse_feishu_url(
        "https://example.feishu.cn/wiki/Fake5p3cW1k1T0k3nExamp1eXYZ"
    )
    assert r["type"] == "wiki"
    assert r["token"] == "Fake5p3cW1k1T0k3nExamp1eXYZ"


def test_parse_url_with_query_string():
    from feishu_skill import url_resolve
    r = url_resolve.parse_feishu_url(
        "https://example.feishu.cn/wiki/ABCdef123?from=space&chunked=true"
    )
    assert r["type"] == "wiki"
    assert r["token"] == "ABCdef123"


def test_parse_url_sheet_rejected_or_flagged():
    from feishu_skill import url_resolve
    try:
        r = url_resolve.parse_feishu_url(
            "https://example.feishu.cn/sheets/SHEETtoken456"
        )
    except (ValueError, NotImplementedError):
        return  # acceptable — v1 doesn't support sheets
    # Or it may return kind='sheet' but that's also fine as long as caller checks
    assert r["type"] in ("sheet", "unsupported"), (
        f"expected sheet to be flagged, got {r}"
    )


def test_parse_url_invalid():
    from feishu_skill import url_resolve
    try:
        url_resolve.parse_feishu_url("https://example.com/not-feishu")
    except (ValueError, Exception):
        return
    raise AssertionError("expected invalid URL to raise")


# ---------------------------------------------------------------------------
# doc_reader.block_elements_to_md — text element style mapping
# ---------------------------------------------------------------------------

def test_block_elements_plain():
    from feishu_skill import doc_reader
    elems = [{"text_run": {"content": "hello world"}}]
    assert doc_reader.block_elements_to_md(elems) == "hello world"


def test_block_elements_bold():
    from feishu_skill import doc_reader
    elems = [
        {
            "text_run": {
                "content": "bold",
                "text_element_style": {"bold": True},
            }
        }
    ]
    assert doc_reader.block_elements_to_md(elems) == "**bold**"


def test_block_elements_italic():
    from feishu_skill import doc_reader
    elems = [
        {
            "text_run": {
                "content": "em",
                "text_element_style": {"italic": True},
            }
        }
    ]
    assert doc_reader.block_elements_to_md(elems) == "*em*"


def test_block_elements_inline_code():
    from feishu_skill import doc_reader
    elems = [
        {
            "text_run": {
                "content": "x = 1",
                "text_element_style": {"inline_code": True},
            }
        }
    ]
    assert doc_reader.block_elements_to_md(elems) == "`x = 1`"


def test_block_elements_strikethrough():
    from feishu_skill import doc_reader
    elems = [
        {
            "text_run": {
                "content": "old",
                "text_element_style": {"strikethrough": True},
            }
        }
    ]
    assert doc_reader.block_elements_to_md(elems) == "~~old~~"


def test_block_elements_link():
    from feishu_skill import doc_reader
    elems = [
        {
            "text_run": {
                "content": "click",
                "text_element_style": {
                    "link": {"url": "https%3A%2F%2Fexample.com"}
                },
            }
        }
    ]
    out = doc_reader.block_elements_to_md(elems)
    assert "click" in out
    assert "example.com" in out
    assert out.startswith("[")


# ---------------------------------------------------------------------------
# table_width — content-proportional column widths
# ---------------------------------------------------------------------------

def _table_block(rows, *, tid="tbl1"):
    """Build a (table block, by_id) pair from a list of row lists."""
    nrows = len(rows)
    ncols = len(rows[0])
    by_id = {}
    cell_ids = []
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            cid = f"cell-{r}-{c}"
            tid_text = f"text-{r}-{c}"
            by_id[cid] = {
                "block_id": cid,
                "block_type": 32,
                "table_cell": {},
                "children": [tid_text],
            }
            by_id[tid_text] = {
                "block_id": tid_text,
                "block_type": 2,
                "text": {"elements": [{"text_run": {"content": text}}]},
            }
            cell_ids.append(cid)
    table = {
        "block_id": tid,
        "block_type": 31,
        "children": cell_ids,
        "table": {
            "property": {
                "row_size": nrows,
                "column_size": ncols,
                "column_width": [732 // ncols] * ncols,
            }
        },
    }
    by_id[tid] = table
    return table, by_id


def test_display_units_cjk_counts_double():
    from feishu_skill import table_width
    assert table_width.display_units("abc") == 3
    assert table_width.display_units("编号") == 4
    assert table_width.display_units("I1 编号") == 7


def test_column_widths_short_column_collapses():
    from feishu_skill import table_width
    cols = [
        ["编号", "I1", "I2", "I3"],
        ["不统一在哪", "ValidateIcon 比产品意图严，拒绝掉这些合法形状" * 2,
         "同一条规则在两个文件里各写一份", "提示文案与上传路径不一致"],
        ["处置", "前端按 ParseIcon 实现", "画布改用 icon.ts", "两处共用同一句"],
    ]
    w = table_width.compute_column_widths(cols)
    assert sum(w) == 732, f"widths must span the page: {w}"
    assert w[0] == table_width.MIN_WIDTH, f"id column should collapse to the floor: {w}"
    assert w[1] > w[2] > w[0], f"prose column should take the most: {w}"


def test_column_widths_never_below_floor():
    from feishu_skill import table_width
    cols = [["a", "b"], ["x" * 400, "y" * 400], ["c", "d"]]
    w = table_width.compute_column_widths(cols)
    assert min(w) >= table_width.MIN_WIDTH, f"floor violated: {w}"
    assert sum(w) == 732


def test_column_widths_even_content_stays_even():
    from feishu_skill import table_width
    cols = [["A", "1", "2"], ["B", "3", "4"], ["C", "5", "6"]]
    w = table_width.compute_column_widths(cols)
    assert len(set(w)) == 1, f"equal content should keep equal widths: {w}"


def test_column_widths_too_many_columns_stay_at_floor():
    from feishu_skill import table_width
    cols = [[f"c{i}", f"v{i}"] for i in range(8)]
    w = table_width.compute_column_widths(cols)
    assert w == [table_width.MIN_WIDTH] * 8, f"8 columns have nothing to share: {w}"


def test_apply_table_widths_rewrites_importer_default():
    from feishu_skill import table_width
    table, by_id = _table_block([
        ["编号", "不统一在哪", "处置"],
        ["I1", "ValidateIcon 比产品意图严，拒绝掉 3x2、3x3、2 像素厚的 L 形", "前端按 ParseIcon 实现"],
        ["I2", "同一条规则在 DrawTool.vue 和 icon.ts 里各写一份，日后必然漂", "画布改用 icon.ts"],
    ])
    warnings = []
    n = table_width.apply_table_widths([table], by_id, warnings)
    assert n == 1, "one table should have been resized"
    assert warnings == [], f"unexpected warnings: {warnings}"
    w = table["table"]["property"]["column_width"]
    assert len(set(w)) > 1, f"widths should no longer be uniform: {w}"
    assert table["table"]["property"]["row_size"] == 3, "row_size must survive"


def test_apply_table_widths_leaves_hand_tuned_table_alone():
    from feishu_skill import table_width
    table, by_id = _table_block([["编号", "说明", "处置"], ["I1", "很长很长的一段说明文字", "改掉"]])
    table["table"]["property"]["column_width"] = [120, 400, 212]
    n = table_width.apply_table_widths([table], by_id, [])
    assert n == 0, "non-uniform widths mean a human set them — leave them"
    assert table["table"]["property"]["column_width"] == [120, 400, 212]


def test_apply_table_widths_warns_on_cell_count_mismatch():
    from feishu_skill import table_width
    table, by_id = _table_block([["a", "b", "c"], ["d", "e", "f"]])
    table["children"] = table["children"][:-1]
    warnings = []
    n = table_width.apply_table_widths([table], by_id, warnings)
    assert n == 0
    assert len(warnings) == 1 and "column widths left" in warnings[0], warnings


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [
        ("strip_block removes server-only fields", test_strip_block_removes_server_only_fields),
        ("strip_block strips table.cells", test_strip_block_strips_table_cells_array),
        ("strip_block strips merge_info", test_strip_block_strips_merge_info),
        ("strip_block preserves text_element_style", test_strip_block_preserves_text_element_style),
        ("is_mermaid_code: flowchart", test_is_mermaid_code_flowchart),
        ("is_mermaid_code: graph w/ leading whitespace", test_is_mermaid_code_graph_with_leading_ws),
        ("is_mermaid_code: stateDiagram mixed case", test_is_mermaid_code_state_diagram_mixed_case),
        ("is_mermaid_code: sequenceDiagram", test_is_mermaid_code_sequence_diagram),
        ("is_mermaid_code: python negative", test_is_mermaid_code_negative_python),
        ("is_mermaid_code: empty negative", test_is_mermaid_code_negative_empty),
        ("is_mermaid_code: non-code block rejected", test_is_mermaid_code_non_code_block),
        ("parse_feishu_url: docx", test_parse_url_docx),
        ("parse_feishu_url: wiki", test_parse_url_wiki),
        ("parse_feishu_url: with query string", test_parse_url_with_query_string),
        ("parse_feishu_url: sheet rejected or flagged", test_parse_url_sheet_rejected_or_flagged),
        ("parse_feishu_url: invalid URL raises", test_parse_url_invalid),
        ("block_elements_to_md: plain", test_block_elements_plain),
        ("block_elements_to_md: bold", test_block_elements_bold),
        ("block_elements_to_md: italic", test_block_elements_italic),
        ("block_elements_to_md: inline code", test_block_elements_inline_code),
        ("block_elements_to_md: strikethrough", test_block_elements_strikethrough),
        ("block_elements_to_md: link", test_block_elements_link),
        ("display_units: CJK counts double", test_display_units_cjk_counts_double),
        ("column_widths: short column collapses", test_column_widths_short_column_collapses),
        ("column_widths: never below floor", test_column_widths_never_below_floor),
        ("column_widths: even content stays even", test_column_widths_even_content_stays_even),
        ("column_widths: 8 columns stay at floor", test_column_widths_too_many_columns_stay_at_floor),
        ("apply_table_widths: rewrites importer default", test_apply_table_widths_rewrites_importer_default),
        ("apply_table_widths: leaves hand-tuned table alone", test_apply_table_widths_leaves_hand_tuned_table_alone),
        ("apply_table_widths: warns on cell count mismatch", test_apply_table_widths_warns_on_cell_count_mismatch),
    ]
    for name, fn in tests:
        _safe(name, fn)
    total = len(tests)
    passed = total - len(_FAILURES)
    print(f"\n{passed}/{total} unit tests passed.")
    if _FAILURES:
        sys.exit(1)
