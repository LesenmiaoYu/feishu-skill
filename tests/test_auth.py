"""Offline regressions for shared OAuth state and bounded request recovery."""
import copy
import io
import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feishu_skill import auth
from feishu_skill.api import FeishuClient, FeishuAPIError
from feishu_skill.__main__ import main


def entry(token="old", app="test-app", expired=True):
    return {"token": token, "expiresAt": time.time() + (-60 if expired else 3600),
            "extra": {"appId": app, "appSecret": "fixture-secret",
                      "refreshToken": "fixture-refresh",
                      "token": {"access_token": token, "refresh_token": "fixture-refresh"}}}


def response(body, status=200):
    r = Mock(status_code=status, headers={})
    r.json.return_value = body
    return r


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "storage.json")
        self.key = b"a" * 32
        for p in (patch.object(auth, "STORAGE_PATH", self.path),
                  patch.object(auth, "_keychain_get_key", return_value=self.key),
                  patch.dict(os.environ, {}, clear=True)):
            p.start(); self.addCleanup(p.stop)

    def store(self, entries=None, local=None):
        data = {"tokens": entries or {"old": entry()},
                "localTokens": local if local is not None else {"test-app": "old"},
                "clients": {"untouched": {"name": "fixture"}}}
        auth._write_storage(data, self.key)
        return data

    def read(self):
        return auth._read_storage()[0]

    def refresh_response(self):
        return response({"access_token": "new", "refresh_token": "new-refresh", "expires_in": 7200})

    def test_rotation_preserves_other_logins_and_updates_local_reference(self):
        other = entry("other", "another-app", False)
        self.store({"old": entry(), "other": other}, {"test-app": "old", "another-app": "other"})
        with patch.object(auth.requests, "post", return_value=self.refresh_response()) as post:
            self.assertEqual(auth.load_token("test-app"), "new")
        d = self.read()
        self.assertNotIn("old", d["tokens"])
        self.assertEqual(d["tokens"]["other"], other)
        self.assertEqual(d["localTokens"], {"test-app": "new", "another-app": "other"})
        self.assertEqual(d["tokens"]["new"]["extra"]["token"]["refresh_token"], "new-refresh")
        self.assertEqual(d["clients"], {"untouched": {"name": "fixture"}})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        post.assert_called_once()

    def test_fresh_login_does_not_refresh(self):
        self.store({"old": entry(expired=False)})
        with patch.object(auth.requests, "post") as post:
            self.assertEqual(auth.load_token(), "old")
        post.assert_not_called()

    def test_unambiguous_orphan_reference_is_repaired(self):
        self.store({"old": entry(expired=False)}, {"test-app": "missing"})
        self.assertEqual(auth.load_token(), "old")
        self.assertEqual(self.read()["localTokens"]["test-app"], "old")

    def test_multiple_logins_are_not_guessed(self):
        self.store({"old": entry(), "other": entry("other", "other-app")}, {})
        before = Path(self.path).read_bytes()
        with self.assertRaises(auth.FeishuAuthError):
            auth.load_token()
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_missing_refresh_target_never_overwrites_other_login(self):
        self.store({"other": entry("other", "another-app", False)}, {"another-app": "other"})
        before = Path(self.path).read_bytes()
        with patch.object(auth.requests, "post", return_value=self.refresh_response()):
            with self.assertRaises(auth.FeishuAuthError):
                auth.refresh_if_needed(entry())
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_parallel_skill_calls_rotate_only_once(self):
        self.store()
        def renew(*a, **kw):
            time.sleep(0.05)
            return self.refresh_response()
        with patch.object(auth.requests, "post", side_effect=renew) as post:
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(lambda _: auth.load_token(), range(2))), ["new", "new"])
        post.assert_called_once()

    def test_rejected_cached_token_forces_one_refresh(self):
        self.store({"old": entry(expired=False)})
        with patch.object(auth.requests, "post", return_value=self.refresh_response()) as post:
            self.assertEqual(auth.load_token(rejected_token="old"), "new")
        post.assert_called_once()

    def test_concurrent_mcp_rotation_is_reused(self):
        self.store()
        def renew(*a, **kw):
            self.store({"new": entry("new", expired=False)}, {"test-app": "new"})
            return response({"code": 20073, "msg": "invalid_grant"}, 400)
        with patch.object(auth.requests, "post", side_effect=renew):
            self.assertEqual(auth.load_token(), "new")

    def test_failed_refresh_does_not_reuse_cross_app_pointer(self):
        original = entry()
        other = entry("other", "other-app", False)
        self.store({"other": other}, {"test-app": "other"})
        before = Path(self.path).read_bytes()
        with patch.object(auth.requests, "post", return_value=response({"code": 20073}, 400)):
            with self.assertRaises(auth.FeishuAuthError):
                auth.refresh_if_needed(original)
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_failed_refresh_rejects_mismatched_token_key(self):
        self.store({"new": entry("different", expired=False)}, {"test-app": "new"})
        with patch.object(auth.requests, "post", return_value=response({"code": 20073}, 400)):
            with self.assertRaises(auth.FeishuAuthError):
                auth.refresh_if_needed(entry())

    def test_refresh_errors_do_not_echo_response_secrets(self):
        self.store()
        for body in ({"refresh_token": "do-not-print"}, {"code": 20073, "msg": "do-not-print"}):
            with patch.object(auth.requests, "post", return_value=response(body)):
                with self.assertRaises(auth.FeishuAuthError) as caught:
                    auth.load_token()
                self.assertNotIn("do-not-print", str(caught.exception))


