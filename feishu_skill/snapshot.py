"""Snapshot + rollback safety layer for Feishu docs.

Exposes:
    snapshot_dir(doc_id) -> str
    snapshot(client, doc_id) -> str
    restore(client, doc_id, snapshot_path) -> dict
    list_snapshots(doc_id) -> list[dict]
    acquire_lock(doc_id) -> str
    release_lock(doc_id) -> None
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .doc_reader import list_all_blocks

SNAPSHOT_ROOT = Path(os.path.expanduser("~/.claude/skills/feishu/snapshots"))
LOCK_STALE_SECONDS = 5 * 60


def _iso_basic_now() -> str:
    """Filename-safe ISO timestamp: YYYY-MM-DDTHH-MM-SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def snapshot_dir(doc_id: str) -> str:
    """Return (and create) the snapshot dir for a doc."""
    if not doc_id:
        raise ValueError("snapshot_dir: doc_id is required")
    d = SNAPSHOT_ROOT / doc_id
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def _fetch_title(client, doc_id: str) -> str:
    """Best-effort fetch of a doc's title."""
    try:
        data = client.get(f"/open-apis/docx/v1/documents/{doc_id}")
        doc = (data or {}).get("document") or {}
        return doc.get("title") or ""
    except Exception:
        return ""


def snapshot(client, doc_id: str) -> str:
    """Fetch current doc state and write it as a JSON file.

    Returns the absolute path to the snapshot file.
    """
    blocks = list_all_blocks(client, doc_id)
    title = _fetch_title(client, doc_id)
    ts = _iso_basic_now()
    # Build a human-navigable URL using the tenant subdomain from env.
    # Defaults to a tenant-less form if the user hasn't set FEISHU_TENANT.
    tenant = os.environ.get("FEISHU_TENANT", "").strip().rstrip(".")
    if tenant:
        human_url = f"https://{tenant}.feishu.cn/docx/{doc_id}"
    else:
        human_url = f"feishu://docx/{doc_id}"
    data = {
        "doc_id": doc_id,
        "url": human_url,
        "timestamp": ts,
        "blocks": blocks,
        "metadata": {
            "title": title,
            "block_count": len(blocks),
        },
    }
    d = Path(snapshot_dir(doc_id))
    path = d / f"{ts}.json"
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(path.resolve())


def list_snapshots(doc_id: str) -> List[Dict[str, Any]]:
    """List snapshots for a doc, newest first."""
    d = Path(snapshot_dir(doc_id))
    snaps: List[Dict[str, Any]] = []
    for p in d.glob("*.json"):
        try:
            st = p.stat()
            # Peek block_count from file without loading entire thing if huge
            try:
                with p.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                block_count = (data.get("metadata") or {}).get("block_count") or len(
                    data.get("blocks") or []
                )
                timestamp = data.get("timestamp") or p.stem
            except Exception:
                block_count = 0
                timestamp = p.stem
            snaps.append(
                {
                    "id": p.stem,
                    "path": str(p.resolve()),
                    "timestamp": timestamp,
                    "block_count": block_count,
                    "size_bytes": st.st_size,
                }
            )
        except OSError:
            continue
    snaps.sort(key=lambda s: s["timestamp"], reverse=True)
    return snaps


# ---------- locks ----------

def _lock_path(doc_id: str) -> Path:
    return Path(snapshot_dir(doc_id)) / ".lock"


def acquire_lock(doc_id: str) -> str:
    """Create a lock file. Raises RuntimeError if a fresh lock exists.

    Auto-clears stale locks (>5 min) with a warning to stderr.
    """
    p = _lock_path(doc_id)
    if p.exists():
        try:
            age = time.time() - p.stat().st_mtime
        except OSError:
            age = 0
        if age > LOCK_STALE_SECONDS:
            sys.stderr.write(
                f"feishu.snapshot: clearing stale lock {p} (age {int(age)}s)\n"
            )
            try:
                p.unlink()
            except OSError:
                pass
        else:
            info = ""
            try:
                info = p.read_text(encoding="utf-8").strip()
            except Exception:
                pass
            raise RuntimeError(
                f"doc {doc_id} is locked (age {int(age)}s): {info}"
            )
    payload = json.dumps({
        "pid": os.getpid(),
        "timestamp": _iso_basic_now(),
    })
    p.write_text(payload, encoding="utf-8")
    return str(p.resolve())


def release_lock(doc_id: str) -> None:
    """Remove the lock file if it exists."""
    p = _lock_path(doc_id)
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass


# ---------- restore ----------

