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
    from feishu_skill.md_parser import (  # type: ignore
        md_to_descendants,
        split_batches,
        delete_temp_doc,
    )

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

    temp_doc_id = (stats or {}).get("temp_doc_id")
    total_created = 0
    try:
        batches = split_batches(top_ids, descendants, max_per_batch=900)
        cursor = insert_index
        temp_to_real: dict[str, str] = {}
        for i, (batch_top, batch_desc) in enumerate(batches):
            body: dict[str, Any] = {
                "children_id": batch_top,
                "descendants": batch_desc,
                "index": cursor,
            }
            resp = client.post(
                f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/descendant",
                json=body,
            )
            for rel in resp.get("block_id_relations") or []:
                tmp = rel.get("temporary_block_id")
                real = rel.get("block_id")
                if tmp and real:
                    temp_to_real[tmp] = real
            total_created += len(batch_desc)
            cursor += len(batch_top)

        # --- Post-create: bind images (same flow as ops/append.py) ----------
        pending_images = (stats or {}).get("pending_images") or []
        images_uploaded = 0
        if pending_images:
            import json as _json
            import os as _os
            for temp_id, local_path in pending_images:
                real_id = temp_to_real.get(temp_id)
                if not real_id:
                    stats.setdefault("warnings", []).append(
                        f"image {_os.path.basename(local_path)}: temp block id "
                        f"{temp_id} not in server response — skipped"
                    )
                    continue
                try:
                    with open(local_path, "rb") as f:
                        content = f.read()
                    name = _os.path.basename(local_path)
                    ext = _os.path.splitext(name)[1].lower()
                    mime = {
                        ".png": "image/png",
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".gif": "image/gif",
                        ".webp": "image/webp",
                    }.get(ext, "application/octet-stream")
                    files = {
                        "file_name": (None, name),
                        "parent_type": (None, "docx_image"),
                        "parent_node": (None, real_id),
                        "size": (None, str(len(content))),
                        "extra": (None, _json.dumps({"drive_route_token": doc_id})),
                        "file": (name, content, mime),
                    }
                    up = client.post("/open-apis/drive/v1/medias/upload_all", files=files)
                    file_token = up.get("file_token")
                    if not file_token:
                        stats.setdefault("warnings", []).append(
                            f"upload for {name} returned no file_token"
                        )
                        continue
                    client.patch(
                        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{real_id}",
                        json={"replace_image": {"token": file_token}},
                    )
                    images_uploaded += 1
                except Exception as img_err:  # noqa: BLE001
                    stats.setdefault("warnings", []).append(
                        f"image bind failed for {_os.path.basename(local_path)}: {img_err}"
                    )
        stats["images_uploaded"] = images_uploaded
    finally:
        delete_temp_doc(client, temp_doc_id, tag="insert")

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "parent_id": parent_id,
        "after_block": after_block,
        "blocks_inserted": total_created,
        "images_uploaded": (stats or {}).get("images_uploaded", 0),
        "mermaids_converted": (stats or {}).get("mermaids_converted", 0),
        "tables_resized": (stats or {}).get("tables_resized", 0),
        "warnings": (stats or {}).get("warnings", []),
    }
