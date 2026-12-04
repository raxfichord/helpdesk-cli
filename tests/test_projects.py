"""Tests for the directory-based project store and TUI helpers.

Run with:

    python -m unittest discover -s tests
"""

from __future__ import annotations

import io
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


if __name__ == "__main__":
    unittest.main()
