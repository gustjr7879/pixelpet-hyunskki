"""Usage recovery checks with fake CLI/API; no credentials or network access."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "plugins/pixelpet/app"))
import usage


class UsageTests(unittest.TestCase):
    def setUp(self):
        for state in (usage._online, usage._errors, usage._next_try):
            state.clear()
        usage._busy.clear()
        usage._updated.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = pathlib.Path(self.temp.name) / "claude_usage.json"
        p = patch.object(usage, "CLAUDE_FILE", str(self.file))
        p.start()
        self.addCleanup(p.stop)

    def test_expired_access_token_is_renewed_with_native_usage_command(self):
        expired = {"claudeAiOauth": {"accessToken": "old", "expiresAt": 900000,
                                     "refreshToken": "refresh", "refreshTokenExpiresAt": 2000000}}
        renewed = {"claudeAiOauth": {"accessToken": "new", "expiresAt": 2000000, "subscriptionType": "pro"}}
        with patch.object(usage.time, "time", return_value=1000), \
                patch.object(usage, "_load_json", side_effect=[expired, expired, renewed]), \
                patch.object(usage.shutil, "which", return_value="claude.exe"), \
                patch.object(usage.subprocess, "run", return_value=Mock(returncode=0)) as run, \
                patch.object(usage, "_get", return_value={"five_hour": {"utilization": 65, "resets_at": 1500}}) as get:
            result = usage.fetch_claude()
        self.assertEqual(result["limits"], [("5시간", 65.0, 1500.0)])
        args, kwargs = run.call_args
        self.assertIn("/usage", args[0])
        self.assertIn("--safe-mode", args[0])
        self.assertNotIn("refresh", args[0])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(get.call_args.args[1]["Authorization"], "Bearer new")

    def test_ended_login_reports_failure_without_running_cli(self):
        with patch.object(usage, "_load_json", return_value={"claudeAiOauth": {"loginEnded": "time_limit"}}), \
                patch.object(usage.subprocess, "run") as run:
            usage._busy.add("claude")
            usage._fetch("claude", usage.fetch_claude)
        run.assert_not_called()
        self.assertIn("claude auth login", usage.status_message("claude"))
        self.assertNotIn("claude", usage._busy)
        self.assertTrue(usage.take_updated())

    def test_failed_refresh_keeps_previous_snapshot_and_displays_error(self):
        self.file.write_text(json.dumps({"ts": 100, "rate_limits": {
            "five_hour": {"used_percentage": 65, "resets_at": 200}}}), encoding="utf-8")
        error = urllib.error.HTTPError(usage.CLAUDE_URL, 429, "private server detail", {}, None)
        usage._fetch("claude", Mock(side_effect=error))
        self.assertIn("429", usage.status_message("claude"))
        self.assertNotIn("private", usage.status_message("claude"))
        self.assertEqual(usage.read_claude()["limits"][0][1], 65)

    def test_success_persists_snapshot_and_clears_previous_error(self):
        usage._errors["claude"] = "old failure"
        result = {"ts": 1000, "limits": [("5시간", 65, 1500)], "plan": "pro"}
        usage._fetch("claude", lambda: result)
        usage._online.clear()  # A restarted pet still has the last successful server value.
        self.assertEqual(usage.read_claude(), result)
        self.assertEqual(usage.status_message("claude"), "")
        self.assertEqual(list(pathlib.Path(self.temp.name).glob("*.tmp")), [])

    def test_native_refresh_timeout_releases_fetch_slot(self):
        usage._busy.add("claude")
        usage._fetch("claude", Mock(side_effect=subprocess.TimeoutExpired("claude", 45)))
        self.assertNotIn("claude", usage._busy)
        self.assertIn("시간이 초과", usage.status_message("claude"))


if __name__ == "__main__":
    unittest.main()
