"""Thin requests wrapper for Feishu OpenAPI.

Usage:
    from feishu_skill.auth import load_token
    from feishu_skill.api import FeishuClient, FeishuAPIError
    c = FeishuClient(load_token())
    data = c.get("/open-apis/docx/v1/documents/<id>/blocks", page_size=500)
"""
from __future__ import annotations

import logging
import time
import warnings
from typing import Any, Dict, Optional

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

import requests

log = logging.getLogger(__name__)

import os as _os

# API base defaults to Feishu China (open.feishu.cn). International Lark users
# should set FEISHU_API_BASE=https://open.larksuite.com (or their tenant's
# region endpoint) — or pass `base=...` when constructing FeishuClient.
DEFAULT_BASE = _os.environ.get("FEISHU_API_BASE", "https://open.feishu.cn")
DEFAULT_TIMEOUT = 30
MAX_RETRIES = 3
RETRY_BACKOFF = 0.8  # seconds, exponential


class FeishuAPIError(Exception):
    """Raised when a Feishu API call returns a non-zero code or a network
    error after retries."""

    def __init__(
        self,
        code: int,
        msg: str,
        log_id: Optional[str] = None,
        path: Optional[str] = None,
    ):
        self.code = code
        self.msg = msg
        self.log_id = log_id
        self.path = path
        parts = [f"[{code}]"]
        if path:
            parts.append(path)
        parts.append(msg)
        if log_id:
            parts.append(f"(log_id={log_id})")
        super().__init__(" ".join(parts))


class FeishuClient:
    """Thin requests wrapper with auth headers, retry, and consistent errors.

    Methods return the ``data`` dict from the Feishu response on success and
    raise :class:`FeishuAPIError` on any non-zero ``code``.
    """

    def __init__(self, token: str, base: str = DEFAULT_BASE):
        if not token:
            raise ValueError("FeishuClient requires a non-empty token")
        self.token = token
        self.base = base.rstrip("/")
        self._session = requests.Session()

    # ---------- internals ----------

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}"}
        if extra:
            h.update(extra)
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Any = None,
        files: Any = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> Dict[str, Any]:
        if not path.startswith("/"):
            path = "/" + path
        url = f"{self.base}{path}"
        headers = self._headers()
        if json is not None and files is None:
            headers["Content-Type"] = "application/json"

        last_exc: Optional[Exception] = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                r = self._session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json if files is None else None,
                    files=files,
                    timeout=timeout,
                )
            except requests.RequestException as e:
                last_exc = e
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_BACKOFF * (2 ** (attempt - 1)))
                    continue
                raise FeishuAPIError(
                    code=-1,
                    msg=f"network error: {e}",
                    path=path,
                ) from e

            # Retry transient 5xx / 429.
            if r.status_code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES:
                log.debug(
                    "retrying %s %s (HTTP %s, attempt %s)",
                    method,
                    path,
                    r.status_code,
                    attempt,
                )
                time.sleep(RETRY_BACKOFF * (2 ** (attempt - 1)))
                continue

            log_id = r.headers.get("X-Tt-Logid") or r.headers.get("x-tt-logid")
            try:
                body = r.json()
            except ValueError:
                raise FeishuAPIError(
                    code=r.status_code,
                    msg=f"non-JSON response: {r.text[:300]}",
                    log_id=log_id,
                    path=path,
                )

            code = body.get("code", 0)
            if code != 0:
                raise FeishuAPIError(
                    code=code,
                    msg=body.get("msg") or body.get("error") or "unknown error",
                    log_id=log_id,
                    path=path,
                )
            return body.get("data", {}) or {}

        # Shouldn't reach here, but guard anyway.
        raise FeishuAPIError(
            code=-1,
            msg=f"exhausted retries: {last_exc}",
            path=path,
        )

    # ---------- public methods ----------

    def get(self, path: str, **params: Any) -> Dict[str, Any]:
        return self._request("GET", path, params=params or None)

    def post(
        self,
        path: str,
        json: Any = None,
        files: Any = None,
    ) -> Dict[str, Any]:
        return self._request("POST", path, json=json, files=files)

    def delete(self, path: str, json: Any = None) -> Dict[str, Any]:
        return self._request("DELETE", path, json=json)

    def patch(self, path: str, json: Any = None) -> Dict[str, Any]:
        return self._request("PATCH", path, json=json)
