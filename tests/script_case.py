"""Load a fresh script under an isolated home before it resolves its defaults."""
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2025, 1, 16, 12, tzinfo=UTC).astimezone(tz)


class ScriptCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.picks = self.root / "ranked repos.json"
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root),
            "USERPROFILE": str(self.root),
            "BURN_USAGE_STATE_DIR": str(self.root),
            "PICKS_FILE": str(self.picks),
        }, clear=True))
        self.run_cmd = self.enterContext(patch("subprocess.run", side_effect=AssertionError))
        self.http = self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError))
        self.stdout = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.stderr = self.enterContext(patch("sys.stderr", new_callable=io.StringIO))

    def load(self, name, *args):
        path = SCRIPTS / (name + ".py")
        self.enterContext(patch("sys.argv", [str(path), *args]))
        spec = importlib.util.spec_from_file_location(name, path)
        script = importlib.util.module_from_spec(spec)
        with patch("tempfile.gettempdir", return_value=str(self.root)):
            spec.loader.exec_module(script)
        return script


def result(cmd, data=None, error=""):
    return subprocess.CompletedProcess(cmd, int(bool(error)), json.dumps(data), error)
