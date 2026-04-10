"""Append markdown content to the end of a Feishu doc.

Additive — no snapshot needed. Resolves the URL, parses the markdown into a
descendants payload, then POSTs it with index = current child count.
"""
from __future__ import annotations

import sys
from typing import Any


def _current_child_count(client, doc_id: str) -> int:
    total = 0
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        resp = client.get(
            f"/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/children",
            **params,
        )
        data = resp.get("data", resp) or {}
        items = data.get("items", []) or []
        total += len(items)
        page_token = data.get("page_token")
        if not data.get("has_more") or not page_token:
            break
    return total


def append(client, url: str, md_path: str, *, verbose: bool = False) -> dict:
    from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
    from feishu_skill.md_parser import md_to_descendants, split_batches  # type: ignore

    doc_id = resolve_to_docx(client, url)
    top_ids, descendants, stats = md_to_descendants(
        client, md_path, doc_id, temp_doc_name="append-temp"
    )

    start_index = _current_child_count(client, doc_id)
    if verbose:
        print(
            f"[append] doc={doc_id} start_index={start_index} "
            f"top={len(top_ids)} desc={len(descendants)}",
            file=sys.stderr,
        )

    batches = split_batches(top_ids, descendants, max_per_batch=900)
    total_created = 0
    cursor = start_index
    for i, (batch_top, batch_desc) in enumerate(batches):
        body: dict[str, Any] = {
            "children_id": batch_top,
            "descendants": batch_desc,
            "index": cursor,
        }
        client.post(
            f"/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/descendant",
            json=body,
        )
        total_created += len(batch_desc)
        cursor += len(batch_top)
        if verbose:
            print(f"[append] batch {i+1}/{len(batches)} done", file=sys.stderr)

    # Clean up temp doc if md_parser made one
    temp_doc_id = (stats or {}).get("temp_doc_id")
    if temp_doc_id:
        try:
            client.delete(f"/open-apis/docx/v1/documents/{temp_doc_id}")
        except Exception as e:
            if verbose:
                print(f"[append] warn: failed to delete temp doc: {e}", file=sys.stderr)

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "blocks_appended": total_created,
        "images_uploaded": (stats or {}).get("images_uploaded", 0),
        "mermaids_converted": (stats or {}).get("mermaids_converted", 0),
        "warnings": (stats or {}).get("warnings", []),
    }
