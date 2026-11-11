"""Patch a single block's text content.

v1 scope (per spec): only Text (2) and Heading1-6 (3-8) blocks. Tables, images,
code blocks, etc. are rejected with a clear error — the caller should use
`write` or `insert` + delete instead.
"""
from __future__ import annotations

import sys
from typing import Any

# Block type IDs we know how to patch via simple text replacement
_TEXTLIKE_TYPES = {2, 3, 4, 5, 6, 7, 8, 12, 13, 15, 17}  # text, H1-H6, bullet, ordered, quote, todo
_TEXTLIKE_FIELDS = {
    2: "text",
    3: "heading1",
    4: "heading2",
    5: "heading3",
    6: "heading4",
    7: "heading5",
    8: "heading6",
    12: "bullet",
    13: "ordered",
    15: "quote",
    17: "todo",
}


def _get_block(client, doc_id: str, block_id: str) -> dict:
    resp = client.get(f"/open-apis/docx/v1/documents/{doc_id}/blocks/{block_id}")
    data = resp.get("data", resp) or {}
    return data.get("block") or data


def patch(
    client,
    url: str,
    *,
    block_id: str,
    content: str,
    verbose: bool = False,
) -> dict:
    from feishu_skill.url_resolve import resolve_to_docx  # type: ignore

    doc_id = resolve_to_docx(client, url)
    block = _get_block(client, doc_id, block_id)
    btype = block.get("block_type")
    if btype not in _TEXTLIKE_TYPES:
        raise RuntimeError(
            f"patch only supports text-like blocks (type in {sorted(_TEXTLIKE_TYPES)}); "
            f"block {block_id} has type {btype}. Use `write` or `insert` for structural edits."
        )
    field = _TEXTLIKE_FIELDS[btype]

    # Build a fresh text-body payload. We replace the entire elements array
    # with a single unstyled text_run — preserving styling on a patch is not
    # in v1 scope.
    body: dict[str, Any] = {
        "requests": [
            {
                "block_id": block_id,
                "update_text_elements": {
                    "elements": [
                        {
                            "text_run": {
                                "content": content,
                                "text_element_style": {},
                            }
                        }
                    ]
                },
            }
        ]
    }

    if verbose:
        print(
            f"[patch] doc={doc_id} block={block_id} type={btype} field={field}",
            file=sys.stderr,
        )

    resp = client.patch(
        f"/open-apis/docx/v1/documents/{doc_id}/blocks/batch_update",
        json=body,
    )
    return {
        "ok": True,
        "url": url,
        "doc_id": doc_id,
        "block_id": block_id,
        "block_type": btype,
        "raw": resp.get("data", resp),
    }
