"""Insert a native mermaid AddOn block (block_type 40, component_type_id=blk_mermaid).

Per block-reference.md §1, the canonical body is:

    {
      "block_type": 40,
      "add_ons": {
        "component_type_id": "blk_mermaid",
        "record": "{\"code\":\"<mermaid src>\"}"
      }
    }

This op does not snapshot — it's additive.
"""
from __future__ import annotations

import json
import sys
from typing import Any


def _append_index(client, doc_id: str, parent_id: str) -> int:
    resp = client.get(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/children",
        page_size=500,
    )
    data = resp.get("data", resp) or {}
    return len(data.get("items", []) or [])


def _find_anchor(client, doc_id: str, anchor_block_id: str) -> tuple[str, int]:
    """Return (parent_id, index_after_anchor). Same logic as ops.insert."""
    from feishu_skill.ops.insert import _find_anchor_position

    return _find_anchor_position(client, doc_id, anchor_block_id)


def mermaid(
    client,
    url: str,
    *,
    source: str,
    after_block: str | None = None,
    verbose: bool = False,
) -> dict:
    from feishu_skill.url_resolve import resolve_to_docx  # type: ignore

    doc_id = resolve_to_docx(client, url)

    if after_block:
        parent_id, index = _find_anchor(client, doc_id, after_block)
    else:
        parent_id = doc_id
        index = _append_index(client, doc_id, parent_id)

    record_json = json.dumps({"code": source}, ensure_ascii=False)
    descendant: dict[str, Any] = {
        "block_type": 40,
        "add_ons": {
            "component_type_id": "blk_mermaid",
            "record": record_json,
        },
    }
    # The descendant.create API requires a block_id placeholder we reference in
    # children_id. Use a stable local id; Feishu will assign a real one.
    descendant["block_id"] = "mermaid_new"

    body = {
        "children_id": ["mermaid_new"],
        "descendants": [descendant],
        "index": index,
    }

    if verbose:
        print(
            f"[mermaid] doc={doc_id} parent={parent_id} index={index} "
            f"src_len={len(source)}",
            file=sys.stderr,
        )

    resp = client.post(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/descendant",
        json=body,
    )
    data = resp.get("data", resp) or {}

    # Extract the real block_id Feishu assigned
    real_id: str | None = None
    children = data.get("children") or data.get("block_ids") or []
    if isinstance(children, list) and children:
        first = children[0]
        real_id = first if isinstance(first, str) else (first.get("block_id") if isinstance(first, dict) else None)

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "parent_id": parent_id,
        "index": index,
        "block_id": real_id,
    }
