import json
import subprocess
from unittest.mock import patch

from tests.script_case import ScriptCase, result


def thread(number, day):
    return {
        "id": str(number),
        "updated_at": f"2025-01-{day:02}T00:00:00Z",
        "repository": {"full_name": "org/repo"},
        "subject": {"url": f"https://example.org/issues/{number}", "type": "Issue",
                    "title": "Review"},
        "reason": "author",
    }


class NotificationTests(ScriptCase):
    def test_cold_start_mute_reload_and_restart(self):
        watch = self.load("notif-watch")
        watch.CURSOR_FILE.write_text("broken JSON")

        def poll(*threads):
            with patch.object(watch, "fetch", return_value=list(threads)), \
                    patch.object(watch.time, "sleep", side_effect=StopIteration), \
                    self.assertRaises(StopIteration):
                watch.main()
            return json.loads(watch.CURSOR_FILE.read_text())

        self.assertEqual(poll(thread(1, 1)), {"1": "2025-01-01T00:00:00Z"})
        self.assertEqual(self.stdout.getvalue(), "")
        watch.MUTE_FILE.write_text("# paused\n org/repo # 1 # noisy\n")

        # Change the mute file between iterations of the same process.
        def unmute():
            yield [thread(1, 2), thread(2, 1)]
            self.assertEqual(watch.load_cursor()["1"], "2025-01-02T00:00:00Z")
            watch.MUTE_FILE.write_text("")
            yield [thread(1, 2), thread(2, 1)]
            yield [thread(1, 3), thread(2, 1)]

        with patch.object(watch, "fetch", side_effect=unmute()), \
                patch.object(watch.time, "sleep", return_value=None), \
                self.assertRaises(StopIteration):
            watch.main()
        self.assertEqual(poll(thread(1, 2), thread(2, 1)), {
            "1": "2025-01-03T00:00:00Z", "2": "2025-01-01T00:00:00Z"})
        self.assertEqual(self.stdout.getvalue().splitlines(), [
            "NOTIF author org/repo Issue #2 Review", "NOTIF author org/repo Issue #1 Review"])

    def test_fetch_uses_all_notifications_including_read_threads(self):
        watch = self.load("notif-watch")
        self.run_cmd.side_effect = [result([], [])]
        self.assertEqual(watch.fetch(), [])
        command = self.run_cmd.call_args.args[0]
        self.assertEqual(command[:2], ["gh", "api"])
        self.assertIn("all=true", " ".join(command))

    def test_a_warm_watcher_asks_only_for_what_moved_since_its_newest_thread(self):
        watch = self.load("notif-watch")
        self.run_cmd.side_effect = [result([], [[thread(3, 9)], [thread(4, 9)]])]
        found = watch.fetch({"1": "2025-01-02T00:00:00Z", "2": "2025-01-08T00:05:00Z"})
        self.assertEqual([t["id"] for t in found], ["3", "4"])
        command = self.run_cmd.call_args.args[0]
        self.assertIn("&since=2025-01-07T23:55:00Z", command[2])
        self.assertIn("--paginate", command)

    def test_fetch_errors_warn_without_events(self):
        watch = self.load("notif-watch")
        for failure in (subprocess.TimeoutExpired("gh", 60), OSError("missing"),
                        result([], error="offline"), subprocess.CompletedProcess([], 0, "{", "")):
            with self.subTest(failure=failure):
                self.run_cmd.side_effect = [failure]
                before = self.stderr.tell()
                self.assertEqual(watch.fetch(), [])
                self.assertIn("WARN", self.stderr.getvalue()[before:])