def restore(client, doc_id: str, snapshot_path: str) -> Dict[str, Any]:
    """Restore a doc to a snapshot state.

    1. Take a safety snapshot first
    2. Read target snapshot JSON
    3. Delete current children
    4. Recreate via descendant.create with fixups + batching
    """
    # Lazy imports to avoid circular / missing modules at import time
    from .fixups import strip_block  # type: ignore
    try:
        from .md_parser import split_batches  # type: ignore
    except Exception:
        # Fallback batcher
        def split_batches(descendants, max_size=900):
            for i in range(0, len(descendants), max_size):
                yield descendants[i : i + max_size]

    snapshot_path = os.path.abspath(os.path.expanduser(snapshot_path))
    if not os.path.isfile(snapshot_path):
        raise FileNotFoundError(f"snapshot not found: {snapshot_path}")

    with open(snapshot_path, "r", encoding="utf-8") as fh:
        target = json.load(fh)

    target_blocks = target.get("blocks") or []
    if target.get("doc_id") and target["doc_id"] != doc_id:
        raise ValueError(
            f"snapshot doc_id {target['doc_id']!r} does not match target {doc_id!r}"
        )

    # Safety snapshot
    safety_path = snapshot(client, doc_id)

    # Find root page and its children in current state
    current_blocks = list_all_blocks(client, doc_id)
    root_id: Optional[str] = None
    for b in current_blocks:
        if b.get("block_type") == 1:
            root_id = b.get("block_id")
            break
    if not root_id:
        raise RuntimeError(f"no root Page block in doc {doc_id}")

    # Current child ids of root page
    current_root = next((b for b in current_blocks if b.get("block_id") == root_id), None)
    current_children = (current_root or {}).get("children") or []

    # Delete current children in batches
    if current_children:
        del_path = (
            f"/open-apis/docx/v1/documents/{doc_id}/blocks/{root_id}/children/batch_delete"
        )
        client.delete(
            del_path,
            json={
                "start_index": 0,
                "end_index": len(current_children),
            },
        )

    # Build descendants from target snapshot: skip the page itself, include its descendants
    target_root = next((b for b in target_blocks if b.get("block_type") == 1), None)
    if not target_root:
        raise RuntimeError("snapshot has no root Page block")

    target_root_id = target_root.get("block_id")
    target_root_children = target_root.get("children") or []

    # Collect descendants (all blocks reachable from root, excluding root)
    by_id = {b["block_id"]: b for b in target_blocks if b.get("block_id")}
    ordered: List[Dict[str, Any]] = []
    seen: set = set()

    def _walk(bid: str) -> None:
        if bid in seen or bid not in by_id:
            return
        seen.add(bid)
        b = by_id[bid]
        ordered.append(b)
        for cid in b.get("children") or []:
            _walk(cid)

    for cid in target_root_children:
        _walk(cid)

    # Strip non-creatable fields from each block
    descendants = [strip_block(b) for b in ordered]

    # Post the descendants in batches under the root
    create_path = (
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{root_id}/descendant"
    )
    total_created = 0
    # Initial index is 0; after each batch, child_index advances by the number
    # of DIRECT children added (not total descendants). We know the direct
    # children are target_root_children — split those and keep descendants
    # grouped to their sub-trees.

    # Simpler: build per-direct-child descendant groups
    direct_groups: List[List[Dict[str, Any]]] = []
    for cid in target_root_children:
        group: List[Dict[str, Any]] = []
        local_seen: set = set()

        def _collect(bid: str) -> None:
            if bid in local_seen or bid not in by_id:
                return
            local_seen.add(bid)
            group.append(strip_block(by_id[bid]))
            for sub in by_id[bid].get("children") or []:
                _collect(sub)

        _collect(cid)
        direct_groups.append(group)

    # Now batch the groups — accumulate groups until the size exceeds limit
    cur_batch: List[Dict[str, Any]] = []
    cur_children_ids: List[str] = []
    child_index = 0

    def _flush(batch: List[Dict[str, Any]], child_ids: List[str], idx: int) -> None:
        nonlocal total_created
        if not batch:
            return
        body = {
            "index": idx,
            "children_id": child_ids,
            "descendants": batch,
        }
        client.post(create_path, json=body)
        total_created += len(batch)

    for group in direct_groups:
        if len(cur_batch) + len(group) > 900 and cur_batch:
            _flush(cur_batch, cur_children_ids, child_index)
            child_index += len(cur_children_ids)
            cur_batch = []
            cur_children_ids = []
        cur_batch.extend(group)
        # The first block in the group is the direct child
        if group:
            cur_children_ids.append(group[0]["block_id"])

    _flush(cur_batch, cur_children_ids, child_index)

    return {
        "ok": True,
        "restored_from": snapshot_path,
        "safety_snapshot": safety_path,
        "blocks_created": total_created,
    }
