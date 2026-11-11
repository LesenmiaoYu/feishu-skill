"""Markdown -> Feishu blocks pipeline.

This module implements the hybrid strategy from ``spec.md`` §6.3:

1. Extract (a) local image references and (b) mermaid fenced blocks from
   the markdown file, preserving document order.
2. Resolve local image paths for upload after the target image blocks exist.
3. Call Feishu's own ``docx.builtin.import`` to produce a temp docx from
   the markdown (Feishu handles tables, rich text, nested lists, etc.
   correctly — we don't try to out-parse it locally).
4. List all blocks of the temp doc, walk them in document order, apply
   ``fixups.strip_block`` to every block, patch Image blocks with the
   pending image paths, and convert Mermaid Code blocks into native AddOn
   (type 40) ``blk_631fefbbae02400430b8f9f4`` blocks.
5. Return a ``(top_children_ids, descendants, stats)`` tuple ready for
   the caller (``ops/write.py``) to batch-post to the target doc.

The caller is responsible for deleting the temp doc after verifying the
port succeeded — ``stats['temp_doc_id']`` contains the id.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Tuple

from . import fixups, table_width

if TYPE_CHECKING:
    from .api import FeishuClient

log = logging.getLogger(__name__)

# Safety margin under the ~1000 block limit documented for descendant.create.
BATCH_MAX = 900

# Feishu polling budget for the import task (seconds).
IMPORT_POLL_TIMEOUT = 90
IMPORT_POLL_INTERVAL = 1.0

# Cheap mime inference from file extension; the upload endpoint accepts a
# generic bytes stream regardless but we prefer the canonical mime.
_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

# Extract ``![alt](path)`` references in document order.
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
# Extract ``` ```mermaid\n...\n``` ``` fenced blocks in document order.
_MERMAID_RE = re.compile(r"```mermaid[^\n]*\n(.*?)```", re.DOTALL)


# ---------------------------------------------------------------------------
# Hidden temp-folder management
#
# Every markdown-to-blocks port goes through Feishu's import API, which *always*
# produces a real docx in the user's drive. To keep these out of drive root we
# mount them inside a dedicated folder (``claude-skill-temp``) and reference its
# token by cache file. See ops/cleanup.py for the sweep.
# ---------------------------------------------------------------------------

TEMP_FOLDER_NAME = "claude-skill-temp"
# Legacy temp-doc name prefixes (pre-folder fix) — kept for cleanup-temps sweep.
LEGACY_TEMP_PREFIXES = ("append-temp", "insert-temp", "port-temp")

_TEMP_FOLDER_TOKEN_CACHE = Path.home() / ".claude" / "skills" / "feishu" / ".temp_folder_token"


def _cached_temp_folder_token() -> Optional[str]:
    try:
        token = _TEMP_FOLDER_TOKEN_CACHE.read_text(encoding="utf-8").strip()
        return token or None
    except (OSError, FileNotFoundError):
        return None


def _save_temp_folder_token(token: str) -> None:
    _TEMP_FOLDER_TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    _TEMP_FOLDER_TOKEN_CACHE.write_text(token, encoding="utf-8")


def _invalidate_temp_folder_cache() -> None:
    try:
        _TEMP_FOLDER_TOKEN_CACHE.unlink()
    except (OSError, FileNotFoundError):
        pass


def find_temp_folder(client: "FeishuClient") -> Optional[str]:
    """Search drive root for an existing claude-skill-temp folder. Returns its
    token or None if not present."""
    page_token: Optional[str] = None
    while True:
        params: dict = {"page_size": 200}
        if page_token:
            params["page_token"] = page_token
        data = client.get("/open-apis/drive/v1/files", **params)
        for f in data.get("files", []) or []:
            if f.get("type") == "folder" and f.get("name") == TEMP_FOLDER_NAME:
                return f.get("token")
        if not data.get("has_more"):
            return None
        page_token = data.get("next_page_token")
        if not page_token:
            return None


def _create_temp_folder(client: "FeishuClient") -> str:
    resp = client.post(
        "/open-apis/drive/v1/files/create_folder",
        json={"name": TEMP_FOLDER_NAME, "folder_token": ""},
    )
    token = resp.get("token")
    if not token:
        raise RuntimeError(f"failed to create {TEMP_FOLDER_NAME} folder: {resp}")
    return token


def get_temp_folder_token(client: "FeishuClient", *, allow_cache: bool = True) -> str:
    """Return the drive token of the hidden temp folder, creating it if needed."""
    if allow_cache:
        cached = _cached_temp_folder_token()
        if cached:
            return cached
    existing = find_temp_folder(client)
    if existing:
        _save_temp_folder_token(existing)
        return existing
    created = _create_temp_folder(client)
    _save_temp_folder_token(created)
    return created


def delete_temp_doc(client: "FeishuClient", temp_doc_id: str, *, tag: str = "feishu") -> bool:
    """Best-effort delete of a temp docx. Never raises. Returns True on success.

    Retries up to 3x on Feishu's transient errors:
      - 1061045 resource contention (concurrent op on same file)
      - 1061001 unknown error (sometimes occurs immediately post-import)
    Treats 1061007 ("file has been delete") as success — the doc is already gone.
    """
    if not temp_doc_id:
        return False
    for attempt in (1, 2, 3):
        try:
            client.delete(f"/open-apis/drive/v1/files/{temp_doc_id}?type=docx")
            return True
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "1061007" in msg:  # already deleted
                return True
            if "1061045" in msg or "1061001" in msg:
                if attempt < 3:
                    time.sleep(0.4 * attempt)
                    continue
            print(f"[{tag}] warn: failed to delete temp doc {temp_doc_id}: {e}", file=sys.stderr)
            return False
    return False


def _move_to_temp_folder(client: "FeishuClient", doc_id: str, folder_token: str) -> bool:
    """Move a freshly-imported docx into the hidden temp folder. Best-effort.
    Returns True on success. Some Feishu API versions accept body json, others
    accept query params — try both. Never raises."""
    try:
        client.post(
            f"/open-apis/drive/v1/files/{doc_id}/move",
            json={"type": "docx", "folder_token": folder_token},
        )
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[md_parser] warn: move-to-temp-folder failed for {doc_id}: {e}", file=sys.stderr)
        return False


# ---- Public API -------------------------------------------------------------

def md_to_descendants(
    client: "FeishuClient",
    md_path: str,
    target_doc_id: str,
    *,
    temp_doc_name: str = "port-temp",
) -> Tuple[List[str], List[dict], dict]:
    """Convert a markdown file to a descendants payload ready for
    ``docx.v1.documentBlockDescendant.create`` on ``target_doc_id``.

    Returns ``(top_children_ids, descendants, stats)`` where:

    - ``top_children_ids`` — list of top-level block_ids (preserved from the
      temp doc, used only as local references in the descendants array).
    - ``descendants`` — list of fully-stripped, gotcha-fixed block dicts,
      flattened in document order; every referenced id in a ``children``
      array is present in the list.
    - ``stats`` — see inline docs.

    The caller (``ops/write.py``) is responsible for:
      - splitting into batches (use :func:`split_batches`);
      - submitting each batch with the running ``index`` offset;
      - deleting the temp doc at ``stats['temp_doc_id']``.
    """
    warnings: List[str] = []
    stats: dict = {
        "images_uploaded": 0,  # filled in by ops/write.py after post-create upload
        "mermaids_converted": 0,
        "temp_doc_id": "",
        "block_count": 0,
        "warnings": warnings,
        # pending_images: list of (temp_block_id, local_path) for the caller
        # to upload+patch after descendant.create. The Feishu docx_image upload
        # endpoint requires parent_node=<block_id>, not <doc_id>, so the block
        # must exist first. Direct token-on-create is REJECTED (1770001).
        "pending_images": [],
    }

    # --- Step 1: scan markdown for local refs in document order -------------
    md_images, md_mermaids = _scan_markdown(md_path)
    log.info("md scan: %d images, %d mermaid blocks", len(md_images), len(md_mermaids))

    # --- Step 2: resolve local image paths (no upload yet) ------------------
    # Upload happens post-create in write.py because Feishu binds media to a
    # specific block_id, not the doc. We still resolve the paths now to (a)
    # fail fast if files are missing, and (b) preserve document order.
    pending_image_paths: List[Optional[str]] = []
    for alt, ref in md_images:
        path = _resolve_image_path(md_path, ref)
        if not path or not os.path.exists(path):
            warnings.append(f"image missing: {ref}")
            pending_image_paths.append(None)
        else:
            pending_image_paths.append(path)

    # --- Step 3: import markdown as a temp docx ------------------------------
    temp_doc_id = _import_markdown(client, md_path, temp_doc_name)
    stats["temp_doc_id"] = temp_doc_id
    log.info("temp doc imported: %s", temp_doc_id)

    # From here on, any failure must delete the temp doc before re-raising,
    # otherwise the temp leaks into the user's drive.
    try:
        return _build_descendants(
            client, temp_doc_id, md_images, md_mermaids,
            pending_image_paths, stats, warnings,
        )
    except Exception:
        delete_temp_doc(client, temp_doc_id, tag="md_parser")
        raise


def _build_descendants(
    client: "FeishuClient",
    temp_doc_id: str,
    md_images: List[Tuple[str, str]],
    md_mermaids: List[str],
    pending_image_paths: List[Optional[str]],
    stats: dict,
    warnings: List[str],
) -> Tuple[List[str], List[dict], dict]:
    """Inner body of md_to_descendants; extracted so the caller can wrap it in
    a try/except that guarantees temp-doc cleanup on failure."""
    # --- Step 4: list temp blocks + build an in-order walk ------------------
    temp_blocks = _list_blocks(client, temp_doc_id)
    by_id = {b["block_id"]: b for b in temp_blocks}
    temp_root = by_id.get(temp_doc_id)
    if temp_root is None:
        # Fallback: some imports return the root block with a distinct id
        # matching ``parent_id is None``; find it.
        roots = [b for b in temp_blocks if not b.get("parent_id")]
        if not roots:
            raise RuntimeError(f"temp doc {temp_doc_id} has no root block")
        temp_root = roots[0]

    ordered = _walk_order(temp_root, by_id)

    # --- Step 5a: zero out image blocks + record temp_id → local path ------
    # Image blocks MUST be created empty. Uploading a file requires
    # parent_node=<created image block_id>, which we don't have yet.
    # The caller (ops/write.py) will: after descendant.create, look up each
    # pending image's real block_id via the response's block_id_relations
    # mapping, upload the local file with parent_node=<real_id>, and patch
    # the block with the returned token.
    image_blocks = [b for b in ordered if b.get("block_type") == 27]
    for b, path in zip(image_blocks, pending_image_paths):
        # Empty image block — Feishu accepts {} on create.
        b["image"] = {}
        if path:
            stats["pending_images"].append((b["block_id"], path))

    if len(image_blocks) > len(md_images):
        warnings.append(
            f"importer produced {len(image_blocks)} image blocks but md only "
            f"references {len(md_images)}; leftover blocks have no source"
        )
    elif len(image_blocks) < len(md_images):
        warnings.append(
            f"md references {len(md_images)} images but importer produced "
            f"only {len(image_blocks)} image blocks"
        )

    # --- Step 5b: preserve Mermaid source in native editable AddOns --------
    # Use the same schema as the standalone mermaid operation. Diagram source
    # stays within Feishu; no external rendering service receives document text.
    mermaid_blocks = [b for b in ordered if fixups.is_mermaid_code(b)]
    for i, b in enumerate(mermaid_blocks):
        # Prefer the original source over the importer's re-indented text.
        src = md_mermaids[i] if i < len(md_mermaids) else fixups.extract_code_text(b)
        fixups.mermaid_code_to_addon(b, src)
        stats["mermaids_converted"] += 1

    # Any lingering block_type 21 (Diagram) cannot be created. Skip with a
    # warning — these are rare and only appear if the md had native diagrams.
    for b in ordered:
        if b.get("block_type") == 21:
            warnings.append(
                f"block_type 21 (Diagram) at {b.get('block_id')} cannot be "
                "recreated via API; block skipped"
            )
            # Convert to an empty text block so the tree remains valid.
            b["block_type"] = 2
            b["text"] = {"elements": [], "style": {}}

    # --- Step 5c: content-proportional table column widths -----------------
    # The importer hands every column the same width, so a two-character
    # "编号" column eats as much space as the prose beside it and the prose
    # wraps. Re-measure and redistribute before the tree is flattened, while
    # the cell text is still reachable through ``by_id``.
    tables_adjusted = table_width.apply_table_widths(ordered, by_id, warnings)
    if tables_adjusted:
        stats["tables_resized"] = tables_adjusted

    # --- Step 6: strip + flatten for the descendant payload -----------------
    top_children_ids: List[str] = list(temp_root.get("children") or [])
    descendants = [fixups.strip_block(b) for b in ordered]

    # Sanity check: every id referenced by a ``children`` array must also be
    # present in the descendants list. Log a warning if anything is dangling.
    present = {b.get("block_id") for b in descendants}
    for b in descendants:
        for cid in b.get("children") or []:
            if cid not in present:
                warnings.append(
                    f"dangling child reference: {b.get('block_id')} -> {cid}"
                )

    # Basic required-field sanity check per type. Never crashes; just warns.
    for b in descendants:
        _sanity_check(b, warnings)

    stats["block_count"] = len(descendants)
    return top_children_ids, descendants, stats


def split_batches(
    top_ids: List[str],
    descendants: List[dict],
    max_per_batch: int = BATCH_MAX,
) -> List[Tuple[List[str], List[dict]]]:
    """Split a descendants tree into batches at subtree boundaries.

    Each batch is ``(children_ids_in_this_batch, descendants_in_this_batch)``
    where every id in ``children_ids_in_this_batch`` points at a top-level
    block whose entire subtree lives inside ``descendants_in_this_batch``.

    The caller posts each batch to ``descendant.create`` with
    ``index = running_offset``, where ``running_offset`` is the sum of
    ``len(children_ids)`` across previous successful batches.
    """
    by_id = {b["block_id"]: b for b in descendants}
    top_set = set(top_ids)

    # Pre-compute subtree membership per top id in document order.
    batches: List[Tuple[List[str], List[dict]]] = []
    cur_tops: List[str] = []
    cur_blocks: List[dict] = []
    cur_seen: set = set()

    for top_id in top_ids:
        sub = _collect_subtree(top_id, by_id)
        if cur_blocks and len(cur_blocks) + len(sub) > max_per_batch:
            batches.append((cur_tops, cur_blocks))
            cur_tops, cur_blocks, cur_seen = [], [], set()
        cur_tops.append(top_id)
        for b in sub:
            if b["block_id"] not in cur_seen:
                cur_blocks.append(b)
                cur_seen.add(b["block_id"])
    if cur_tops:
        batches.append((cur_tops, cur_blocks))

    return batches


# ---- Internals --------------------------------------------------------------

def _scan_markdown(md_path: str) -> Tuple[List[Tuple[str, str]], List[str]]:
    """Return ``(images, mermaids)`` in document order.

    ``images`` is a list of ``(alt, ref)`` tuples; ``mermaids`` a list of
    raw mermaid source strings (without the fence lines).
    """
    with open(md_path, "r", encoding="utf-8") as f:
        text = f.read()

    # Strip mermaid bodies out of the text before scanning for images so a
    # stray ``![...](url)`` inside a mermaid label isn't counted as an image.
    mermaids = [m.group(1).rstrip("\n") for m in _MERMAID_RE.finditer(text)]
    stripped = _MERMAID_RE.sub("```mermaid\n```", text)

    # Also skip images inside fenced code blocks (common in tutorials).
    def _scrub_code_fences(s: str) -> str:
        out = []
        in_fence = False
        for line in s.splitlines(keepends=True):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                out.append(line)
                continue
            out.append("" if in_fence else line)
        return "".join(out)

    clean = _scrub_code_fences(stripped)
    images = [(m.group(1), m.group(2)) for m in _IMAGE_RE.finditer(clean)]
    # Drop images with bare remote URLs — v1 handles local files only; remote
    # URLs will be left as empty image blocks that the importer may already
    # have handled natively.
    local_images = [(alt, ref) for alt, ref in images if not _is_remote(ref)]
    return local_images, mermaids


def _is_remote(ref: str) -> bool:
    return ref.startswith(("http://", "https://", "data:"))


def _resolve_image_path(md_path: str, ref: str) -> Optional[str]:
    if _is_remote(ref):
        return None
    if ref.startswith("/"):
        return ref
    return os.path.normpath(os.path.join(os.path.dirname(md_path), ref))


def _mime_for(path: str) -> str:
    _, ext = os.path.splitext(path.lower())
    return _MIME_BY_EXT.get(ext, "application/octet-stream")


def _upload_image(
    client: "FeishuClient",
    path: str,
    target_doc_id: str,
) -> Tuple[str, Tuple[Optional[int], Optional[int]]]:
    """Upload a local image to the target docx. Returns ``(file_token, dims)``."""
    with open(path, "rb") as f:
        content = f.read()
    name = os.path.basename(path)
    dims = fixups.image_block_dimensions(content)

    files = {
        "file_name": (None, name),
        "parent_type": (None, "docx_image"),
        "parent_node": (None, target_doc_id),
        "size": (None, str(len(content))),
        "extra": (None, json.dumps({"drive_route_token": target_doc_id})),
        "file": (name, content, _mime_for(path)),
    }
    data = client.post("/open-apis/drive/v1/medias/upload_all", files=files)
    token = data.get("file_token")
    if not token:
        raise RuntimeError(f"upload_all returned no file_token for {name}: {data}")
    return token, dims


_INLINE_CODE_RE = re.compile(r"`+[^`\n]*?`+")


def _escape_latex_dollars(md: str) -> str:
    """Escape unescaped ``$`` outside fenced code blocks and inline code spans.

    Feishu's docx import treats ``$...$`` pairs as inline LaTeX math, which
    silently eats text between dollars in money-heavy docs (e.g.
    ``$600 ... $0.35`` collapses into a single equation block, swallowing
    everything in between). CommonMark's ``\\$`` escape is respected, so we
    rewrite ``$`` → ``\\$`` everywhere that isn't already inside a code
    span / fence (where dollars are literal anyway).
    """
    out_lines: List[str] = []
    in_fence = False
    fence_marker: Optional[str] = None
    for line in md.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = "```" if stripped.startswith("```") else "~~~"
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif fence_marker == marker:
                in_fence = False
                fence_marker = None
            out_lines.append(line)
            continue
        if in_fence:
            out_lines.append(line)
            continue
        # Mask inline code spans, transform text outside them.
        parts: List[str] = []
        last = 0
        for m in _INLINE_CODE_RE.finditer(line):
            parts.append(re.sub(r"(?<!\\)\$", r"\\$", line[last : m.start()]))
            parts.append(m.group(0))
            last = m.end()
        parts.append(re.sub(r"(?<!\\)\$", r"\\$", line[last:]))
        out_lines.append("".join(parts))
    return "".join(out_lines)


def _import_markdown(
    client: "FeishuClient",
    md_path: str,
    display_name: str,
) -> str:
    """Upload the markdown via ``ccm_import_open`` and start an import task
    that produces a temp ``docx`` mounted inside the hidden
    ``claude-skill-temp`` folder. Polls until the task reports success.
    Returns the temp doc id.
    """
    with open(md_path, "r", encoding="utf-8") as f:
        content = _escape_latex_dollars(f.read()).encode("utf-8")

    files = {
        "file_name": (None, "docx.md"),
        "parent_type": (None, "ccm_import_open"),
        "parent_node": (None, "/"),
        "size": (None, str(len(content))),
        "extra": (None, json.dumps({"obj_type": "docx", "file_extension": "md"})),
        "file": ("docx.md", content, "application/octet-stream"),
    }
    up = client.post("/open-apis/drive/v1/medias/upload_all", files=files)
    file_token = up.get("file_token")
    if not file_token:
        raise RuntimeError(f"md upload returned no file_token: {up}")

    def _start_task() -> dict:
        # Feishu's import_tasks API mounts files to drive root (mount_type=1 is
        # "MyDrive root", not arbitrary folder). We import to root, then MOVE
        # into the hidden temp folder right after the doc id is available.
        return client.post(
            "/open-apis/drive/v1/import_tasks",
            json={
                "file_extension": "md",
                "file_name": display_name,
                "file_token": file_token,
                "type": "docx",
                "point": {"mount_type": 1, "mount_key": ""},
            },
        )

    folder_token = get_temp_folder_token(client, allow_cache=True)
    task = _start_task()

    ticket = task.get("ticket")
    if not ticket:
        raise RuntimeError(f"import_tasks returned no ticket: {task}")

    deadline = time.time() + IMPORT_POLL_TIMEOUT
    while time.time() < deadline:
        data = client.get(f"/open-apis/drive/v1/import_tasks/{ticket}")
        result = data.get("result") or {}
        status = result.get("job_status")
        if status == 0:
            doc_id = result.get("token")
            if not doc_id:
                raise RuntimeError(f"import finished but no token: {result}")
            # Immediately move the temp doc into the hidden folder so it never
            # appears at drive root in the UI. If move fails the doc remains at
            # root but will still be cleaned up in the op's finally block.
            _move_to_temp_folder(client, doc_id, folder_token)
            return doc_id
        if status not in (1, 2):  # 1=processing, 2=upload done
            raise RuntimeError(f"import task failed: {result}")
        time.sleep(IMPORT_POLL_INTERVAL)
    raise RuntimeError(f"import task timed out after {IMPORT_POLL_TIMEOUT}s")


def _list_blocks(client: "FeishuClient", doc_id: str) -> List[dict]:
    """Paginate ``GET /docx/v1/documents/:id/blocks`` and return every block."""
    out: List[dict] = []
    page_token: Optional[str] = None
    while True:
        params = {"page_size": 500}
        if page_token:
            params["page_token"] = page_token
        data = client.get(f"/open-apis/docx/v1/documents/{doc_id}/blocks", **params)
        out.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
        if not page_token:
            break
    return out


def _walk_order(root: dict, by_id: dict) -> List[dict]:
    """Depth-first, document-order walk starting at ``root`` (exclusive).
    Returns the list of blocks in the order the descendant.create call
    should receive them."""
    out: List[dict] = []
    stack: List[str] = list(reversed(root.get("children") or []))
    seen: set = set()
    while stack:
        bid = stack.pop()
        if bid in seen:
            continue
        seen.add(bid)
        b = by_id.get(bid)
        if b is None:
            continue
        out.append(b)
        children = b.get("children") or []
        for cid in reversed(children):
            stack.append(cid)
    return out


def _collect_subtree(root_id: str, by_id: dict) -> List[dict]:
    """Return all blocks under ``root_id`` inclusive, in document order."""
    out: List[dict] = []
    stack: List[str] = [root_id]
    seen: set = set()
    # Use a manual DFS that preserves child order.
    def _dfs(bid: str) -> None:
        if bid in seen:
            return
        seen.add(bid)
        b = by_id.get(bid)
        if b is None:
            return
        out.append(b)
        for cid in b.get("children") or []:
            _dfs(cid)

    _dfs(root_id)
    return out


# Map of block_type -> the dict key that must be present after strip_block.
# Used only for a soft sanity check; never raises.
_REQUIRED_BODY_KEY = {
    2: "text",
    3: "heading1",
    4: "heading2",
    5: "heading3",
    6: "heading4",
    7: "heading5",
    8: "heading6",
    9: "heading7",
    10: "heading8",
    11: "heading9",
    12: "bullet",
    13: "ordered",
    14: "code",
    15: "quote",
    17: "todo",
    19: "callout",
    22: "divider",
    23: "file",
    24: "grid",
    25: "grid_column",
    26: "iframe",
    27: "image",
    31: "table",
    32: "table_cell",
    34: "quote_container",
    40: "add_ons",
    48: "link_preview",
}


def _sanity_check(block: dict, warnings: List[str]) -> None:
    btype = block.get("block_type")
    if btype == 1:
        return  # page root; we never emit this anyway
    key = _REQUIRED_BODY_KEY.get(btype)
    if key is None:
        warnings.append(
            f"unsupported block_type {btype} at {block.get('block_id')} — "
            "may be rejected by descendant.create"
        )
        return
    if key not in block:
        warnings.append(
            f"block {block.get('block_id')} type {btype} missing required key '{key}'"
        )
