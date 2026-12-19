#!/usr/bin/env python3
"""Offline tests for tools/rpc_abi.py: recorded facts, layout gates, and add --ogkm extraction."""

from __future__ import annotations

import copy
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import rpc_abi  # noqa: E402


class RpcAbiTests(unittest.TestCase):
    def test_check_without_trees_uses_the_recorded_facts(self) -> None:
        out = io.StringIO()
        with mock.patch.object(rpc_abi, "OGKM", Path("/nonexistent")), redirect_stdout(out):
            self.assertEqual(rpc_abi.sync(True), 0)
        self.assertIn("using the recorded analysis/rpc-abi/facts.json", out.getvalue())

    def test_one_encoder_with_two_layouts_needs_a_review(self) -> None:
        facts = json.loads(rpc_abi.FACTS_PATH.read_text())
        reviewed = {k: v for k, v in rpc_abi.load_reviewed().items() if k != "rpcMapMemoryDma"}
        self.assertEqual(rpc_abi.gate(facts, reviewed), [])
        moved = copy.deepcopy(facts)
        rel = moved["releases"][list(moved["releases"])[-1]]
        layout = rel["layouts"][rpc_abi.fn_to_struct(rel["slots"]["rpcMapMemoryDma"])]
        field = next(iter(layout["fields"]))
        layout["fields"][field] += 4
        errors = rpc_abi.gate(moved, reviewed)
        self.assertTrue(any("more than one layout" in e for e in errors), errors)

    def test_fixed_header_layout_change_needs_a_review(self) -> None:
        facts = json.loads(rpc_abi.FACTS_PATH.read_text())
        reviewed = rpc_abi.load_reviewed()
        self.assertEqual(rpc_abi.gate(facts, reviewed), [])
        moved = copy.deepcopy(facts)
        rel = moved["releases"][list(moved["releases"])[-1]]
        rel["layouts"]["rpc_gsp_rm_control_v03_00"]["fields"]["cmd"] += 4
        errors = rpc_abi.gate(moved, reviewed)
        self.assertTrue(any("rpc_gsp_rm_control_v03_00" in e for e in errors), errors)
        reviewed = dict(reviewed)
        reviewed["rpc_gsp_rm_control_v03_00"] = {"note": "test"}
        self.assertEqual(rpc_abi.gate(moved, reviewed), [])

    def test_add_checkout_extracts_the_new_release_without_older_trees(self) -> None:
        recorded = json.loads(rpc_abi.FACTS_PATH.read_text())
        new = "622.00.00"
        versions = list(recorded["releases"]) + [new]
        extracted = {new: copy.deepcopy(recorded["releases"][list(recorded["releases"])[-1]])}

        def fake_collect(want, recorded_releases=None):
            self.assertEqual(want, [new])
            self.assertIsNotNone(recorded_releases)
            return extracted

        out = io.StringIO()
        with mock.patch.object(rpc_abi, "OGKM", Path("/nonexistent")), \
                mock.patch.object(rpc_abi, "releases", return_value=versions), \
                mock.patch.object(rpc_abi, "ogkm_root", side_effect=lambda v: Path("/supplied") if v == new else None), \
                mock.patch.object(rpc_abi, "collect_releases", side_effect=fake_collect), \
                mock.patch.object(rpc_abi, "finish_facts", side_effect=lambda merged: {"releases": merged}), \
                redirect_stdout(out):
            got = rpc_abi.facts_for_run()
        self.assertIn(new, got["releases"])
        self.assertIn("580.178.04", got["releases"])
        self.assertIn("extracting 622.00.00", out.getvalue())

    def test_require_extractable_names_a_new_release_without_a_tree_or_facts(self) -> None:
        recorded = json.loads(rpc_abi.FACTS_PATH.read_text())
        new = "622.00.00"
        with mock.patch.object(rpc_abi, "releases", return_value=list(recorded["releases"])), \
                mock.patch.object(rpc_abi, "ogkm_root", return_value=None):
            with self.assertRaises(SystemExit) as raised:
                rpc_abi.require_extractable(new)
        self.assertIn(new, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
