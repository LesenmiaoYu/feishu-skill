"""Parse Feishu URLs and resolve wiki nodes to their backing docx_id.

Exposes:
    parse_feishu_url(url) -> dict with keys type, token, space_id
    resolve_to_docx(client, url) -> docx_id string
"""
from __future__ import annotations

import re
from typing import Dict, Optional
from urllib.parse import urlsplit

from .api import FeishuAPIError, FeishuClient

# Supported path segments → canonical type.
_TYPE_MAP = {
    "wiki": "wiki",
    "docx": "docx",
    "doc": "docx",  # legacy doc URLs get normalized to docx
    "sheets": "sheet",
    "base": "bitable",
}

# Matches /<segment>/<token> on either the Feishu China (feishu.cn) or
# International Lark (larksuite.com) domains. Feishu tokens use a base58-ish
# char set; keep it permissive.
_URL_RE = re.compile(
    r"(?:feishu\.cn|larksuite\.com)/(wiki|docx|doc|sheets|base)/([A-Za-z0-9]+)"
)


def parse_feishu_url(url: str) -> Dict[str, Optional[str]]:
    """Parse a Feishu URL into ``{type, token, space_id}``.

    ``type`` is one of ``wiki``, ``docx``, ``sheet``, ``bitable``. Query
    strings and tracking params (``?from=...``) are stripped. Raises
    ``ValueError`` on unrecognized URLs.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("parse_feishu_url: empty url")

    # Normalize — drop fragment and query, then match.
    try:
        split = urlsplit(url.strip())
    except Exception as e:
        raise ValueError(f"parse_feishu_url: cannot parse {url!r}: {e}")

    # Reconstruct host+path without query/fragment for the regex.
    host_path = f"{split.netloc}{split.path}"
    m = _URL_RE.search(host_path)
    if not m:
        raise ValueError(
            f"parse_feishu_url: not a recognized Feishu URL: {url!r}"
        )

    seg, token = m.group(1), m.group(2)
    canonical = _TYPE_MAP[seg]
    return {"type": canonical, "token": token, "space_id": None}


def resolve_to_docx(client: FeishuClient, url: str) -> str:
    """Return the underlying docx_id for a Feishu URL.

    - ``docx`` URLs: token is already the docx_id.
    - ``wiki`` URLs: call ``wiki/v2/spaces/get_node`` to resolve the node's
      ``obj_token``; require ``obj_type`` in {docx, doc}.
    - Anything else: ``ValueError``.
    """
    parsed = parse_feishu_url(url)
    t = parsed["type"]
    token = parsed["token"]

    if t == "docx":
        return token  # type: ignore[return-value]

    if t == "wiki":
        try:
            data = client.get(
                "/open-apis/wiki/v2/spaces/get_node",
                token=token,
            )
        except FeishuAPIError as e:
            raise ValueError(
                f"resolve_to_docx: wiki node lookup failed for {token}: {e}"
            )
        node = (data or {}).get("node") or {}
        obj_type = node.get("obj_type")
        obj_token = node.get("obj_token")
        if not obj_token:
            raise ValueError(
                f"resolve_to_docx: wiki node {token} has no obj_token"
            )
        if obj_type not in ("docx", "doc"):
            raise ValueError(
                f"resolve_to_docx: wiki node {token} is obj_type={obj_type!r}, "
                "not a docx-compatible target"
            )
        return obj_token

    raise ValueError(
        f"resolve_to_docx: URL type {t!r} is not a docx-compatible target"
    )
