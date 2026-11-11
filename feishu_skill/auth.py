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
import fcntl
import tempfile
from contextlib import contextmanager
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
    fd, tmp = tempfile.mkstemp(prefix=".feishu-auth-", dir=os.path.dirname(STORAGE_PATH))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STORAGE_PATH)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------- public API ----------

def _entry_app_id(entry: Dict[str, Any]) -> str | None:
    return entry.get("appId") or (entry.get("extra") or {}).get("appId")


def _first_token_entry(obj: Dict[str, Any], app_id: str | None = None) -> Tuple[str, Dict[str, Any]]:
    """Select the configured app's login; never guess between multiple logins."""
    tokens = obj.get("tokens") or {}
    if not tokens:
        raise FeishuAuthError(
            "No cached tokens in lark-mcp storage. Run `lark-mcp login ...`."
        )
    app_id = app_id or os.environ.get("FEISHU_APP_ID")
    local = obj.get("localTokens") or {}
    if app_id:
        selected = local.get(app_id)
        if selected in tokens and isinstance(tokens[selected], dict) and _entry_app_id(tokens[selected]) == app_id:
            return selected, tokens[selected]
        candidates = {k: v for k, v in tokens.items()
                      if isinstance(v, dict) and _entry_app_id(v) == app_id}
    else:
        mapped = {k: tokens[k] for app, k in local.items()
                  if k in tokens and isinstance(tokens[k], dict)
                  and _entry_app_id(tokens[k]) == app}
        candidates = mapped or tokens
    if len(candidates) != 1:
        raise FeishuAuthError(
            "Cached login is missing or ambiguous. Set FEISHU_APP_ID for the intended app; "
            "repair its local login reference before retrying. No credentials were changed."
        )
    outer_key = next(iter(candidates))
    entry = tokens[outer_key]
    if not isinstance(entry, dict) or "token" not in entry:
        raise FeishuAuthError("Token entry is malformed (missing 'token').")
    return outer_key, entry


def refresh_if_needed(token_data: Dict[str, Any], *, force: bool = False) -> str:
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
    if not force and isinstance(expires_at, (int, float)) and expires_at - now > REFRESH_LEEWAY:
        return access

    # lark-mcp stores these under `extra` in the token entry, not at the
    # top level. Fall back to `extra` if the top-level keys are missing so
    # the skill can auto-renew without re-login.
    extra = token_data.get("extra") or {}
    refresh = token_data.get("refreshToken") or extra.get("refreshToken")
    client_id = token_data.get("appId") or extra.get("appId")
    client_secret = token_data.get("appSecret") or extra.get("appSecret")
    if not (refresh and client_id and client_secret):
        # No way to refresh; surface the current token and let the caller
        # hit a 401 if it's actually dead. If it's already expired, fail fast.
        if force or (isinstance(expires_at, (int, float)) and expires_at <= now):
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
        raise FeishuAuthError(f"Refresh request failed ({type(e).__name__}).") from None

    try:
        body = r.json()
    except Exception:
        raise FeishuAuthError(
            f"Refresh returned non-JSON (HTTP {r.status_code})."
        )

    # v2 oauth/token responses return fields at the top level.
    code = body.get("code", 0)
    if r.status_code >= 400 or code or body.get("error"):
        # Another MCP process may have rotated the same login while we waited.
        obj, _ = _read_storage()
        app_id = _entry_app_id(token_data)
        pointer = (obj.get("localTokens") or {}).get(app_id)
        updated = (obj.get("tokens") or {}).get(pointer) or {}
        if (
            pointer and pointer != access
            and isinstance(updated, dict)
            and updated.get("token") == pointer
            and _entry_app_id(updated) == app_id
            and updated.get("expiresAt", 0) > now + REFRESH_LEEWAY
        ):
            return updated["token"]
        raise FeishuAuthError(
            f"Refresh failed (HTTP {r.status_code}, code={code}). "
            "The existing login could not be renewed; sign in again without expanding scopes."
        )

    new_access = body.get("access_token")
    new_refresh = body.get("refresh_token") or refresh
    expires_in = body.get("expires_in")
    if not new_access:
        raise FeishuAuthError(
            "Refresh response missing access_token. Response contents omitted."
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
        # Check both top-level and nested `extra` for refreshToken.
        match_key = None
        for k, v in old_tokens.items():
            if not isinstance(v, dict):
                continue
            v_extra = v.get("extra") or {}
            v_refresh = v.get("refreshToken") or v_extra.get("refreshToken")
            if _entry_app_id(v) == client_id and (v_refresh == refresh or v.get("token") == access):
                match_key = k
                break
        if match_key is None:
            raise FeishuAuthError("Login changed during refresh; refusing to overwrite another cached login.")
        if match_key is not None:
            # Merge updated fields at BOTH levels so lark-mcp (which reads
            # from `extra`) and the skill stay in sync.
            entry = old_tokens.pop(match_key)
            entry["token"] = new_access
            entry["refreshToken"] = new_refresh
            if isinstance(expires_in, (int, float)):
                entry["expiresAt"] = now + float(expires_in)
            e_extra = entry.get("extra") or {}
            e_extra["refreshToken"] = new_refresh
            # Some lark-mcp versions also cache the raw oauth response here.
            e_extra_token = e_extra.get("token") or {}
            if isinstance(e_extra_token, dict):
                e_extra_token["access_token"] = new_access
                e_extra_token["refresh_token"] = new_refresh
                if isinstance(expires_in, (int, float)):
                    e_extra_token["expires_in"] = expires_in
                e_extra["token"] = e_extra_token
            entry["extra"] = e_extra
            # Re-key by new access token (matching lark-mcp convention).
            old_tokens[new_access] = entry
            obj["tokens"] = old_tokens
            # Keep lark-mcp's app-to-token lookup aligned with the rotated key.
            for app_id, token_key in (obj.get("localTokens") or {}).items():
                if token_key in (match_key, access):
                    obj["localTokens"][app_id] = new_access
            _write_storage(obj, key)
    except (FeishuAuthError, OSError) as e:
        raise FeishuAuthError("Token refreshed but could not be saved safely; retry from the shared login cache.") from e

    return new_access


@contextmanager
def _auth_lock():
    """Serialize local skill refreshes, whose refresh tokens rotate on use."""
    fd = os.open(STORAGE_PATH + ".auth.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as lock:
        deadline = time.monotonic() + 20
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise FeishuAuthError("Another local authorization refresh is still running; retry shortly.")
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def load_token(app_id: str | None = None, *, rejected_token: str | None = None) -> str:
    """Return a currently-valid Feishu user access token.

    Reads and decrypts lark-mcp's storage.json, auto-refreshes if expiring.
    """
    with _auth_lock():
        obj, key = _read_storage()
        outer, entry = _first_token_entry(obj, app_id)
        access = refresh_if_needed(entry, force=bool(rejected_token and entry["token"] == rejected_token))
        # Repair an orphaned reference only when selection was unambiguous.
        fresh, key = _read_storage()
        selected_app = _entry_app_id(entry)
        local = fresh.get("localTokens") or {}
        if selected_app and local.get(selected_app) not in fresh.get("tokens", {}):
            fresh.setdefault("localTokens", {})[selected_app] = access
            _write_storage(fresh, key)
        return access
