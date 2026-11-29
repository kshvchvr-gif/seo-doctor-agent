"""Tests for Token Guard: refresh decisions, secret writes, redaction, dashboard."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from src import dashboard
from src.token_guard import main as guard
from src.token_guard import providers, seed_from_env, state as store
from src.token_guard.vault import Vault


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self.payload


class RefreshDecisionTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)

    def test_fresh_token_is_skipped(self):
        record = {"expires_at": "2026-12-20T00:00:00Z"}
        need, reason = store.needs_refresh(record, 7, self.now)
        self.assertFalse(need)
        self.assertIn("valid for", reason)

    def test_expiring_and_expired_tokens_are_refreshed(self):
        for expiry, fragment in (("2026-12-02T00:00:00Z", "expires in"),
                                 ("2026-11-01T00:00:00Z", "already expired")):
            need, reason = store.needs_refresh({"expires_at": expiry}, 7, self.now)
            self.assertTrue(need)
            self.assertIn(fragment, reason)

    def test_missing_expiry_forces_first_refresh(self):
        need, _ = store.needs_refresh({}, 7, self.now)
        self.assertTrue(need)

    def test_never_expiring_token_is_skipped(self):
        need, reason = store.needs_refresh({"never_expires": True}, 7, self.now)
        self.assertFalse(need)
        self.assertIn("does not expire", reason)


class ProviderTests(unittest.TestCase):
    def test_google_refresh_returns_expiry(self):
        spec = providers.PROVIDERS["youtube"]
        creds = {"client_id": "cid", "client_secret": "sec", "refresh_token": "rt"}
        response = FakeResponse({"access_token": "ya29.SECRETVALUE", "expires_in": 3600})
        with patch.object(providers.requests, "post", return_value=response) as post:
            result = providers.refresh(spec, creds)
        self.assertEqual(result["access_token"], "ya29.SECRETVALUE")
        self.assertEqual(result["lifetime"], 3600)
        self.assertTrue(result["expires_at"].endswith("Z"))
        self.assertIn("grant_type", post.call_args.kwargs["data"])
        self.assertEqual(post.call_args.kwargs["data"]["refresh_token"], "rt")

    def test_pinterest_uses_basic_auth_and_rotates_refresh_token(self):
        spec = providers.PROVIDERS["pinterest"]
        creds = {"client_id": "app", "client_secret": "secret", "refresh_token": "old"}
        response = FakeResponse({"access_token": "new-access", "refresh_token": "new-refresh",
                                 "expires_in": 2592000})
        with patch.object(providers.requests, "post", return_value=response) as post:
            result = providers.refresh(spec, creds)
        self.assertTrue(post.call_args.kwargs["headers"]["Authorization"].startswith("Basic "))
        self.assertEqual(result["refresh_token"], "new-refresh")

    def test_error_messages_are_redacted(self):
        message = providers.redact("bad token ya29.secretpart and EAACabcdefghijklmnopqrstuvwxyz")
        self.assertNotIn("secretpart", message)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", message)
        self.assertIn("<redacted>", message)

    def test_autopublish_legacy_env_names_are_accepted(self):
        env = {"YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": "sec",
               "YT_REFRESH_TOKEN": "rt"}
        with patch.dict(os.environ, env, clear=True):
            spec = providers.PROVIDERS["youtube"]
            creds = spec.credentials()
        self.assertEqual(creds["client_id"], "cid")
        self.assertEqual(creds["client_secret"], "sec")
        self.assertEqual(creds["refresh_token"], "rt")
        self.assertTrue(spec.is_configured(creds))

    def test_placeholder_tokens_are_not_configured(self):
        spec = providers.PROVIDERS["meta_page"]
        with patch.dict(os.environ, {"META_PAGE_ID": "1057", "META_PAGE_TOKEN": "your_token_here"},
                        clear=True):
            self.assertFalse(spec.is_configured(spec.credentials()))
        with patch.dict(os.environ, {"FB_PAGE_ID": "1057", "FB_PAGE_TOKEN": "EAATirREALSECRET"},
                        clear=True):
            creds = spec.credentials()
            self.assertEqual(creds["client_id"], "1057")
            self.assertTrue(spec.is_configured(creds))

    def test_page_token_probe_reports_reason_without_leaking_token(self):
        spec = providers.PROVIDERS["meta_page"]
        creds = {"client_id": "1057", "access_token": "EAATirSECRETTOKENVALUE"}
        error = {"error": {"code": 190, "error_subcode": 460,
                           "message": "session invalidated"}}
        with patch.object(providers.requests, "get",
                          return_value=FakeResponse(error, status=400)):
            probe = providers.probe_meta_page(spec, creds)
        self.assertFalse(probe["ok"])
        self.assertIn("code 190", probe["message"])
        self.assertIn("460", probe["message"])
        self.assertNotIn("SECRETTOKENVALUE", probe["message"])


class VaultTests(unittest.TestCase):
    def test_missing_pat_is_not_configured(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(Vault().configured)

    def test_rotation_writes_both_secrets(self):
        vault = Vault(repo="me/repo", token="pat")
        vault.set_secret = MagicMock(side_effect=["updated", "updated"])
        changes = vault.set_many({"X_ACCESS_TOKEN": "a", "X_REFRESH_TOKEN": "r"})
        self.assertEqual(len(changes), 2)
        self.assertTrue(all("updated" in c for c in changes))


class GuardRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = os.path.join(self.tmp.name, "token_health.json")
        self.state = {}
        self.patcher_save = patch.object(store, "save", side_effect=lambda s, path=None: self.state.update(s))
        self.patcher_load = patch.object(store, "load", side_effect=lambda path=None: dict(self.state))
        self.patcher_txt = patch.object(guard, "DIGEST_TXT", os.path.join(self.tmp.name, "digest.txt"))
        self.patcher_html = patch.object(guard, "DIGEST_HTML", os.path.join(self.tmp.name, "digest.html"))
        for p in (self.patcher_save, self.patcher_load, self.patcher_txt, self.patcher_html):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_unconfigured_platforms_are_skipped(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(Vault, "set_secret") as setter:
            data, results = guard.check_all()
        self.assertTrue(all(r["status"] == "not_configured" for r in results))
        setter.assert_not_called()
        self.assertEqual(data["providers"]["meta"]["status"], "not_configured")

    def test_no_pat_means_no_refresh_attempt(self):
        env = {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "sec",
               "GOOGLE_REFRESH_TOKEN": "rt", "YOUTUBE_ACCESS_TOKEN": "at"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(providers.requests, "post") as post:
            _, results = guard.check_all()
        youtube = next(r for r in results if r["key"] == "youtube")
        self.assertEqual(youtube["status"], "blocked")
        post.assert_not_called()

    def test_page_token_is_checked_without_a_pat(self):
        env = {"META_PAGE_ID": "1057", "META_PAGE_TOKEN": "EAATirVALUE"}
        probe = {"ok": False, "message": "Graph rejected token (code 190, subcode 460)"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(providers, "probe_meta_page", return_value=probe), \
             patch.object(Vault, "set_secret") as setter:
            _, results = guard.check_all()
        page = next(r for r in results if r["key"] == "meta_page")
        self.assertEqual(page["status"], "action_needed")
        self.assertTrue(page["never_expires"])
        self.assertIn("tools/explorer", page["reauth_url"])
        setter.assert_not_called()

    def test_valid_page_token_needs_no_refresh(self):
        env = {"META_PAGE_ID": "1057", "META_PAGE_TOKEN": "EAATirVALUE"}
        probe = {"ok": True, "message": "Page token is valid"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(providers, "probe_meta_page", return_value=probe), \
             patch.object(Vault, "set_secret") as setter:
            _, results = guard.check_all()
        page = next(r for r in results if r["key"] == "meta_page")
        self.assertEqual(page["status"], "ok")
        self.assertEqual(page["expires_at"], None)
        setter.assert_not_called()

    def test_refresh_updates_secret_without_leaking_token_to_state(self):
        env = {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "sec",
               "GOOGLE_REFRESH_TOKEN": "rt", "YOUTUBE_ACCESS_TOKEN": "at",
               "GITHUB_REPOSITORY": "me/repo", "TOKEN_GUARD_PAT": "pat"}
        response = FakeResponse({"access_token": "ya29.TOPSECRET", "expires_in": 3600})
        with patch.dict(os.environ, env, clear=True), \
             patch.object(providers.requests, "post", return_value=response), \
             patch.object(Vault, "set_secret", return_value="updated") as setter:
            _, results = guard.check_all()
            subject, text, html_body = guard.build_digest(results, {"last_check": "now"})

        youtube = next(r for r in results if r["key"] == "youtube")
        self.assertEqual(youtube["status"], "refreshed")
        self.assertEqual(setter.call_args.args, ("YOUTUBE_ACCESS_TOKEN", "ya29.TOPSECRET"))
        dumped = json.dumps(self.state)
        self.assertNotIn("TOPSECRET", dumped)
        self.assertNotIn("TOPSECRET", text + html_body + subject)
        self.assertEqual(self.state["providers"]["youtube"]["refresh_count"], 1)

    def test_failed_refresh_flags_action_needed_with_link(self):
        env = {"PINTEREST_APP_ID": "id", "PINTEREST_APP_SECRET": "sec",
               "PINTEREST_REFRESH_TOKEN": "rt", "PINTEREST_ACCESS_TOKEN": "at",
               "GITHUB_REPOSITORY": "me/repo", "TOKEN_GUARD_PAT": "pat",
               "PINTEREST_REDIRECT_URI": "http://localhost:8080/callback"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(providers.requests, "post", return_value=FakeResponse(
                 {"error": {"message": "invalid_grant"}}, status=400)), \
             patch.object(Vault, "set_secret") as setter:
            _, results = guard.check_all()
            _, text, _ = guard.build_digest(results, {"last_check": "now"})
        row = next(r for r in results if r["key"] == "pinterest")
        self.assertEqual(row["status"], "action_needed")
        self.assertIn("pinterest.com/oauth/", row["reauth_url"])
        self.assertIn("Re-authorise:", text)
        setter.assert_not_called()

    def test_digest_files_are_written(self):
        guard.write_digest("subject", "body", "<p>body</p>")
        with open(guard.DIGEST_TXT, encoding="utf-8") as f:
            self.assertIn("body", f.read())


class SeedFromEnvTests(unittest.TestCase):
    def test_plan_maps_legacy_keys_and_skips_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".env")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("YT_CLIENT_ID=cid\nYT_CLIENT_SECRET=sec\n"
                             "YT_REFRESH_TOKEN=rt\nFB_PAGE_ID=1057\n"
                             "FB_PAGE_TOKEN=your_page_token\nGITHUB_TOKEN=revoked\n")
            values = seed_from_env.read_env(path)
            plan = seed_from_env.build_plan(values, "PATVALUE")
        status = {target: note for _, target, note in plan}
        self.assertEqual(status["GOOGLE_CLIENT_ID"], "ready")
        self.assertEqual(status["GOOGLE_REFRESH_TOKEN"], "ready")
        self.assertEqual(status["META_PAGE_ID"], "ready")
        self.assertEqual(status["META_PAGE_TOKEN"], "skip (placeholder)")
        self.assertNotIn("GITHUB_TOKEN", status)  # revoked token is never copied

    def test_dry_run_never_prints_secret_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".env")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("YT_CLIENT_ID=TOPSECRETID\nFB_PAGE_TOKEN=EAATirTOPSECRET\n")
            out = io.StringIO()
            with patch.dict(os.environ, {}, clear=True), redirect_stdout(out):
                code = seed_from_env.main(["--env", path, "--dry-run"])
        self.assertEqual(code, 0)
        printed = out.getvalue()
        self.assertNotIn("TOPSECRETID", printed)
        self.assertNotIn("TOPSECRET", printed)
        self.assertIn("GOOGLE_CLIENT_ID", printed)


class DashboardTests(unittest.TestCase):
    def test_token_health_is_exposed_to_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = os.path.join(tmp, "reports")
            os.makedirs(reports)
            with open(os.path.join(reports, "token_health.json"), "w", encoding="utf-8") as f:
                json.dump({"last_check": "2026-11-30T04:00:00Z",
                           "providers": {"meta": {"status": "ok", "days_left": 42}}}, f)
            index = dashboard.build_index(reports, os.path.join(tmp, "fixes_history.json"), "me/repo")
            self.assertEqual(index["token_health"]["providers"]["meta"]["status"], "ok")
            rendered = dashboard.build_dashboard_html(index)
            self.assertIn('id="tokens"', rendered)
            self.assertIn("Social API tokens", rendered)


if __name__ == "__main__":
    unittest.main()
