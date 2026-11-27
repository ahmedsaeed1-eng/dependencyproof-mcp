import json
import unittest
from dependencyproof.core import review, InputError


class DependencyTests(unittest.TestCase):
    def test_python_mapping_and_no_guess(self):
        r = review(
            "Pillow==10.4.0\nrequests>=2.30\n",
            "requirements.txt",
            "import PIL.Image\nimport sys\nimport requests\nfrom . import local\nimport app",
            [{"name": "Pillow", "import_names": ["PIL"], "versions": ["10.4.0"]}],
            local_modules=["app"],
        )
        self.assertEqual(
            [x["status"] for x in r["imports"]],
            [
                "declared",
                "stdlib_or_builtin",
                "unknown_import_mapping",
                "local",
                "local",
            ],
        )

    def test_missing_explicit_mapping_and_ambiguity(self):
        r = review(
            "other\n",
            "requirements.txt",
            "import thing\nimport ambiguous",
            [
                {"name": "package", "import_names": ["thing", "ambiguous"]},
                {"name": "package2", "import_names": ["ambiguous"]},
            ],
        )
        self.assertEqual(
            [x["status"] for x in r["imports"]],
            ["missing_declaration", "unknown_ambiguous_mapping"],
        )

    def test_pep440_and_metadata(self):
        claims = [
            {"kind": "dependency", "name": "FOO-Bar", "version": "2.0"},
            {"kind": "dependency", "name": "foo_bar", "version": "3.0"},
            {"kind": "dependency", "name": "foo-bar", "version": "1.5"},
        ]
        r = review(
            "Foo_Bar>=1,<3",
            "requirements.txt",
            metadata=[{"name": "foo_bar", "versions": ["2.0", "3.0"]}],
            claims=claims,
        )
        self.assertEqual(
            [x["status"] for x in r["claims"]], ["supported", "contradicted", "unknown"]
        )
        self.assertEqual(r["claims"][0]["detail"]["metadata_status"], "listed")

    def test_python_equal_versions_and_conflicts(self):
        r = review("x==1.0\nx==1.0.0", "requirements.txt")
        self.assertFalse(
            any(x["code"] == "CONFLICTING_EXACT_DECLARATIONS" for x in r["findings"])
        )
        r = review("x==1\nx==2", "requirements.txt")
        self.assertEqual(r["findings"][0]["code"], "CONFLICTING_EXACT_DECLARATIONS")
        r = review(
            "x==1; python_version<'3.11'\nx==2; python_version>='3.11'",
            "requirements.txt",
        )
        self.assertFalse(r["findings"])

    def test_no_follow_includes_or_urls(self):
        r = review(
            "-r other.txt\nname @ https://example.invalid/name.whl",
            "requirements.txt",
            claims=[
                {"kind": "dependency", "name": "absent"},
                {"kind": "dependency", "name": "name", "version": "1"},
            ],
        )
        self.assertEqual([c["status"] for c in r["claims"]], ["unknown", "unknown"])
        self.assertTrue(r["declarations"][0]["direct_reference"])
        self.assertNotIn("https://", json.dumps(r))

    def test_pyproject_dynamic_and_optional(self):
        r = review(
            '[project]\ndependencies=["pkg>=1"]\n[project.optional-dependencies]\nui=["extra==2"]\n',
            "pyproject.toml",
            claims=[
                {
                    "kind": "dependency",
                    "name": "extra",
                    "section": "project.optional-dependencies.ui",
                },
                {
                    "kind": "config",
                    "path": ["project", "dependencies"],
                    "expected": ["pkg>=1"],
                },
            ],
        )
        self.assertEqual([c["status"] for c in r["claims"]], ["supported", "supported"])
        r = review(
            '[project]\ndynamic=["dependencies"]',
            "pyproject.toml",
            claims=[{"kind": "dependency", "name": "missing"}],
        )
        self.assertEqual(r["claims"][0]["status"], "unknown")

    def test_npm_static_imports_and_ranges(self):
        manifest = '{"dependencies":{"@scope/pkg":"1.2.3","range":"^2.0.0"}}'
        r = review(
            manifest,
            "package.json",
            'import x from "@scope/pkg/sub";\nimport "node:fs";\nimport "./local";\nimport z from "missing";\nconst q = require("range");\nimport("dynamic")',
            metadata=[
                {"name": "range", "versions": ["2.1.0"]},
                {"name": "@scope/pkg", "versions": ["1.2.3"]},
            ],
            claims=[
                {"kind": "dependency", "name": "range", "version": "2.1.0"},
                {"kind": "dependency", "name": "@scope/pkg", "version": "1.2.3"},
            ],
        )
        self.assertEqual(
            [x["status"] for x in r["imports"]],
            [
                "declared",
                "stdlib_or_builtin",
                "local",
                "missing_declaration",
                "declared",
            ],
        )
        self.assertEqual([x["status"] for x in r["claims"]], ["unknown", "supported"])
        self.assertTrue(
            any(x["code"] == "UNPARSED_IMPORT_STATEMENT" for x in r["findings"])
        )

    def test_config_scope_presence_and_type(self):
        r = review(
            '{"scripts":{"test":"node --test"},"enabled":true}',
            "package.json",
            claims=[
                {
                    "kind": "config",
                    "path": ["scripts", "test"],
                    "expected": "node --test",
                },
                {"kind": "config", "path": ["scripts", "build"]},
                {"kind": "config", "path": ["enabled"], "expected": 1},
            ],
        )
        self.assertEqual(
            [x["status"] for x in r["claims"]],
            ["supported", "contradicted", "contradicted"],
        )

    def test_malformed_inputs(self):
        for manifest, format in [
            ('{"dependencies":{"x":"1","x":"2"}}', "package.json"),
            ("[]", "package.json"),
            ('{"scripts":[]}', "package.json"),
            ("[project]\ndynamic=1", "pyproject.toml"),
            ("invalid", "pyproject.toml"),
        ]:
            with self.subTest(manifest=manifest), self.assertRaises(InputError):
                review(manifest, format)
        with self.assertRaises(InputError):
            review("x" * 262145, "requirements.txt")
        with self.assertRaises(InputError):
            review("x", "requirements.txt", metadata=[{"name": "X"}, {"name": "x"}])

    def test_constraints_text_and_version_mismatch(self):
        r = review(
            '{"dependencies":{"a":"1.2.3"}}',
            "package.json",
            metadata=[{"name": "a", "versions": ["2.0.0"]}],
            claims=[
                {"kind": "dependency", "name": "a", "constraint": "^1.2.3"},
                {"kind": "dependency", "name": "a", "version": "2.0.0"},
            ],
        )
        self.assertEqual(
            [c["status"] for c in r["claims"]], ["contradicted", "contradicted"]
        )

    def test_nested_config_comparison_and_pre_release_unknown(self):
        r = review(
            '{"settings":{"a":[true]},"dependencies":{"foo":"1.2.3-beta"}}',
            "package.json",
            metadata=[{"name": "foo", "versions": ["1.2.3-beta"]}],
            claims=[
                {"kind": "config", "path": ["settings"], "expected": {"a": [1]}},
                {"kind": "dependency", "name": "foo", "version": "1.2.3-beta"},
            ],
        )
        self.assertEqual(
            [x["status"] for x in r["claims"]], ["contradicted", "unknown"]
        )

    def test_no_claim_of_metadata_exhaustiveness(self):
        r = review(
            "x>=1",
            "requirements.txt",
            metadata=[{"name": "x", "versions": ["1.0"]}],
            claims=[{"kind": "dependency", "name": "x", "version": "2.0"}],
        )
        self.assertEqual(r["claims"][0]["status"], "unknown")
        self.assertEqual(r["claims"][0]["detail"]["constraint_status"], "supported")

    def test_invalid_auxiliary_types(self):
        for kwargs in ({"claims": {}}, {"metadata": {}}, {"local_modules": ""}):
            with self.subTest(kwargs=kwargs), self.assertRaises(InputError):
                review("{}", "package.json", **kwargs)

    def test_mandatory_python_constraints_conjunction(self):
        r = review(
            "x>=1\nx<2",
            "requirements.txt",
            metadata=[{"name": "x", "versions": ["3.0"]}],
            claims=[{"kind": "dependency", "name": "x", "version": "3.0"}],
        )
        self.assertEqual(r["claims"][0]["status"], "contradicted")

    def test_invalid_format_and_overlarge_integer(self):
        with self.assertRaises(InputError):
            review("{}", [])
        with self.assertRaises(InputError):
            review('{"count":' + "9" * 5000 + "}", "package.json")