class ApiTests(unittest.TestCase):
    def client(self, responses):
        refresh = Mock(return_value="new")
        c = FeishuClient("old", token_refresh=refresh)
        c._session.request = Mock(side_effect=responses)
        return c, refresh

    def test_expired_token_retries_once_with_new_header(self):
        c, refresh = self.client([response({"code": 99991677}), response({"code": 0, "data": {"ok": True}})])
        self.assertTrue(c.get("/open-apis/test")["ok"])
        refresh.assert_called_once_with("old")
        self.assertEqual(c._session.request.call_args.kwargs["headers"]["Authorization"], "Bearer new")

    def test_persistent_auth_failure_stops_after_one_refresh(self):
        c, refresh = self.client([response({"code": 99991677}), response({"code": 99991677})])
        with self.assertRaises(FeishuAPIError): c.get("/open-apis/test")
        self.assertEqual(c._session.request.call_count, 2)
        refresh.assert_called_once()

    def test_permissions_and_unsupported_identity_do_not_refresh(self):
        for body in ({"code": 99991679}, {"code": 99991672},
                     {"code": 99991668, "msg": "user access token not support"}):
            c, refresh = self.client([response(body)])
            with self.assertRaises(FeishuAPIError): c.get("/open-apis/test")
            refresh.assert_not_called()

    def test_multipart_auth_rejection_does_not_replay_file_stream(self):
        c, refresh = self.client([response({"code": 99991677})])
        with self.assertRaises(FeishuAPIError): c.post("/open-apis/test", files={"file": io.BytesIO(b"test")})
        refresh.assert_not_called()
        self.assertEqual(c._session.request.call_count, 1)

    def test_uncertain_write_is_not_retried(self):
        import requests
        c, refresh = self.client([requests.Timeout("fixture timeout")])
        with self.assertRaises(FeishuAPIError): c.post("/open-apis/test", json={"a": 1})
        self.assertEqual(c._session.request.call_count, 1)

    def test_http_error_without_api_error_code_is_not_success(self):
        for status, body in ((500, {"error": "server failure"}), (403, {"code": 0})):
            c, refresh = self.client([response(body, status)])
            with self.assertRaises(FeishuAPIError) as caught:
                c.post("/open-apis/test", json={"a": 1})
            self.assertEqual(caught.exception.code, status)
            self.assertEqual(c._session.request.call_count, 1)
            refresh.assert_not_called()

    def test_explicit_app_remains_pinned_when_cache_rotates(self):
        with patch.object(auth, "load_token", side_effect=["old", "new"]) as load, patch.object(
            auth, "_read_storage", return_value=({"tokens": {}}, b"a" * 32)
        ):
            client = FeishuClient.from_local_auth("test-app")
            self.assertEqual(client._token_refresh("old"), "new")
        self.assertEqual(load.call_args.args, ("test-app",))
        self.assertEqual(load.call_args.kwargs, {"rejected_token": "old"})

    def test_default_app_race_fails_without_switching_logins(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            auth, "load_token", return_value="old"
        ), patch.object(auth, "_read_storage", return_value=({
            "tokens": {"other": entry("other", "another-app", False)},
            "localTokens": {"another-app": "other"},
        }, b"a" * 32)):
            with self.assertRaisesRegex(auth.FeishuAuthError, "intended app"):
                FeishuClient.from_local_auth()

    def test_auth_check_only_reads_and_omits_identity(self):
        client = Mock()
        client.get.return_value = {"name": "do-not-print", "email": "private@example.invalid"}
        out = io.StringIO()
        with patch("feishu_skill.__main__._make_client", return_value=client), redirect_stdout(out):
            self.assertEqual(main(["auth-check"]), 0)
        self.assertEqual([c[0] for c in client.mock_calls], ["get"])
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "authenticated": True, "read_verified": True})


if __name__ == "__main__":
    unittest.main()
