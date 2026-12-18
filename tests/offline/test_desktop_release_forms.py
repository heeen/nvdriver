#!/usr/bin/env python3
"""Offline: tools/desktop_release.sh maps each release to its form, its nvidia_rs arguments and its stages."""
import subprocess
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[2] / "tools" / "desktop_release.sh"


def run(release, script):
    return subprocess.run(
        ["bash", "-c", f'set -e; . "{LIB}"; NV_RS_DRIVER_VERSION={release}; nv_rs_desktop_release k; {script}'],
        capture_output=True, text=True)


class ReleaseForms(unittest.TestCase):
    def stages(self, release):
        out = run(release, 'echo "$NV_RS_FORM"; for n in 1 2; do nv_rs_form_has_stage "$NV_RS_FORM" $n && echo $n; done; true')
        self.assertEqual(out.returncode, 0, out.stderr)
        form, *stages = out.stdout.split()
        return form, stages

    def test_forms_and_stages(self):
        self.assertEqual(self.stages("580.178.04"), ("580", ["1", "2"]))
        self.assertEqual(self.stages("615.71.09"), ("615", ["1"]))
        self.assertEqual(self.stages("620.73.04"), ("620", ["2"]))

    def test_620_release_args(self):
        out = run("620.73.04", 'nv_rs_release_args "$NV_RS_FORM" "$NV_RS_RELEASE"')
        self.assertEqual(out.stdout.strip(), "driver_version=auto")

    def test_unknown_release_refused(self):
        out = run("595.1.2", "true")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("620.x", out.stderr)


if __name__ == "__main__":
    unittest.main()
