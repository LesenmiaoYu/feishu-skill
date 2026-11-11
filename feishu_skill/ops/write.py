"""Full-replace operation for a Feishu docx.

Use only for an empty document or an explicitly requested full rewrite:
  1. Snapshot before any mutation (always — even if the caller didn't ask).
  2. Hold a filesystem lock for the target doc so a crash leaves a breadcrumb.
  3. Delete the doc's current children, then stream the new block tree in
     batches.
  4. Roll back after a confirmed mutation fails later. Preflight failures and
     uncertain first writes do not trigger destructive restoration.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

_LOCK_STALE_SECONDS = 5 * 60  # 5 minutes


class RollbackTriggered(RuntimeError):
    """Raised when a write op failed mid-flight and was successfully rolled back from snapshot."""


# -----------------------------------------------------------------------------
# Lock helpers
# -----------------------------------------------------------------------------
def _snapshots_dir(doc_id: str) -> Path:
    base = Path.home() / ".claude" / "skills" / "feishu" / "snapshots" / doc_id
    base.mkdir(parents=True, exist_ok=True)
    return base


def _lock_path(doc_id: str) -> Path:
    return _snapshots_dir(doc_id) / ".lock"


def _acquire_lock(doc_id: str, *, verbose: bool = False) -> Path:
    lock = _lock_path(doc_id)
    if lock.exists():
        age = time.time() - lock.stat().st_mtime
        if age > _LOCK_STALE_SECONDS:
            if verbose:
                print(
                    f"[write] clearing stale lock ({age:.0f}s old): {lock}",
                    file=sys.stderr,
                )
            try:
                lock.unlink()
            except OSError:
                pass
        else:
            raise RuntimeError(
                f"another feishu op is in progress for doc {doc_id} "
                f"(lock: {lock}, age {age:.0f}s). "
                f"Wait or delete the lock if you're sure it's stale."
            )
    lock.write_text(f"{os.getpid()} {time.time()}\n", encoding="utf-8")
    return lock


def _release_lock(lock: Path) -> None:
    try:
        lock.unlink()
    except OSError:
        pass


# -----------------------------------------------------------------------------
# Doc API helpers
# -----------------------------------------------------------------------------
def _list_root_children(client, doc_id: str) -> list[str]:
    """Return the ordered list of block_ids that are direct children of the
    document root (the root block_id equals the document_id)."""
    children: list[str] = []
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
        for item in data.get("items", []) or []:
            bid = item.get("block_id") or item.get("id")
            if bid:
                children.append(bid)
        page_token = data.get("page_token")
        if not data.get("has_more") or not page_token:
            break
    return children


def _delete_children(client, doc_id: str, start: int, end: int) -> None:
    """DELETE /docx/v1/documents/{doc_id}/blocks/{doc_id}/children/batch_delete."""
    client.delete(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{doc_id}/children/batch_delete",
        json={"start_index": start, "end_index": end},
    )


def _post_descendants(
    client,
    doc_id: str,
    parent_id: str,
    children_ids: list[str],
    descendants: list[dict],
    *,
    index: int | None = None,
) -> dict:
    """POST .../blocks/{parent}/descendant with the canonical payload shape."""
    body: dict[str, Any] = {
        "children_id": children_ids,
        "descendants": descendants,
    }
    if index is not None:
        body["index"] = index
    return client.post(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{parent_id}/descendant",
        json=body,
    )


# -----------------------------------------------------------------------------
# The write op
# -----------------------------------------------------------------------------
def write(client, url: str, md_path: str, *, verbose: bool = False) -> dict:
    """Full-replace the content of an existing Feishu docx with a markdown file.

    See module docstring for semantics. Returns the spec-mandated dict on
    success; raises on failure (with rollback already attempted).
    """
    # Lazy imports so --help never touches sibling modules that might be WIP.
    from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
    from feishu_skill.md_parser import (  # type: ignore
        md_to_descendants,
        split_batches,
        delete_temp_doc,
    )
    from feishu_skill.snapshot import snapshot as snap_snapshot, restore as snap_restore  # type: ignore

    # --- 1. Resolve URL -----------------------------------------------------
    target_doc_id = resolve_to_docx(client, url)
    if verbose:
        print(f"[write] target docx: {target_doc_id}", file=sys.stderr)

    # --- 2. Snapshot --------------------------------------------------------
    snapshot_path = snap_snapshot(client, target_doc_id)
    if verbose:
        print(f"[write] snapshot: {snapshot_path}", file=sys.stderr)

    # --- 3. Build new block tree -------------------------------------------
    top_ids, descendants, stats = md_to_descendants(
        client, md_path, target_doc_id, temp_doc_name="port-temp"
    )
    if verbose:
        print(
            f"[write] parsed: {len(top_ids)} top-level blocks, "
            f"{len(descendants)} descendants total",
            file=sys.stderr,
        )

    # Any path out of this function — success, rollback, or escalated error —
    # must delete the temp doc and nuke the mermaid scratch dir.
    temp_doc_id = stats.get("temp_doc_id") if isinstance(stats, dict) else None
    total_created = 0
    mutation_attempted = False
    mutation_applied = False
    try:
        # --- 4. Acquire lock + mutate ------------------------------------------
        lock = _acquire_lock(target_doc_id, verbose=verbose)
        try:
            # List current root children
            current = _list_root_children(client, target_doc_id)
            if verbose:
                print(
                    f"[write] current root children: {len(current)}", file=sys.stderr
                )

            # Delete them in one batch call
            if current:
                mutation_attempted = True
                _delete_children(client, target_doc_id, 0, len(current))
                mutation_applied = True
                if verbose:
                    print(f"[write] deleted {len(current)} existing children", file=sys.stderr)

            # Stream new tree in batches; accumulate temp→real block_id map for
            # post-create image binding.
            batches = split_batches(top_ids, descendants, max_per_batch=900)
            cursor_index = 0
            temp_to_real: dict[str, str] = {}
            for i, (batch_top, batch_desc) in enumerate(batches):
                if verbose:
                    print(
                        f"[write] batch {i+1}/{len(batches)}: "
                        f"{len(batch_top)} top, {len(batch_desc)} desc "
                        f"(index={cursor_index})",
                        file=sys.stderr,
                    )
                mutation_attempted = True
                resp = _post_descendants(
                    client,
                    target_doc_id,
                    target_doc_id,
                    batch_top,
                    batch_desc,
                    index=cursor_index,
                )
                mutation_applied = True
                for rel in resp.get("block_id_relations") or []:
                    tmp = rel.get("temporary_block_id")
                    real = rel.get("block_id")
                    if tmp and real:
                        temp_to_real[tmp] = real
                total_created += len(batch_desc)
                cursor_index += len(batch_top)

            # --- Post-create: bind images -------------------------------------
            # Feishu's media upload requires parent_node=<image block_id>, so we
            # do it here after the blocks exist. See block-reference.md §3 and
            # the 2026-04-10 bisection notes.
            pending_images = stats.get("pending_images") or []
            images_uploaded = 0
            if pending_images:
                if verbose:
                    print(
                        f"[write] binding {len(pending_images)} images "
                        f"(strict flow: upload → patch)",
                        file=sys.stderr,
                    )
                from feishu_skill import fixups  # for png_dims + mime sniffing
                import json as _json
                import os as _os
                for temp_id, local_path in pending_images:
                    real_id = temp_to_real.get(temp_id)
                    if not real_id:
                        stats["warnings"].append(
                            f"image {_os.path.basename(local_path)}: temp block "
                            f"id {temp_id} not in server response — skipped"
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
                            "extra": (None, _json.dumps({"drive_route_token": target_doc_id})),
                            "file": (name, content, mime),
                        }
                        up = client.post("/open-apis/drive/v1/medias/upload_all", files=files)
                        file_token = up.get("file_token")
                        if not file_token:
                            stats["warnings"].append(
                                f"upload for {name} returned no file_token"
                            )
                            continue
                        # Patch block to bind the token
                        client.patch(
                            f"/open-apis/docx/v1/documents/{target_doc_id}/blocks/{real_id}",
                            json={"replace_image": {"token": file_token}},
                        )
                        images_uploaded += 1
                        if verbose and images_uploaded % 5 == 0:
                            print(
                                f"[write] bound {images_uploaded}/{len(pending_images)}",
                                file=sys.stderr,
                            )
                    except Exception as img_err:  # noqa: BLE001
                        stats["warnings"].append(
                            f"image bind failed for {_os.path.basename(local_path)}: {img_err}"
                        )
            stats["images_uploaded"] = images_uploaded

        except Exception as e:
            if not mutation_applied:
                if mutation_attempted:
                    raise RuntimeError(
                        "write failed before a mutation was confirmed; the "
                        "document state may be uncertain. No automatic restore "
                        "was attempted. Read the document before retrying. "
                        f"Snapshot: {snapshot_path}. Original error: {e}"
                    ) from e
                raise
            if verbose:
                print(
                    f"[write] mutation failed — rolling back from {snapshot_path}",
                    file=sys.stderr,
                )
            try:
                snap_restore(client, target_doc_id, snapshot_path)
            except Exception as rb:
                # Don't swallow — surface both
                raise RuntimeError(
                    f"write failed ({e!r}) AND rollback failed ({rb!r}). "
                    f"Manual recovery needed from snapshot: {snapshot_path}"
                ) from e
            # Rollback OK — raise a classified error for the CLI to map to exit 5
            raise RollbackTriggered(
                f"write rolled back from snapshot {snapshot_path}: {e}"
            ) from e
        finally:
            _release_lock(lock)

    finally:
        # Guaranteed cleanup regardless of success, rollback, or escalated error.
        delete_temp_doc(client, temp_doc_id, tag="write")
        tmp_dir = stats.get("_tmp_dir") if isinstance(stats, dict) else None
        if tmp_dir:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "url": url,
        "doc_id": target_doc_id,
        "snapshot_path": str(snapshot_path),
        "blocks_created": total_created,
        "images_uploaded": (stats or {}).get("images_uploaded", 0),
        "mermaids_converted": (stats or {}).get("mermaids_converted", 0),
        "tables_resized": (stats or {}).get("tables_resized", 0),
        "warnings": (stats or {}).get("warnings", []),
    }
