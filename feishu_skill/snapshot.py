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

SNAPSHOT_ROOT = Path(os.path.expanduser("~/.agents/skills/feishu/snapshots"))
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

def _prepare_restore(target: dict, doc_id: str) -> list:
    """Validate the complete snapshot tree and prepare all create payloads."""
    from .fixups import strip_block
    from .md_parser import split_batches

    if not isinstance(target, dict):
        raise ValueError("snapshot must contain a JSON object")
    if target.get("doc_id") and target["doc_id"] != doc_id:
        raise ValueError("snapshot doc_id does not match the restore target")
    blocks = target.get("blocks")
    if not isinstance(blocks, list):
        raise ValueError("snapshot blocks must be a list")
    by_id: Dict[str, dict] = {}
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("block_id"), str) or not block["block_id"]:
            raise ValueError("snapshot contains a block without a valid ID")
        bid = block["block_id"]
        if bid in by_id:
            raise ValueError(f"snapshot contains duplicate block ID {bid}")
        children = block.get("children", [])
        if children is None:
            children = []
        if not isinstance(children, list) or any(not isinstance(cid, str) or not cid for cid in children):
            raise ValueError(f"snapshot block {bid} has invalid children")
        by_id[bid] = block

    roots = [block for block in blocks if block.get("block_type") == 1]
    if len(roots) != 1:
        raise ValueError("snapshot must contain exactly one root Page block")
    root = roots[0]
    seen: set = {root["block_id"]}
    ordered: List[dict] = []
    stack = list(reversed(root.get("children") or []))
    while stack:
        bid = stack.pop()
        if bid not in by_id:
            raise ValueError(f"snapshot references missing child {bid}")
        if bid in seen:
            raise ValueError(f"snapshot contains a cycle or repeated child {bid}")
        seen.add(bid)
        block = by_id[bid]
        ordered.append(block)
        stack.extend(reversed(block.get("children") or []))
    if seen != set(by_id):
        raise ValueError("snapshot contains blocks unreachable from the root")

    descendants = [strip_block(block) for block in ordered]
    batches = split_batches(list(root.get("children") or []), descendants, max_per_batch=900)
    if any(len(batch_desc) > 900 for _, batch_desc in batches):
        raise ValueError("snapshot has a subtree exceeding the create batch limit")
    return batches


def restore(client, doc_id: str, snapshot_path: str) -> Dict[str, Any]:
    """Validate the target snapshot before touching the current document.

    Once validation passes, keep a safety snapshot, delete current children,
    and recreate the prepared tree. API failures during recreation can still
    leave a partial document; a snapshot does not guarantee full fidelity.
    """

    snapshot_path = os.path.abspath(os.path.expanduser(snapshot_path))
    if not os.path.isfile(snapshot_path):
        raise FileNotFoundError(f"snapshot not found: {snapshot_path}")

    with open(snapshot_path, "r", encoding="utf-8") as fh:
        target = json.load(fh)

    batches = _prepare_restore(target, doc_id)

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

    # Post the descendants in batches under the root
    create_path = (
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/{root_id}/descendant"
    )
    total_created = 0
    child_index = 0
    for child_ids, batch in batches:
        body = {
            "index": child_index,
            "children_id": child_ids,
            "descendants": batch,
        }
        client.post(create_path, json=body)
        total_created += len(batch)
        child_index += len(child_ids)

    return {
        "ok": True,
        "restored_from": snapshot_path,
        "safety_snapshot": safety_path,
        "blocks_created": total_created,
    }
