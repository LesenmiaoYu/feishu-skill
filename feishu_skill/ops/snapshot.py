"""Snapshot ops: snapshot_op, restore_op, list_op.

Thin wrappers around feishu_skill.snapshot that take URLs.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from ..snapshot import (
    list_snapshots,
    restore as _restore,
    snapshot as _snapshot,
)
from ..url_resolve import resolve_to_docx


def snapshot_op(client, url: str) -> Dict[str, Any]:
    """Resolve URL, snapshot the doc, return metadata."""
    doc_id = resolve_to_docx(client, url)
    path = _snapshot(client, doc_id)
    # Read back block_count from the just-written file via list_snapshots
    snaps = list_snapshots(doc_id)
    block_count = snaps[0]["block_count"] if snaps else 0
    return {
        "ok": True,
        "snapshot_path": path,
        "doc_id": doc_id,
        "block_count": block_count,
    }


def restore_op(
    client,
    url: str,
    snapshot_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Restore a doc from a snapshot.

    If ``snapshot_id`` is ``None``, restore from the most recent snapshot.
    Otherwise match on the snapshot id (filename stem).
    """
    doc_id = resolve_to_docx(client, url)
    snaps = list_snapshots(doc_id)
    if not snaps:
        raise RuntimeError(f"no snapshots found for doc {doc_id}")

    if snapshot_id is None:
        target = snaps[0]
    else:
        match = [s for s in snaps if s["id"] == snapshot_id]
        if not match:
            raise RuntimeError(
                f"snapshot {snapshot_id!r} not found for doc {doc_id}"
            )
        target = match[0]

    result = _restore(client, doc_id, target["path"])
    result["doc_id"] = doc_id
    result["snapshot_id"] = target["id"]
    return result


def list_op(client, url: str) -> Dict[str, Any]:
    """List snapshots for a doc."""
    doc_id = resolve_to_docx(client, url)
    snaps = list_snapshots(doc_id)
    return {"ok": True, "doc_id": doc_id, "snapshots": snaps}
