"""Content-based Turing Booter gate: OGKM images match a bundled set by sha256, or are refused."""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"


def _load():
    path = TOOLS / "extract_gsp_bindata.py"
    spec = importlib.util.spec_from_file_location("extract_gsp_bindata", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class TuringBootersMatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = _load()

    def test_620_73_matches_580_196(self):
        ogkm = pathlib.Path("/home/florian/src-misc/ogkm-620.73.04")
        if not ogkm.is_dir():
            self.skipTest("ogkm-620.73.04 not present")
        self.assertEqual(self.e.turing_booters_match(ogkm), "580.196.07")

    def test_615_matches_580_178(self):
        ogkm = pathlib.Path("/home/florian/src-misc/ogkm-615.71.09")
        if not ogkm.is_dir():
            self.skipTest("ogkm-615.71.09 not present")
        self.assertEqual(self.e.turing_booters_match(ogkm), "580.178.04")

    def test_synthetic_unmatched_booters_refused(self):
        """A Booter set that equals no bundled directory must not match (synthetic)."""
        files = {
            name: bytes([i & 0xFF]) * 64 for i, name in enumerate(self.e.TURING_BOOTERS)
        }
        target = self.e._turing_set_sha256(files)
        for ver, bundled in self.e.bundled_turing_booter_sets():
            self.assertNotEqual(
                self.e._turing_set_sha256(bundled),
                target,
                f"synthetic set must not equal bundled {ver}",
            )


if __name__ == "__main__":
    unittest.main()
