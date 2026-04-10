"""Auth helpers for the feishu skill.

Decrypts the lark-mcp-cached OAuth user token from
~/Library/Application Support/lark-mcp-nodejs/storage.json using an
AES-256-CBC key stored in the macOS Keychain (service=lark-mcp,
account=encryption-key).

Exposes:
  load_token()            -> str
  refresh_if_needed(dict) -> str
  FeishuAuthError
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
import warnings
from binascii import hexlify, unhexlify
from typing import Any, Dict, Tuple

# LibreSSL on macOS triggers a NotOpenSSLWarning from urllib3; silence it.
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

try:
    from Crypto.Cipher import AES
    from Crypto.Random import get_random_bytes
except Exception as e:  # pragma: no cover
    raise ImportError(
        "pycryptodome is required for feishu_skill.auth"
    ) from e

import requests

log = logging.getLogger(__name__)

STORAGE_PATH = os.path.expanduser(
    "~/Library/Application Support/lark-mcp-nodejs/storage.json"
)
KEYCHAIN_SERVICE = "lark-mcp"
KEYCHAIN_ACCOUNT = "encryption-key"
BASE = os.environ.get("FEISHU_API_BASE", "https://open.feishu.cn")
REFRESH_PATH = "/open-apis/authen/v2/oauth/token"
# Refresh if within this many seconds of expiry.
REFRESH_LEEWAY = 5 * 60


class FeishuAuthError(Exception):
    """Raised for any auth-layer failure (keychain, decrypt, refresh, etc.)."""


# ---------- keychain ----------

def _keychain_get_key() -> bytes:
    """Return the raw 32-byte AES key from the macOS Keychain."""
    try:
        out = subprocess.check_output(
            [
                "security",
                "find-generic-password",
                "-s",
                KEYCHAIN_SERVICE,
                "-a",
                KEYCHAIN_ACCOUNT,
                "-w",
            ],
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as e:
        raise FeishuAuthError(
            "Could not read lark-mcp encryption key from macOS Keychain "
            f"(service={KEYCHAIN_SERVICE}, account={KEYCHAIN_ACCOUNT}). "
            f"stderr={e.stderr.decode('utf-8', 'replace').strip()}. "
            "Has lark-mcp been installed and logged in?"
        )
    hex_key = out.decode("utf-8").strip()
    if len(hex_key) != 64:
        raise FeishuAuthError(
            f"Unexpected lark-mcp key length from keychain: {len(hex_key)} "
            "chars (expected 64 hex chars / 32 bytes)."
        )
    try:
        return unhexlify(hex_key)
    except Exception as e:
        raise FeishuAuthError(f"Keychain key is not valid hex: {e}")


# ---------- crypto ----------

def _pkcs7_pad(data: bytes, block: int = 16) -> bytes:
    pad_len = block - (len(data) % block)
    return data + bytes([pad_len] * pad_len)


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        raise FeishuAuthError("Empty plaintext after decrypt.")
    pad = data[-1]
    if pad < 1 or pad > 16 or data[-pad:] != bytes([pad] * pad):
        # Fallback: some implementations may not use strict PKCS7. Strip
        # only if the tail looks like padding.
        raise FeishuAuthError("Invalid PKCS7 padding on decrypted storage.")
    return data[:-pad]


def _decrypt_storage(raw: str, key: bytes) -> Dict[str, Any]:
    if ":" not in raw:
        raise FeishuAuthError(
            "storage.json is not in <iv_hex>:<ciphertext_hex> form."
        )
    iv_hex, ct_hex = raw.split(":", 1)
    try:
        iv = unhexlify(iv_hex.strip())
        ct = unhexlify(ct_hex.strip())
    except Exception as e:
        raise FeishuAuthError(f"storage.json hex decode failed: {e}")
    try:
        cipher = AES.new(key, AES.MODE_CBC, iv)
        pt = cipher.decrypt(ct)
    except Exception as e:
        raise FeishuAuthError(f"AES decrypt failed: {e}")
    pt = _pkcs7_unpad(pt)
    try:
        return json.loads(pt.decode("utf-8"))
    except Exception as e:
        raise FeishuAuthError(f"Decrypted storage is not valid JSON: {e}")


def _encrypt_storage(obj: Dict[str, Any], key: bytes) -> str:
    plaintext = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    iv = get_random_bytes(16)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    ct = cipher.encrypt(_pkcs7_pad(plaintext))
    return f"{hexlify(iv).decode()}:{hexlify(ct).decode()}"


def _read_storage() -> Tuple[Dict[str, Any], bytes]:
    if not os.path.exists(STORAGE_PATH):
        raise FeishuAuthError(
            f"lark-mcp storage not found at {STORAGE_PATH}. "
            "Run `lark-mcp login ...` first."
        )
    with open(STORAGE_PATH, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    key = _keychain_get_key()
    obj = _decrypt_storage(raw, key)
    if not isinstance(obj, dict) or "tokens" not in obj:
        raise FeishuAuthError(
            "Decrypted storage missing 'tokens' key — unexpected shape."
        )
    return obj, key


def _write_storage(obj: Dict[str, Any], key: bytes) -> None:
    encoded = _encrypt_storage(obj, key)
    tmp = STORAGE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(encoded)
    os.replace(tmp, STORAGE_PATH)


# ---------- public API ----------

def _first_token_entry(obj: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    tokens = obj.get("tokens") or {}
    if not tokens:
        raise FeishuAuthError(
            "No cached tokens in lark-mcp storage. Run `lark-mcp login ...`."
        )
    outer_key = next(iter(tokens))
    entry = tokens[outer_key]
    if not isinstance(entry, dict) or "token" not in entry:
        raise FeishuAuthError("Token entry is malformed (missing 'token').")
    return outer_key, entry


def refresh_if_needed(token_data: Dict[str, Any]) -> str:
    """Given the inner token entry dict, return a valid access token.

    If expiresAt is within REFRESH_LEEWAY, call the refresh endpoint, persist
    the new token back to storage.json, and return the new access token.
    Otherwise return the current access token unchanged.
    """
    access = token_data.get("token")
    if not access:
        raise FeishuAuthError("Token entry has no 'token' field.")

    expires_at = token_data.get("expiresAt")
    now = time.time()
    if isinstance(expires_at, (int, float)) and expires_at - now > REFRESH_LEEWAY:
        return access

    refresh = token_data.get("refreshToken")
    client_id = token_data.get("appId")
    client_secret = token_data.get("appSecret")
    if not (refresh and client_id and client_secret):
        # No way to refresh; surface the current token and let the caller
        # hit a 401 if it's actually dead. If it's already expired, fail fast.
        if isinstance(expires_at, (int, float)) and expires_at <= now:
            raise FeishuAuthError(
                "Access token expired and no refresh_token/appId/appSecret "
                "available to renew it. Run `lark-mcp login ...`."
            )
        return access

    log.debug("refreshing feishu access token (expires_at=%s)", expires_at)
    try:
        r = requests.post(
            f"{BASE}{REFRESH_PATH}",
            json={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh,
            },
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
    except requests.RequestException as e:
        raise FeishuAuthError(f"Refresh request failed: {e}")

    try:
        body = r.json()
    except Exception:
        raise FeishuAuthError(
            f"Refresh returned non-JSON (HTTP {r.status_code}): {r.text[:300]}"
        )

    # v2 oauth/token responses return fields at the top level.
    code = body.get("code", 0)
    if code and code != 0:
        raise FeishuAuthError(
            f"Refresh failed: code={code} msg={body.get('msg') or body.get('error')}"
        )

    new_access = body.get("access_token")
    new_refresh = body.get("refresh_token") or refresh
    expires_in = body.get("expires_in")
    if not new_access:
        raise FeishuAuthError(
            f"Refresh response missing access_token: {body}"
        )

    token_data["token"] = new_access
    token_data["refreshToken"] = new_refresh
    if isinstance(expires_in, (int, float)):
        token_data["expiresAt"] = now + float(expires_in)

    # Persist back to storage.json. Need the full envelope + key.
    try:
        obj, key = _read_storage()
        # Replace the matching token entry. Outer key is the old access token.
        old_tokens = obj.get("tokens") or {}
        # Find entry matching our refreshToken (most reliable) or old token.
        match_key = None
        for k, v in old_tokens.items():
            if not isinstance(v, dict):
                continue
            if v.get("refreshToken") == refresh or v.get("token") == access:
                match_key = k
                break
        if match_key is None:
            match_key = next(iter(old_tokens), None)
        if match_key is not None:
            # Merge updated fields.
            entry = old_tokens.pop(match_key)
            entry.update(
                {
                    "token": new_access,
                    "refreshToken": new_refresh,
                }
            )
            if isinstance(expires_in, (int, float)):
                entry["expiresAt"] = now + float(expires_in)
            # Re-key by new access token (matching lark-mcp convention).
            old_tokens[new_access] = entry
            obj["tokens"] = old_tokens
            _write_storage(obj, key)
    except FeishuAuthError:
        # Non-fatal: we still have a valid access token in memory.
        log.warning("refreshed token but failed to persist storage.json")

    return new_access


def load_token() -> str:
    """Return a currently-valid Feishu user access token.

    Reads and decrypts lark-mcp's storage.json, auto-refreshes if expiring.
    """
    obj, _key = _read_storage()
    _outer, entry = _first_token_entry(obj)
    return refresh_if_needed(entry)
