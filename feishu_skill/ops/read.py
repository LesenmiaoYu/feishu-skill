"""Read op: resolve URL → fetch blocks → render markdown."""
from __future__ import annotations

from ..doc_reader import blocks_to_markdown, list_all_blocks
from ..url_resolve import resolve_to_docx


def read(client, url: str, *, include_image_urls: bool = False) -> str:
    """Resolve URL → docx_id, fetch blocks, render to markdown."""
    doc_id = resolve_to_docx(client, url)
    blocks = list_all_blocks(client, doc_id)
    return blocks_to_markdown(
        blocks,
        client=client,
        include_image_urls=include_image_urls,
    )
