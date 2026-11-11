"""Preview exact skill temp document names older than 24 hours.

Deletion requires apply=True. Root-level legacy candidates additionally require
include_legacy=True. Unknown timestamps, recent files and other names are skipped.
"""
from __future__ import annotations

import sys
import time
from typing import Any


def _list_folder(client, folder_token: str) -> list[dict]:
    out: list[dict] = []
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {"page_size": 200, "folder_token": folder_token}
        if page_token:
            params["page_token"] = page_token
        data = client.get("/open-apis/drive/v1/files", **params)
        out.extend(data.get("files", []) or [])
        if not data.get("has_more"):
            break
        page_token = data.get("next_page_token")
        if not page_token:
            break
    return out


def _list_root(client) -> list[dict]:
    out: list[dict] = []
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {"page_size": 200}
        if page_token:
            params["page_token"] = page_token
        data = client.get("/open-apis/drive/v1/files", **params)
        out.extend(data.get("files", []) or [])
        if not data.get("has_more"):
            break
        page_token = data.get("next_page_token")
        if not page_token:
            break
    return out


def cleanup_temps(client, *, verbose: bool = False, apply: bool = False, include_legacy: bool = False) -> dict:
    from feishu_skill.md_parser import (  # type: ignore
        find_temp_folder,
        LEGACY_TEMP_PREFIXES,
    )

    failed: list[dict] = []
    folder_deleted = 0
    legacy_deleted = 0
    candidates: list[dict] = []

    def eligible(f):
        if f.get("type") != "docx" or f.get("name") not in LEGACY_TEMP_PREFIXES or not f.get("token"):
            return False
        try:
            modified = float(f.get("modified_time") or f.get("created_time") or 0)
        except (ValueError, TypeError):
            return False
        if modified > 1e12:
            modified /= 1000
        return modified > 0 and time.time() - modified >= 86400

    # Pass 1: contents of claude-skill-temp
    folder_token = find_temp_folder(client)
    if folder_token:
        items = _list_folder(client, folder_token)
        if verbose:
            print(f"[cleanup] {len(items)} item(s) in claude-skill-temp", file=sys.stderr)
        for f in items:
            if not eligible(f):
                continue
            token = f.get("token")
            ftype = f.get("type") or "docx"
            candidates.append({"token": token, "name": f.get("name"), "location": "temp_folder"})
            if not apply:
                continue
            try:
                client.delete(f"/open-apis/drive/v1/files/{token}?type={ftype}")
                folder_deleted += 1
            except Exception as e:  # noqa: BLE001
                failed.append({"token": token, "name": f.get("name"), "error": str(e)})
    elif verbose:
        print("[cleanup] no claude-skill-temp folder present", file=sys.stderr)

    # Pass 2: legacy orphans in drive root
    root_items = _list_root(client) if include_legacy else []
    if verbose:
        print(f"[cleanup] scanning {len(root_items)} root item(s) for legacy orphans", file=sys.stderr)
    for f in root_items:
        name = f.get("name") or ""
        ftype = f.get("type")
        if not eligible(f):
            continue
        token = f.get("token")
        candidates.append({"token": token, "name": name, "location": "drive_root"})
        if not apply:
            continue
        try:
            client.delete(f"/open-apis/drive/v1/files/{token}?type=docx")
            legacy_deleted += 1
        except Exception as e:  # noqa: BLE001
            failed.append({"token": token, "name": name, "error": str(e)})

    return {
        "ok": not failed,
        "dry_run": not apply,
        "candidates": candidates,
        "folder_deleted": folder_deleted,
        "legacy_root_deleted": legacy_deleted,
        "total_deleted": folder_deleted + legacy_deleted,
        "failed": failed,
    }
