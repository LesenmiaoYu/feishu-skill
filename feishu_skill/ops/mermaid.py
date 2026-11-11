"""Insert a native mermaid AddOn block (block_type 40).

The component that actually renders in Feishu is ``blk_631fefbbae02400430b8f9f4``
with the source under ``record.data`` plus ``theme``/``view``:

    {
      "block_type": 40,
      "add_ons": {
        "component_type_id": "blk_631fefbbae02400430b8f9f4",
        "record": "{\"data\":\"<mermaid src>\",\"theme\":\"default\",\"view\":\"chart\"}"
      }
    }

(``blk_mermaid`` + ``record.code`` — what block-reference.md §1 used to claim —
is accepted by the API but never renders; fixed 2026-08-17.)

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

    record_json = json.dumps(
        {"data": source, "theme": "default", "view": "chart"}, ensure_ascii=False
    )
    descendant: dict[str, Any] = {
        "block_type": 40,
        "add_ons": {
            "component_type_id": "blk_631fefbbae02400430b8f9f4",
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
    for relation in data.get("block_id_relations") or []:
        if relation.get("temporary_block_id") == "mermaid_new":
            real_id = relation.get("block_id")
            break
    children = data.get("children") or data.get("block_ids") or []
    if not real_id and isinstance(children, list) and children:
        first = children[0]
        real_id = first if isinstance(first, str) else (first.get("block_id") if isinstance(first, dict) else None)
    if not real_id:
        raise RuntimeError(
            "Mermaid create returned no block ID; creation may have succeeded. "
            "Inspect the document before retrying."
        )

    fetched = client.get(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{real_id}"
    )
    fetched = fetched.get("data", fetched) or {}
    block = fetched.get("block") or fetched
    addon = block.get("add_ons") or {}
    try:
        record = json.loads(addon.get("record") or "null")
    except (TypeError, ValueError):
        record = None
    expected = {"data": source, "theme": "default", "view": "chart"}
    if (
        block.get("block_id") != real_id
        or block.get("block_type") != 40
        or addon.get("component_type_id") != "blk_631fefbbae02400430b8f9f4"
        or not isinstance(record, dict)
        or any(record.get(key) != value for key, value in expected.items())
    ):
        raise RuntimeError(
            f"Mermaid block {real_id} was created but readback did not match "
            "the component and source. Inspect it before retrying."
        )

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "parent_id": parent_id,
        "index": index,
        "block_id": real_id,
        "verified": True,
    }
