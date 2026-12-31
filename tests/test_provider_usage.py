import io
import json
import os
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from tests.script_case import Clock, ScriptCase

NOW = 1737028800  # 2025-01-16 12:00 UTC
CLAUDE = {
    "five_hour": {"utilization": "60", "resets_at": "2025-01-16T15:00:00Z"},
    "seven_day": {"utilization": 0, "resets_at": None},
    "limits": [
        {"group": "weekly", "percent": 0},
        {"group": "weekly", "scope": {"model": {"display_name": "Sample"}}, "percent": 75},
        {"group": "session", "scope": {"surface": "web"}, "percent": 5},
    ],
}
KIMI = {
    "limits": [
        {"window": {"duration": 1, "timeUnit": "DAY"}},
        {"window": {"duration": "300", "timeUnit": "TIME_UNIT_MINUTE"},
         "detail": {"limit": "4", "remaining": "4", "resetTime": "2025-01-16T15:00:00Z"}},
    ],
    "usage": {"limit": "20", "used": "15", "resetTime": "2025-01-20T00:00:00Z"},
}


def response(data):
    return io.BytesIO(json.dumps(data).encode())


def failure(code):
    return HTTPError("https://example.org", code, "error", {}, io.BytesIO())


class UsageTests(ScriptCase):
    def setUp(self):
        super().setUp()
        self.usage = self.load("usage_query")
        self.usage.datetime = Clock
        self.enterContext(patch("time.time", return_value=NOW))
        self.sleep = self.enterContext(patch("time.sleep"))
        self.claude = Path(self.usage.CLAUDE_CRED)
        self.kimi = Path(self.usage.KIMI_CRED)
        for path in (self.claude, self.kimi):
            self.assertTrue(path.is_relative_to(self.root))
            path.parent.mkdir(parents=True)

    def test_claude_refresh_retry_scoped_limits_and_cache(self):
        self.claude.write_text(json.dumps({"other": 7, "claudeAiOauth": {
            "refreshToken": "old", "accessToken": "stale", "expiresAt": NOW * 1000}}))
        self.http.side_effect = [
            response({"access_token": "new", "refresh_token": "rotated", "expires_in": 900}),
            failure(429), response(CLAUDE)]
        data = self.usage.query_claude()
        refresh, retry, query = [c.args[0] for c in self.http.call_args_list]
        self.assertEqual(json.loads(refresh.data)["refresh_token"], "old")
        self.assertEqual(retry.full_url, self.usage.CLAUDE_URL)
        self.assertEqual(query.get_header("Authorization"), "Bearer new")
        self.sleep.assert_called_once_with(0.2)
        self.assertEqual(json.loads(self.claude.read_text()), {"other": 7, "claudeAiOauth": {
            "accessToken": "new", "refreshToken": "rotated", "expiresAt": (NOW + 900) * 1000}})
        if os.name == "posix":
            self.assertEqual(self.claude.stat().st_mode & 0o777, 0o600)
        five = data["five_hour"]
        self.assertEqual((five["pct"], five["pace_pct"], five["recover_in"]), (60, 40, "1h00m"))
        self.assertIsNone(data["weekly"]["pace_pct"])
        self.assertEqual([s["label"] for s in data["_scoped"]], ["7d:Sample", "5h:web"])
        self.claude.unlink()
        self.assertEqual(self.usage.query_claude(), data)
        self.assertEqual(self.http.call_count, 3)

    def test_kimi_rotation_and_window_selection(self):
        self.kimi.write_text('{"refresh_token":"old", "scope":"read"}')
        self.http.side_effect = [
            response({"access_token": "new", "refresh_token": "next", "expires_in": 900}),
            response(KIMI)]
        with patch.object(self.usage, "_kimi_client_id", return_value="fixture"):
            self.assertEqual(self.usage.main(["--kimi", "--json"]), 0)
        refresh, query = [c.args[0] for c in self.http.call_args_list]
        self.assertEqual(parse_qs(refresh.data.decode())["refresh_token"], ["old"])
        self.assertEqual(query.get_header("Authorization"), "Bearer new")
        saved = json.loads(self.kimi.read_text())
        self.assertEqual((saved["refresh_token"], saved["expires_at"], saved["scope"]),
                         ("next", NOW + 900, "read"))
        data = json.loads(self.stdout.getvalue())["usage"]["kimi"]
        self.assertEqual(data["five_hour"]["pct"], 0)
        self.assertEqual(data["five_hour"]["pace_pct"], 40)
        self.assertEqual(data["weekly"]["pct"], 75)
        self.assertEqual(data["weekly"]["pace_pct"], 50)

    def test_non_throttle_failure_uses_stale_cache_without_overwriting(self):
        self.claude.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "valid", "expiresAt": (NOW + 300) * 1000}}))
        cache = Path(self.usage.CACHE)
        payload = json.dumps({"fetched_at": NOW - 60, "data": CLAUDE})
        cache.write_text(payload)
        self.http.side_effect = failure(503)
        self.assertEqual(self.usage.query_claude()["_stale_age"], 60)
        self.assertEqual(self.http.call_count, 1)
        self.sleep.assert_not_called()
        self.assertEqual(cache.read_text(), payload)

    def test_rejected_refresh_preserves_file_and_reports_failure(self):
        self.kimi.write_text('{"refresh_token":"rejected"}')
        self.http.side_effect = failure(400)
        with patch.object(self.usage, "_kimi_client_id", return_value="fixture"):
            self.assertEqual(self.usage.main(["--kimi", "--json"]), 1)
        data = json.loads(self.stdout.getvalue())
        self.assertIn("invalid_grant", data["errors"]["kimi"])
        self.assertEqual(data["usage"], {})
        self.assertEqual(self.kimi.read_text(), '{"refresh_token":"rejected"}')
        self.assertFalse(Path(self.usage.KIMI_CACHE).exists())

    def test_invalid_or_expired_credentials_fail_without_network(self):
        self.claude.write_text("{")
        self.kimi.write_text('{"access_token":"old", "expires_at":1}')
        self.assertEqual(self.usage.main(["--json"]), 1)
        errors = json.loads(self.stdout.getvalue())["errors"]
        self.assertIn("JSONDecodeError", errors["claude"])
        self.assertIn("no refresh_token", errors["kimi"])
        self.http.assert_not_called()
