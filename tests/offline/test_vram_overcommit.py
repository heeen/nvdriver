"""Check VRAM runner failures without probing a GPU or building the helper."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import vram_overcommit as runner  # noqa: E402


class VramOvercommit(unittest.TestCase):
    def test_bad_hold_fails_before_probing(self):
        for size in ("-1", "0", "1", "1073741825"):
            argv = ["runner", "--beside", "true", "--only", "beside", "--hold", size]
            with self.subTest(size=size), patch.object(sys, "argv", argv), patch.object(runner, "environment") as env:
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    runner.main()
                self.assertEqual(error.exception.code, 2)
                env.assert_not_called()

    def test_failed_check_keeps_both_results(self):
        with patch.object(runner, "Program") as program, patch.object(subprocess, "run") as run:
            helper = program.return_value
            helper.result = {"held_mib": 2}
            helper.check.side_effect = RuntimeError("helper exited")
            helper.process.poll.return_value = None
            run.return_value.returncode = 7
            result = runner.together("helper", ["cuda"], 2, "exit 7")
            self.assertEqual(result["beside"], {"command": "exit 7", "exit": 7})
            self.assertEqual(result["programs"], [{"held_mib": 2}])
            self.assertEqual(result["error"], "helper exited")
            helper.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
