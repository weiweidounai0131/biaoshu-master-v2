#!/usr/bin/env python3
"""Tests for the unified scripts/cli.py dispatcher."""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cli


class UnifiedCliTest(unittest.TestCase):
    def test_all_registered_command_scripts_exist(self) -> None:
        for name, (rel_script, _desc) in cli.COMMANDS.items():
            target = SCRIPTS_DIR / rel_script
            self.assertTrue(target.is_file(), f"Command {name} points to missing script {target}")

    def test_help_and_unknown_command_exit_codes(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("merge-word", buf.getvalue())
        self.assertIn("delivery", buf.getvalue())
        self.assertEqual(cli.main(["nonexistent-command"]), 2)

    def test_dispatch_subcommand_help(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["merge-word", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("project_dir", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
