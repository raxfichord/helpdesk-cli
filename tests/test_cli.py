"""Tests for top-level CLI dispatch.

Run with:

    python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import helpdesk as hd  # noqa: E402


class NoArgumentDispatchTest(unittest.TestCase):
    @mock.patch.object(hd, "cmd_interactive")
    def test_no_arguments_launches_interactive(
        self, fake_interactive: mock.Mock
    ) -> None:
        with mock.patch.object(sys, "argv", ["helpdesk.py"]):
            hd.main()

        fake_interactive.assert_called_once()
        args = fake_interactive.call_args.args[0]
        self.assertIsNone(args.command)

    @mock.patch.object(hd, "cmd_interactive")
    def test_subcommand_still_dispatches_to_its_handler(
        self, fake_interactive: mock.Mock
    ) -> None:
        with mock.patch.object(sys, "argv", ["helpdesk.py", "list"]):
            with mock.patch.object(hd, "cmd_list") as fake_list:
                hd.main()

        fake_list.assert_called_once()
        fake_interactive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
