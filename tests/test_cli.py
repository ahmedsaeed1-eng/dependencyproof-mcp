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

    def test_compact_keeps_payload_and_exit_status(self):
        request = json.dumps(
            {
                "manifest": "{}",
                "format": "package.json",
                "claims": [{"kind": "dependency", "name": "missing"}],
            }
        )
        normal = self.run_cli(request, "--fail-on-contradiction")
        compact = self.run_cli(request, "--compact", "--fail-on-contradiction")
        self.assertEqual(compact.returncode, 1, compact.stderr)
        self.assertEqual(json.loads(compact.stdout), json.loads(normal.stdout))
        self.assertEqual(len(compact.stdout.splitlines()), 1)
        self.assertLess(len(compact.stdout), len(normal.stdout))

    def test_invalid_input(self):
        result = self.run_cli("not json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("error", json.loads(result.stderr))
