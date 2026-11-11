"""Create a new Feishu docx.

Flow:
    1. POST /docx/v1/documents  with {title, folder_token?}
    2. If md_path: re-use the append pipeline to populate the empty doc.
    3. If parent_wiki: call wiki.v2.spaces.<space_id>.nodes.moveDocsToWiki
       to move the new docx into a wiki space under the given parent node.
"""
from __future__ import annotations

import sys
from typing import Any


def _feishu_url_for_docx(doc_id: str) -> str:
    # Even Realities tenant — but fall back to generic feishu.cn for portability.
    # The URL the user gets back is informational; any tenant prefix works for
    # opening in the browser as long as the doc_id is valid.
    return f"https://feishu.cn/docx/{doc_id}"


def _create_empty_docx(client, title: str, folder_token: str | None = None) -> str:
    """POST /docx/v1/documents  →  document_id.

    If folder_token is provided, the new doc is created inside that drive
    folder. Otherwise it lands at drive root.
    """
    body: dict[str, Any] = {"title": title}
    if folder_token:
        body["folder_token"] = folder_token
    resp = client.post("/open-apis/docx/v1/documents", json=body)
    data = resp.get("data", resp) or {}
    doc = data.get("document") or data
    doc_id = doc.get("document_id") or doc.get("document", {}).get("document_id")
    if not doc_id:
        raise RuntimeError(f"unexpected create response: {resp}")
    return doc_id


def _move_to_wiki(client, doc_id: str, parent_wiki_token: str) -> dict:
    """Move a docx into a wiki space under a parent node.

    parent_wiki_token is a wiki node token. We first GET the node to discover
    which space_id it lives in, then POST moveDocsToWiki.
    """
    # Discover space_id from the parent node
    node_info = client.get(
        "/open-apis/wiki/v2/spaces/get_node", token=parent_wiki_token
    )
    data = node_info.get("data", node_info) or {}
    node = data.get("node") or {}
    space_id = node.get("space_id")
    if not space_id:
        raise RuntimeError(
            f"could not resolve space_id from wiki node {parent_wiki_token}: {node_info}"
        )

    body = {
        "parent_wiki_token": parent_wiki_token,
        "obj_type": "docx",
        "obj_token": doc_id,
    }
    resp = client.post(
        f"/open-apis/wiki/v2/spaces/{space_id}/nodes/move_docs_to_wiki",
        json=body,
    )
    data = resp.get("data", resp) or {}
    return {
        "space_id": space_id,
        "wiki_token": data.get("wiki_token") or data.get("node", {}).get("node_token"),
        "raw": data,
    }


def create(
    client,
    title: str,
    *,
    parent_wiki: str | None = None,
    parent_folder: str | None = None,
    md_path: str | None = None,
    verbose: bool = False,
) -> dict:
    """Create a new docx (optionally populated from markdown, optionally placed
    in a drive folder or moved into a wiki space)."""
    # 1. Create empty doc (inside drive folder if parent_folder given)
    doc_id = _create_empty_docx(client, title, folder_token=parent_folder)
    if verbose:
        print(f"[create] new doc_id={doc_id}", file=sys.stderr)

    result: dict[str, Any] = {
        "ok": True,
        "doc_id": doc_id,
        "url": _feishu_url_for_docx(doc_id),
        "title": title,
    }

    # 2. Optionally populate
    if md_path:
        from feishu_skill.ops.append import append as op_append

        # append expects a URL it can resolve; give it the bare docx URL
        sub = op_append(client, result["url"], md_path, verbose=verbose)
        result["blocks_created"] = sub.get("blocks_appended", 0)
        result["images_uploaded"] = sub.get("images_uploaded", 0)
        result["mermaids_converted"] = sub.get("mermaids_converted", 0)
        result["tables_resized"] = sub.get("tables_resized", 0)
        if sub.get("warnings"):
            result["warnings"] = sub["warnings"]

    # 3. Optionally move into wiki
    if parent_wiki:
        try:
            wiki_info = _move_to_wiki(client, doc_id, parent_wiki)
            result["wiki_node_token"] = wiki_info.get("wiki_token")
            result["wiki_space_id"] = wiki_info.get("space_id")
        except Exception as e:
            result.setdefault("warnings", []).append(
                f"created docx but failed to move into wiki: {e}"
            )
            if verbose:
                print(f"[create] wiki move failed: {e}", file=sys.stderr)

    return result
