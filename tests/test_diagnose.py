"""The diagnostic response must not echo document names or process errors."""

import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

from vicugna_proof import _wsl, __version__

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/setup-reader-wsl.py"


class Diagnostics(unittest.TestCase):
    def test_status_matches_exit_code_and_redacts_details(self):
        for failure, expected in (
            (None, "ready"),
            (FileNotFoundError("private"), "missing-wsl"),
            (subprocess.TimeoutExpired("private", 1), "reader-timeout"),
            (OSError("private"), "reader-unavailable"),
            (ValueError("private"), "reader-unavailable"),
        ):
            with self.subTest(expected), patch.object(sys, "argv", [str(SCRIPT), "--json"]), \
                    patch.object(sys, "platform", "win32"), patch.object(sys, "version_info", (3, 12)), \
                    patch.object(_wsl, "preflight", side_effect=failure), \
                    contextlib.redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit) as exit_:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertEqual(exit_.exception.code, int(failure is not None))
            self.assertEqual(json.loads(output.getvalue()), {"reader": expected, "engineVersion": __version__})

    def test_non_windows_never_opens_a_guest(self):
        probe = runpy.run_path(str(SCRIPT))["diagnose"]
        with patch.object(sys, "platform", "linux"), patch.object(_wsl, "preflight") as guest:
            self.assertEqual(probe(), "unsupported-host")
            guest.assert_not_called()
