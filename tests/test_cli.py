import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def run_cli(self, request, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "dependencyproof", *args],
            input=request,
            text=True,
            capture_output=True,
            cwd=ROOT,
        )

    def test_json_report(self):
        request = json.dumps(
            {
                "manifest": "{}",
                "format": "package.json",
                "claims": [{"kind": "dependency", "name": "missing"}],
            }
        )
        result = self.run_cli(request, "--fail-on-contradiction")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["claims"][0]["status"], "contradicted"
        )

    def test_invalid_input(self):
        result = self.run_cli("not json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("error", json.loads(result.stderr))
