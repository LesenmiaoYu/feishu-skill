#!/usr/bin/env python3
"""Unit tests for stable pieces of the feishu skill.

Does not hit the Feishu API. Covers:
  - fixups.strip_block (the 13 gotchas)
  - fixups.is_mermaid_code (mermaid keyword detection)
  - url_resolve.parse_feishu_url (wiki/docx/sheet URL parsing)
  - doc_reader.block_elements_to_md (text element style -> markdown)

Run with:
    python3 ~/.claude/skills/feishu/tests/test_units.py
"""
import sys
from pathlib import Path

SKILL_ROOT = Path.home() / ".claude/skills/feishu"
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
    ]
    for name, fn in tests:
        _safe(name, fn)
    total = len(tests)
    passed = total - len(_FAILURES)
    print(f"\n{passed}/{total} unit tests passed.")
    if _FAILURES:
        sys.exit(1)
