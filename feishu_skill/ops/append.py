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
    from feishu_skill.md_parser import (  # type: ignore
        md_to_descendants,
        split_batches,
        delete_temp_doc,
    )

    doc_id = resolve_to_docx(client, url)
    top_ids, descendants, stats = md_to_descendants(
        client, md_path, doc_id, temp_doc_name="append-temp"
    )

    temp_doc_id = (stats or {}).get("temp_doc_id")
    total_created = 0
    try:
        start_index = _current_child_count(client, doc_id)
        if verbose:
            print(
                f"[append] doc={doc_id} start_index={start_index} "
                f"top={len(top_ids)} desc={len(descendants)}",
                file=sys.stderr,
            )

        batches = split_batches(top_ids, descendants, max_per_batch=900)
        cursor = start_index
        temp_to_real: dict[str, str] = {}
        for i, (batch_top, batch_desc) in enumerate(batches):
            body: dict[str, Any] = {
                "children_id": batch_top,
                "descendants": batch_desc,
                "index": cursor,
            }
            resp = client.post(
                f"/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/descendant",
                json=body,
            )
            for rel in resp.get("block_id_relations") or []:
                tmp = rel.get("temporary_block_id")
                real = rel.get("block_id")
                if tmp and real:
                    temp_to_real[tmp] = real
            total_created += len(batch_desc)
            cursor += len(batch_top)
            if verbose:
                print(f"[append] batch {i+1}/{len(batches)} done", file=sys.stderr)

        # --- Post-create: bind local images --------------------------------
        # Same flow as ops/write.py — upload media then patch block to bind token.
        pending_images = (stats or {}).get("pending_images") or []
        images_uploaded = 0
        if pending_images:
            if verbose:
                print(
                    f"[append] binding {len(pending_images)} images",
                    file=sys.stderr,
                )
            from feishu_skill import fixups  # type: ignore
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
                    w, h = fixups.image_block_dimensions(content)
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
                    if verbose and images_uploaded % 5 == 0:
                        print(
                            f"[append] bound {images_uploaded}/{len(pending_images)}",
                            file=sys.stderr,
                        )
                except Exception as img_err:  # noqa: BLE001
                    stats.setdefault("warnings", []).append(
                        f"image bind failed for {_os.path.basename(local_path)}: {img_err}"
                    )
            stats["images_uploaded"] = images_uploaded
    finally:
        delete_temp_doc(client, temp_doc_id, tag="append")

    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "blocks_appended": total_created,
        "images_uploaded": (stats or {}).get("images_uploaded", 0),
        "mermaids_converted": (stats or {}).get("mermaids_converted", 0),
        "tables_resized": (stats or {}).get("tables_resized", 0),
        "warnings": (stats or {}).get("warnings", []),
    }
