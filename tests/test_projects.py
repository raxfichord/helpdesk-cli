"""Tests for the directory-based project store and TUI helpers.

Run with:

    python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import helpdesk as hd  # noqa: E402


def make_ticket(
    ticket_id: str,
    title: str,
    description: str,
    created_at: str,
    *,
    status: str = "open",
    priority: str = "medium",
    category: str = "hardware",
    assigned_to: str = "Hardware Team",
) -> hd.ProjectTicket:
    """Build a ProjectTicket with stable defaults for tests."""
    return hd.ProjectTicket(
        id=ticket_id,
        title=title,
        description=description,
        category=category,
        priority=priority,
        status=status,
        assigned_to=assigned_to,
        created_at=created_at,
        updated_at=created_at,
    )


class SlugTests(unittest.TestCase):
    def test_slugify_removes_whitespace_and_punctuation(self) -> None:
        self.assertEqual(
            hd._slugify_project_name("Printer jam on the 3rd floor!!!"),
            "printer-jam-on-the-3rd-floor",
        )

    def test_slugify_truncates_on_word_boundary(self) -> None:
        slug = hd._slugify_project_name(
            "A very long project description that should be truncated "
            "at a sensible boundary",
            30,
        )
        self.assertLessEqual(len(slug), 30)
        self.assertFalse(slug.endswith("-"))
        self.assertEqual(slug, "a-very-long-project")

    def test_slugify_handles_non_ascii_and_empty_input(self) -> None:
        self.assertEqual(hd._slugify_project_name("☃"), "project")

    def test_validation_rejects_spaces_and_overlong_names(self) -> None:
        self.assertIsNone(hd._validate_project_slug("good-name_1"))
        self.assertIsNotNone(hd._validate_project_slug("bad name"))
        self.assertIsNotNone(hd._validate_project_slug("x" * 31))
        self.assertIsNotNone(hd._validate_project_slug(".."))

    def test_unique_slug_appends_counter(self) -> None:
        self.assertEqual(hd._unique_project_slug("demo", []), "demo")
        self.assertEqual(hd._unique_project_slug("demo", ["demo"]), "demo-2")
        self.assertEqual(
            hd._unique_project_slug("demo", ["demo", "demo-2"]),
            "demo-3",
        )


class ProjectStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name) / "projects"
        self.store = hd.ProjectStore(str(self.root))

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_create_save_load_and_order(self) -> None:
        self.store.create_project("demo")
        later = make_ticket(
            "bbbb2222",
            "Update",
            "Second entry",
            "2026-12-02T12:00:00+00:00",
        )
        earlier = make_ticket(
            "aaaa1111",
            "Opening",
            "First entry",
            "2026-12-01T10:00:00+00:00",
        )

        self.store.save_ticket("demo", later)
        self.store.save_ticket("demo", earlier)

        project = self.store.get_project("demo")
        self.assertIsNotNone(project)
        assert project is not None
        self.assertEqual([t.id for t in project.tickets], ["aaaa1111", "bbbb2222"])
        self.assertEqual(project.title, "Opening")
        self.assertEqual(project.updated_at, "2026-12-02T12:00:00+00:00")
        self.assertEqual(len(list((self.root / "demo").glob("*.md"))), 2)

    def test_save_existing_ticket_rewrites_in_place(self) -> None:
        self.store.create_project("demo")
        ticket = make_ticket(
            "aaaa1111",
            "Opening",
            "First entry",
            "2026-12-01T10:00:00+00:00",
        )
        path = self.store.save_ticket("demo", ticket)

        ticket.status = "resolved"
        ticket.updated_at = "2026-12-03T00:00:00+00:00"
        again = self.store.save_ticket("demo", ticket)

        self.assertEqual(path, again)
        self.assertEqual(len(list((self.root / "demo").glob("*.md"))), 1)
        reloaded = self.store.get_project("demo")
        assert reloaded is not None
        self.assertEqual(reloaded.tickets[0].status, "resolved")

    def test_search_returns_snippets_case_insensitively(self) -> None:
        self.store.create_project("network")
        self.store.save_ticket(
            "network",
            make_ticket(
                "aaaa1111",
                "Opening",
                "Switch down.\nUsers cannot reach the VPN.",
                "2026-12-01T10:00:00+00:00",
                category="network",
            ),
        )
        self.store.save_ticket(
            "network",
            make_ticket(
                "bbbb2222",
                "Update",
                "VPN concentrator restarted.",
                "2026-12-02T10:00:00+00:00",
                category="network",
            ),
        )

        matches = self.store.search("vpn")
        self.assertEqual(len(matches), 2)
        for match in matches:
            self.assertEqual(match.project_slug, "network")
            self.assertTrue(match.snippets)
            self.assertLessEqual(len(match.snippets), 2)
            self.assertTrue(match.snippets[0].startswith("L"))

    def test_search_invalid_regex_raises(self) -> None:
        with self.assertRaises(hd.re.error):
            self.store.search("[")

    def test_get_project_rejects_path_traversal(self) -> None:
        self.assertIsNone(self.store.get_project("../escape"))
        self.assertIsNone(self.store.get_project("demo/../../escape"))

    def test_create_project_rejects_invalid_slug(self) -> None:
        with self.assertRaises(ValueError):
            self.store.create_project("../escape")
        self.assertFalse((self.root.parent / "escape").exists())

    def test_unreadable_ticket_is_skipped(self) -> None:
        self.store.create_project("demo")
        (self.root / "demo" / "broken.md").write_bytes(b"\xff\xfe\x00")

        project = self.store.get_project("demo")
        assert project is not None
        self.assertEqual(project.tickets, [])

    def test_format_round_trip(self) -> None:
        ticket = make_ticket(
            "aaaa1111",
            "A title",
            "Line one\n\nLine three",
            "2026-12-01T10:00:00+00:00",
        )
        text = hd._format_project_ticket(ticket)
        path = Path(self.tempdir.name) / "ticket.md"
        path.write_text(text, encoding="utf-8")

        parsed = hd._read_project_ticket(path)
        assert parsed is not None
        self.assertEqual(parsed.id, ticket.id)
        self.assertEqual(parsed.title, ticket.title)
        self.assertEqual(parsed.description, ticket.description)
        self.assertEqual(parsed.category, ticket.category)
        self.assertEqual(parsed.priority, ticket.priority)
        self.assertEqual(parsed.status, ticket.status)


class DefaultsAndPromptTests(unittest.TestCase):
    def test_defaults_come_from_opening_ticket(self) -> None:
        project = hd.Project(
            slug="demo",
            path=Path("/tmp/demo"),
            tickets=[
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Body",
                    "2026-12-01T10:00:00+00:00",
                    category="software",
                    priority="high",
                ),
                make_ticket(
                    "bbbb2222",
                    "Update",
                    "Body",
                    "2026-12-02T10:00:00+00:00",
                    category="network",
                    priority="low",
                ),
            ],
        )
        self.assertEqual(
            hd._project_ticket_defaults(project), ("software", "high")
        )

    def test_defaults_absent_for_empty_or_invalid_project(self) -> None:
        self.assertIsNone(hd._project_ticket_defaults(None))
        empty = hd.Project(slug="demo", path=Path("/tmp/demo"), tickets=[])
        self.assertIsNone(hd._project_ticket_defaults(empty))

        invalid = hd.Project(
            slug="demo",
            path=Path("/tmp/demo"),
            tickets=[
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Body",
                    "2026-12-01T10:00:00+00:00",
                    category="bogus",
                    priority="high",
                )
            ],
        )
        self.assertIsNone(hd._project_ticket_defaults(invalid))

    def test_defaults_are_normalized(self) -> None:
        project = hd.Project(
            slug="demo",
            path=Path("/tmp/demo"),
            tickets=[
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Body",
                    "2026-12-01T10:00:00+00:00",
                    category="Network",
                    priority="HIGH",
                )
            ],
        )
        self.assertEqual(
            hd._project_ticket_defaults(project), ("network", "high")
        )

    def test_prompt_choice_enter_accepts_default(self) -> None:
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(
                hd._prompt_choice("Category", ["a", "b"], default="b"), "b"
            )

    def test_prompt_choice_rejects_invalid_then_accepts(self) -> None:
        output = io.StringIO()
        with mock.patch("builtins.input", side_effect=["nope", "a"]):
            with redirect_stdout(output):
                choice = hd._prompt_choice("Pick", ["a", "b"])
        self.assertEqual(choice, "a")
        self.assertIn("Invalid choice", output.getvalue())

    def test_project_ticket_inherits_without_prompting(self) -> None:
        output = io.StringIO()
        with mock.patch("builtins.input", side_effect=["Title", "."]) as fake_input:
            with redirect_stdout(output):
                ticket = hd._prompt_project_ticket(
                    default_category="network",
                    default_priority="critical",
                    choose_category_priority=False,
                )
        self.assertEqual(fake_input.call_count, 2)
        self.assertEqual(ticket.category, "network")
        self.assertEqual(ticket.priority, "critical")
        self.assertIn("inherited from project", output.getvalue())

    def test_project_ticket_custom_path_prompts_with_defaults(self) -> None:
        with mock.patch(
            "builtins.input", side_effect=["Title", ".", "", ""]
        ) as fake_input:
            with redirect_stdout(io.StringIO()):
                ticket = hd._prompt_project_ticket(
                    default_category="network",
                    default_priority="low",
                    choose_category_priority=True,
                )
        self.assertEqual(fake_input.call_count, 4)
        self.assertEqual(ticket.category, "network")
        self.assertEqual(ticket.priority, "low")


class TuiHelperTests(unittest.TestCase):
    def test_wrap_preserves_blank_lines(self) -> None:
        self.assertEqual(
            hd._tui_wrap("one\n\nthree", 20),
            ["one", "", "three"],
        )

    def test_project_document_tracks_each_header(self) -> None:
        project = hd.Project(
            slug="demo",
            path=Path("/tmp/demo"),
            tickets=[
                make_ticket(
                    "aaaa1111",
                    "First",
                    "Body one",
                    "2026-12-01T10:00:00+00:00",
                ),
                make_ticket(
                    "bbbb2222",
                    "Second",
                    "Body two",
                    "2026-12-02T10:00:00+00:00",
                ),
            ],
        )
        lines, headers = hd._tui_project_document(project, 80)
        self.assertEqual(len(headers), 2)
        self.assertIn("First", lines[headers[0] + 1])
        self.assertIn("Second", lines[headers[1] + 1])
        self.assertTrue(any("[N] New ticket" in line for line in lines))


class DescriptionUpdateTests(unittest.TestCase):
    @staticmethod
    def _stdin(is_tty: bool) -> mock.Mock:
        fake = mock.Mock()
        fake.isatty.return_value = is_tty
        return fake

    @staticmethod
    def _editor_script(source: str) -> list:
        return [sys.executable, "-c", source]

    def test_optional_multiline_keeps_current_on_immediate_period(self) -> None:
        with mock.patch("builtins.input", side_effect=["."]):
            with redirect_stdout(io.StringIO()):
                self.assertIsNone(hd._prompt_optional_multiline("New description"))

    def test_optional_multiline_reads_replacement_body(self) -> None:
        with mock.patch(
            "builtins.input", side_effect=["first line", "second line", "."]
        ):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    hd._prompt_optional_multiline("New description"),
                    "first line\nsecond line",
                )

    def test_editor_pre_populates_and_returns_edits(self) -> None:
        editor = self._editor_script(
            "import pathlib, sys;"
            "p = pathlib.Path(sys.argv[1]);"
            "p.write_text(p.read_text(encoding='utf-8').replace('typo', 'fixed'))"
        )
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with redirect_stdout(io.StringIO()):
                launched, text = hd._edit_text_with_editor("a typo here")
        self.assertTrue(launched)
        self.assertEqual(text, "a fixed here")

    def test_editor_returns_none_when_unchanged(self) -> None:
        editor = self._editor_script("import sys; sys.exit(0)")
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with redirect_stdout(io.StringIO()):
                launched, text = hd._edit_text_with_editor("unchanged")
        self.assertTrue(launched)
        self.assertIsNone(text)

    def test_editor_reports_not_launched_without_command(self) -> None:
        with mock.patch.object(hd, "_tui_editor_command", return_value=[]):
            self.assertEqual(hd._edit_text_with_editor("body"), (False, None))

    def test_new_description_editor_starts_from_seed(self) -> None:
        editor = self._editor_script(
            "import pathlib, sys;"
            "p = pathlib.Path(sys.argv[1]);"
            "assert p.read_text(encoding='utf-8') == 'Brief seed';"
            "p.write_text('Brief seed\\nExpanded details')"
        )
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with redirect_stdout(io.StringIO()):
                    text = hd._prompt_new_description("Brief seed")
        self.assertEqual(text, "Brief seed\nExpanded details")

    def test_new_description_keeps_seed_when_editor_unchanged(self) -> None:
        editor = self._editor_script("import sys; sys.exit(0)")
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with redirect_stdout(io.StringIO()):
                    text = hd._prompt_new_description("Brief seed")
        self.assertEqual(text, "Brief seed")

    def test_new_description_falls_back_without_editor(self) -> None:
        with mock.patch.object(hd, "_tui_editor_command", return_value=[]):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with mock.patch(
                    "builtins.input", side_effect=["Full body", "."]
                ):
                    with redirect_stdout(io.StringIO()):
                        text = hd._prompt_new_description("Brief seed")
        self.assertEqual(text, "Full body")

    def test_new_description_does_not_launch_editor_when_piped(self) -> None:
        editor = self._editor_script("import sys; sys.exit(0)")
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with mock.patch.object(hd.sys, "stdin", self._stdin(False)):
                with mock.patch(
                    "builtins.input", side_effect=["Piped body", "."]
                ):
                    with redirect_stdout(io.StringIO()):
                        text = hd._prompt_new_description("Brief seed")
        self.assertEqual(text, "Piped body")

    def test_project_ticket_seeds_description_editor(self) -> None:
        editor = self._editor_script(
            "import pathlib, sys;"
            "p = pathlib.Path(sys.argv[1]);"
            "assert p.read_text(encoding='utf-8') == 'Brief seed';"
            "p.write_text('Brief seed\\nMore detail')"
        )
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with mock.patch.object(
                    hd, "_prompt_choice", side_effect=["hardware", "medium"]
                ):
                    with mock.patch("builtins.input", side_effect=["Title"]):
                        with redirect_stdout(io.StringIO()):
                            ticket = hd._prompt_project_ticket(
                                description_hint="Brief seed",
                                initial_description="Brief seed",
                            )
        self.assertEqual(ticket.description, "Brief seed\nMore detail")

    def test_prompt_uses_editor_with_current_text(self) -> None:
        editor = self._editor_script(
            "import pathlib, sys;"
            "p = pathlib.Path(sys.argv[1]);"
            "assert p.read_text(encoding='utf-8') == 'Old body';"
            "p.write_text('Old body extended')"
        )
        with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with redirect_stdout(io.StringIO()):
                    text = hd._prompt_description_update("Old body")
        self.assertEqual(text, "Old body extended")

    def test_prompt_falls_back_to_line_input_without_editor(self) -> None:
        with mock.patch.object(hd, "_tui_editor_command", return_value=[]):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with mock.patch("builtins.input", side_effect=["replacement", "."]):
                    with redirect_stdout(io.StringIO()):
                        text = hd._prompt_description_update("Old body")
        self.assertEqual(text, "replacement")

    def test_tui_update_legacy_changes_description(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hd.TicketStore(str(Path(tmp) / "tickets.json"))
            ticket = hd.Ticket(
                title="Printer jam",
                description="Old body",
                category=hd.Category.HARDWARE,
                priority=hd.Priority.MEDIUM,
            )
            store.save([ticket])

            answers = [ticket.id, "", "", "", "New body line 1", "New body line 2", "."]
            with mock.patch.object(hd.sys, "stdin", self._stdin(False)):
                with mock.patch("builtins.input", side_effect=answers):
                    with redirect_stdout(io.StringIO()):
                        message = hd._tui_update(store)

            self.assertIn("updated", message.lower())
            reloaded = store.load()[0]
            self.assertEqual(reloaded.description, "New body line 1\nNew body line 2")
            self.assertTrue(
                any(
                    event["action"] == "description_changed"
                    for event in reloaded.history
                )
            )

    def test_tui_project_update_changes_description(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hd.ProjectStore(tmp)
            store.create_project("demo")
            store.save_ticket(
                "demo",
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Old body",
                    "2026-12-01T10:00:00+00:00",
                ),
            )
            project = store.get_project("demo")
            assert project is not None
            answers = ["", "", "", "New body", "."]
            with mock.patch.object(hd.sys, "stdin", self._stdin(False)):
                with mock.patch("builtins.input", side_effect=answers):
                    with redirect_stdout(io.StringIO()):
                        message = hd._tui_update_project_ticket(
                            store, "demo", project.tickets[0]
                        )

            self.assertIn("updated", message.lower())
            reloaded = store.get_project("demo")
            assert reloaded is not None
            self.assertEqual(reloaded.tickets[0].description, "New body")

    def test_tui_project_update_applies_editor_edit(self) -> None:
        editor = self._editor_script(
            "import pathlib, sys;"
            "p = pathlib.Path(sys.argv[1]);"
            "p.write_text(p.read_text(encoding='utf-8') + ' extended')"
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = hd.ProjectStore(tmp)
            store.create_project("demo")
            store.save_ticket(
                "demo",
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Old body",
                    "2026-12-01T10:00:00+00:00",
                ),
            )
            project = store.get_project("demo")
            assert project is not None
            with mock.patch.object(hd, "_tui_editor_command", return_value=editor):
                with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                    with mock.patch.object(
                        hd, "_tui_read_key", side_effect=["enter", "enter", "enter"]
                    ):
                        with redirect_stdout(io.StringIO()):
                            message = hd._tui_update_project_ticket(
                                store, "demo", project.tickets[0]
                            )

            self.assertIn("updated", message.lower())
            reloaded = store.get_project("demo")
            assert reloaded is not None
            self.assertEqual(reloaded.tickets[0].description, "Old body extended")

    def test_tui_project_update_keeps_description_on_period(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hd.ProjectStore(tmp)
            store.create_project("demo")
            store.save_ticket(
                "demo",
                make_ticket(
                    "aaaa1111",
                    "Opening",
                    "Old body",
                    "2026-12-01T10:00:00+00:00",
                ),
            )
            project = store.get_project("demo")
            assert project is not None
            with mock.patch.object(hd.sys, "stdin", self._stdin(False)):
                with mock.patch("builtins.input", side_effect=["", "", "", "."]):
                    with redirect_stdout(io.StringIO()):
                        message = hd._tui_update_project_ticket(
                            store, "demo", project.tickets[0]
                        )

            self.assertIn("no changes", message.lower())
            reloaded = store.get_project("demo")
            assert reloaded is not None
            self.assertEqual(reloaded.tickets[0].description, "Old body")


class LineEditTests(unittest.TestCase):
    def test_stdlib_readline_is_loaded_when_available(self) -> None:
        try:
            import readline as stdlib_readline
        except ImportError:
            self.skipTest("readline module unavailable")
        self.assertIs(hd.readline, stdlib_readline)

    def _apply(
        self, text: str, cursor: int, keys: list
    ) -> tuple:
        kill_buffer = ""
        for key in keys:
            text, cursor, kill_buffer, handled = hd._apply_line_edit(
                text, cursor, key, kill_buffer
            )
            self.assertTrue(handled, key)
        return text, cursor, kill_buffer

    def test_insert_and_delete_at_cursor(self) -> None:
        self.assertEqual(self._apply("ac", 1, ["b"])[:2], ("abc", 2))
        self.assertEqual(self._apply("abc", 1, ["delete"])[:2], ("ac", 1))
        self.assertEqual(self._apply("abc", 2, ["backspace"])[:2], ("ac", 1))
        self.assertEqual(self._apply("abc", 0, ["left"])[:2], ("abc", 0))
        self.assertEqual(self._apply("abc", 3, ["right"])[:2], ("abc", 3))

    def test_home_end_and_ctrl_movement(self) -> None:
        self.assertEqual(self._apply("hello", 4, ["home"])[:2], ("hello", 0))
        self.assertEqual(self._apply("hello", 1, ["end"])[:2], ("hello", 5))
        self.assertEqual(self._apply("hello", 4, ["\x01"])[:2], ("hello", 0))
        self.assertEqual(self._apply("hello", 1, ["\x05"])[:2], ("hello", 5))
        self.assertEqual(self._apply("hello", 3, ["\x02"])[:2], ("hello", 2))
        self.assertEqual(self._apply("hello", 3, ["\x06"])[:2], ("hello", 4))

    def test_kill_and_yank(self) -> None:
        self.assertEqual(
            self._apply("alpha beta", 5, ["\x0b", "\x19", "\x19"])[:2],
            ("alpha beta beta", 15),
        )
        self.assertEqual(
            self._apply("alpha beta", 5, ["\x15", "\x19"])[:2],
            ("alpha beta", 5),
        )

        text, cursor, killed = self._apply("alpha beta", 10, ["\x17"])
        self.assertEqual((text, cursor, killed), ("alpha ", 6, "beta"))
        text, cursor, killed = self._apply("alpha beta", 6, ["\x17"])
        self.assertEqual((text, cursor, killed), ("beta", 0, "alpha "))

    def test_word_movement(self) -> None:
        self.assertEqual(
            self._apply("alpha beta gamma", 16, ["alt-b"])[:2],
            ("alpha beta gamma", 11),
        )
        self.assertEqual(
            self._apply("alpha beta gamma", 11, ["alt-b"])[:2],
            ("alpha beta gamma", 6),
        )
        self.assertEqual(
            self._apply("alpha beta gamma", 6, ["alt-f"])[:2],
            ("alpha beta gamma", 10),
        )
        self.assertEqual(
            self._apply("alpha beta gamma", 10, ["alt-f"])[:2],
            ("alpha beta gamma", 16),
        )

    def test_transpose(self) -> None:
        self.assertEqual(self._apply("abcd", 2, ["\x14"])[:2], ("acbd", 3))
        self.assertEqual(self._apply("abcd", 4, ["\x14"])[:2], ("abdc", 4))
        self.assertEqual(self._apply("abcd", 0, ["\x14"])[:2], ("abcd", 0))

    def test_ctrl_d_is_unhandled_on_empty_buffer(self) -> None:
        _text, _cursor, _kill, handled = hd._apply_line_edit("", 0, "\x04")
        self.assertFalse(handled)


class TuiKeyTests(unittest.TestCase):
    @staticmethod
    def _stdin() -> mock.Mock:
        fake = mock.Mock()
        fake.isatty.return_value = True
        fake.fileno.return_value = 0
        return fake

    def _read_sequence(self, chunks: list) -> str:
        selects = [([0], [], []) for _ in range(len(chunks) - 1)]
        selects.append(([], [], []))
        with mock.patch.object(hd.sys, "stdin", self._stdin()):
            with mock.patch.object(hd, "termios", mock.Mock()):
                with mock.patch.object(hd, "tty", mock.Mock()):
                    with mock.patch.object(
                        hd.os, "read", side_effect=chunks
                    ):
                        with mock.patch.object(
                            hd.select, "select", side_effect=selects
                        ):
                            return hd._tui_read_key()

    def test_delete_sequence(self) -> None:
        self.assertEqual(self._read_sequence([b"\x1b", b"[", b"3", b"~"]), "delete")

    def test_left_and_right_arrow_sequences(self) -> None:
        self.assertEqual(self._read_sequence([b"\x1b", b"[", b"D"]), "left")
        self.assertEqual(self._read_sequence([b"\x1b", b"[", b"C"]), "right")

    def test_alt_word_movement_sequences(self) -> None:
        self.assertEqual(self._read_sequence([b"\x1b", b"b"]), "alt-b")
        self.assertEqual(self._read_sequence([b"\x1b", b"f"]), "alt-f")


class SelectPromptTests(unittest.TestCase):
    IDS = ["ab45c55a", "ab2c55ba", "2aaa4b66", "43ecc543", "4b34cd3d"]

    @staticmethod
    def _stdin(is_tty: bool) -> mock.Mock:
        fake = mock.Mock()
        fake.isatty.return_value = is_tty
        return fake

    def test_unique_prefix_is_case_insensitive(self) -> None:
        choice, matches = hd._resolve_select("L", ["low", "medium", "high"])
        self.assertEqual(choice, "low")
        self.assertEqual(matches, ["low"])

    def test_shortest_unique_prefix_for_priorities(self) -> None:
        choices = ["low", "medium", "high", "critical"]
        for typed, expected in [("l", "low"), ("m", "medium"), ("h", "high"), ("c", "critical")]:
            with self.subTest(typed=typed):
                self.assertEqual(hd._resolve_select(typed, choices)[0], expected)

    def test_ambiguous_prefix_returns_no_choice(self) -> None:
        choice, matches = hd._resolve_select("ab", self.IDS)
        self.assertIsNone(choice)
        self.assertEqual(matches, ["ab45c55a", "ab2c55ba"])

    def test_ids_disambiguate_by_first_differing_character(self) -> None:
        self.assertEqual(hd._resolve_select("2", self.IDS)[0], "2aaa4b66")
        self.assertEqual(hd._resolve_select("ab4", self.IDS)[0], "ab45c55a")
        self.assertEqual(hd._resolve_select("ab2", self.IDS)[0], "ab2c55ba")

    def test_exact_value_wins_over_longer_prefix_matches(self) -> None:
        self.assertEqual(hd._resolve_select("a", ["a", "ab"])[0], "a")

    def test_blank_uses_default_or_allows_empty(self) -> None:
        self.assertEqual(hd._resolve_select("", ["a", "b"], default="b")[0], "b")
        self.assertEqual(hd._resolve_select("", ["a", "b"], allow_empty=True)[0], "")
        self.assertIsNone(hd._resolve_select("", ["a", "b"])[0])

    def test_prompt_choice_accepts_unique_prefix(self) -> None:
        with mock.patch("builtins.input", side_effect=["c"]):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    hd._prompt_choice("Priority", ["low", "medium", "high", "critical"]),
                    "critical",
                )

    def test_prompt_select_reports_ambiguous_then_accepts(self) -> None:
        output = io.StringIO()
        with mock.patch.object(hd.sys, "stdin", self._stdin(False)):
            with mock.patch("builtins.input", side_effect=["ab", "ab4"]):
                with redirect_stdout(output):
                    choice = hd._prompt_select("Ticket ID", self.IDS)
        self.assertEqual(choice, "ab45c55a")
        self.assertIn("Ambiguous prefix 'ab'", output.getvalue())

    def test_select_block_highlights_only_matches(self) -> None:
        with mock.patch.object(hd.color, "enabled", True):
            lines = hd._select_block("Ticket ID", "ab", self.IDS, None, False, 80)
        rendered = "\n".join(lines)
        self.assertIn(f"{hd.color.REVERSE}ab{hd.color.RESET}45c55a", rendered)
        self.assertNotIn("2aaa4b66", rendered)

    def test_live_prompt_highlights_and_accepts(self) -> None:
        output = io.StringIO()
        keys = ["a", "b", "4", "enter"]
        with mock.patch.object(hd.color, "enabled", True):
            with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
                with mock.patch.object(hd, "_tui_read_key", side_effect=keys):
                    with mock.patch.object(
                        hd.shutil,
                        "get_terminal_size",
                        return_value=os.terminal_size((80, 24)),
                    ):
                        with redirect_stdout(output):
                            choice = hd._prompt_select("Ticket ID", self.IDS)
        self.assertEqual(choice, "ab45c55a")
        self.assertIn(f"{hd.color.REVERSE}ab{hd.color.RESET}45c55a", output.getvalue())

    def test_live_prompt_edits_mid_prefix(self) -> None:
        keys = ["a", "c", "left", "b", "enter"]
        with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
            with mock.patch.object(hd, "_tui_read_key", side_effect=keys):
                with mock.patch.object(
                    hd.shutil,
                    "get_terminal_size",
                    return_value=os.terminal_size((80, 24)),
                ):
                    with redirect_stdout(io.StringIO()):
                        choice = hd._prompt_select("Code", ["abc", "xyz"])
        self.assertEqual(choice, "abc")

    def test_live_prompt_home_and_end_editing(self) -> None:
        keys = ["b", "c", "home", "a", "end", "d", "enter"]
        with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
            with mock.patch.object(hd, "_tui_read_key", side_effect=keys):
                with mock.patch.object(
                    hd.shutil,
                    "get_terminal_size",
                    return_value=os.terminal_size((80, 24)),
                ):
                    with redirect_stdout(io.StringIO()):
                        choice = hd._prompt_select("Code", ["abcd"])
        self.assertEqual(choice, "abcd")

    def test_live_prompt_ctrl_a_and_ctrl_e_editing(self) -> None:
        keys = ["b", "c", "\x01", "a", "\x05", "d", "enter"]
        with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
            with mock.patch.object(hd, "_tui_read_key", side_effect=keys):
                with mock.patch.object(
                    hd.shutil,
                    "get_terminal_size",
                    return_value=os.terminal_size((80, 24)),
                ):
                    with redirect_stdout(io.StringIO()):
                        choice = hd._prompt_select("Code", ["abcd"])
        self.assertEqual(choice, "abcd")

    def test_live_prompt_ctrl_d_on_empty_cancels(self) -> None:
        with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
            with mock.patch.object(hd, "_tui_read_key", return_value="\x04"):
                with redirect_stdout(io.StringIO()):
                    with self.assertRaises(EOFError):
                        hd._prompt_select("Ticket ID", self.IDS)

    def test_live_prompt_cancels_on_escape(self) -> None:
        with mock.patch.object(hd.sys, "stdin", self._stdin(True)):
            with mock.patch.object(hd, "_tui_read_key", return_value="esc"):
                with redirect_stdout(io.StringIO()):
                    with self.assertRaises(EOFError):
                        hd._prompt_select("Ticket ID", self.IDS)


if __name__ == "__main__":
    unittest.main()
