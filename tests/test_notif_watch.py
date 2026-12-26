import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


class NotificationPages(unittest.TestCase):
    def test_page_two_advances_the_cursor_and_emits_an_event(self):
        watch = Path(__file__).resolve().parents[1] / "scripts" / "notif-watch.py"
        threads = [{"id": str(i), "updated_at": "2026-01-01T00:00:00Z",
                    "subject": {"title": f"Thread {i}"}} for i in range(1, 52)]

        def gh(args, **kwargs):
            pages = [threads[:50], threads[50:]] if "--paginate" in args else [threads[:50]]
            if "--slurp" in args:
                output = json.dumps(pages)
            else:
                output = "\n".join(json.dumps(page) for page in pages)
            return subprocess.CompletedProcess(args, 0, stdout=output)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"BURN_USAGE_STATE_DIR": tmp}, clear=True):
            watcher = runpy.run_path(str(watch))
            watcher["save_cursor"]({t["id"]: t["updated_at"] for t in threads[:50]})
            output = io.StringIO()
            with patch("subprocess.run", side_effect=gh), redirect_stdout(output), \
                    patch("time.sleep", side_effect=StopIteration), self.assertRaises(StopIteration):
                watcher["main"]()
            self.assertEqual(watcher["load_cursor"]().get("51"), threads[-1]["updated_at"])
            self.assertEqual(len(output.getvalue().splitlines()), 1)
            self.assertIn("Thread 51", output.getvalue())
