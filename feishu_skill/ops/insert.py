"""Insert markdown content after a specific block in a Feishu doc.

Like append, but with an explicit anchor. Finds the anchor block's position
within its parent's children list and inserts right after it.
"""
from __future__ import annotations

import sys
from typing import Any


def _find_anchor_position(client, doc_id: str, anchor_block_id: str) -> tuple[str, int]:
    """Return (parent_block_id, index_of_anchor_in_parent_children).

    Walks the document's block list once and finds which parent contains the
    anchor and at what index.
    """
    page_token: str | None = None
    anchor_parent: str | None = None
    while True:
        params: dict[str, Any] = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        resp = client.get(
            f"/open-apis/docx/v1/documents/{doc_id}/blocks",
            **params,
        )
        data = resp.get("data", resp) or {}
        for item in data.get("items", []) or []:
            if (item.get("block_id") or item.get("id")) == anchor_block_id:
                anchor_parent = item.get("parent_id") or doc_id
                break
        if anchor_parent:
            break
        page_token = data.get("page_token")
        if not data.get("has_more") or not page_token:
            break

    if not anchor_parent:
        raise RuntimeError(f"anchor block {anchor_block_id} not found in doc {doc_id}")

    # Now list that parent's children to find the anchor's index
    children: list[str] = []
    page_token = None
    while True:
        params = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        resp = client.get(
            f"/open-apis/docx/v1/documents/{doc_id}/blocks/{anchor_parent}/children",
            **params,
        )
        data = resp.get("data", resp) or {}
        for item in data.get("items", []) or []:
            bid = item.get("block_id") or item.get("id")
            if bid:
                children.append(bid)
        page_token = data.get("page_token")
        if not data.get("has_more") or not page_token:
            break

    try:
        idx = children.index(anchor_block_id)
    except ValueError:
        raise RuntimeError(
            f"anchor block {anchor_block_id} not found in parent {anchor_parent}'s children"
        )
    return anchor_parent, idx + 1  # insert AFTER the anchor


def insert(
    client,
    url: str,
    *,
    after_block: str,
    md_path: str,
    verbose: bool = False,
) -> dict:
    from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
    from feishu_skill.md_parser import md_to_descendants, split_batches  # type: ignore

    doc_id = resolve_to_docx(client, url)
    parent_id, insert_index = _find_anchor_position(client, doc_id, after_block)
    if verbose:
        print(
            f"[insert] parent={parent_id} index={insert_index} anchor={after_block}",
            file=sys.stderr,
        )

    top_ids, descendants, stats = md_to_descendants(
        client, md_path, doc_id, temp_doc_name="insert-temp"
    )

    batches = split_batches(top_ids, descendants, max_per_batch=900)
    total_created = 0
    cursor = insert_index
    for i, (batch_top, batch_desc) in enumerate(batches):
        body: dict[str, Any] = {
            "children_id": batch_top,
            "descendants": batch_desc,
            "index": cursor,
        }
        client.post(
            f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/descendant",
            json=body,
        )
        total_created += len(batch_desc)
        cursor += len(batch_top)

    temp_doc_id = (stats or {}).get("temp_doc_id")
    if temp_doc_id:
        try:
            client.delete(f"/open-apis/docx/v1/documents/{temp_doc_id}")
        except Exception as e:
            if verbose:
                print(f"[insert] warn: failed to delete temp doc: {e}", file=sys.stderr)

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "parent_id": parent_id,
        "after_block": after_block,
        "blocks_inserted": total_created,
        "images_uploaded": (stats or {}).get("images_uploaded", 0),
        "mermaids_converted": (stats or {}).get("mermaids_converted", 0),
        "warnings": (stats or {}).get("warnings", []),
    }
