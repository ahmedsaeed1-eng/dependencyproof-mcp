import unittest
from hypothesis import given, settings, strategies as st
from dependencyproof.core import review


class PropertyTests(unittest.TestCase):
    @settings(max_examples=75, database=None, deadline=None)
    @given(
        st.integers(min_value=1, max_value=15), st.integers(min_value=1, max_value=15)
    )
    def test_exact_package_evidence_matches_predicate(self, expected, observed):
        name = "example"
        first = f"{expected}.0"
        version = f"{observed}.0"
        r = review(
            f"{name}=={first}",
            "requirements.txt",
            metadata=[{"name": name, "versions": [version]}],
            claims=[{"kind": "dependency", "name": name, "version": version}],
        )
        self.assertEqual(
            r["claims"][0]["status"],
            "supported" if expected == observed else "contradicted",
        )
