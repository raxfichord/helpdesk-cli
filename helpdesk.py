#!/usr/bin/env python

"""Help Desk Ticket Logger — a local CLI ticketing system.

A command-line tool for creating, tracking, and managing help desk
tickets. All data is stored in a local JSON file with zero external
dependencies. A directory-based project store keeps long-running work
in human-editable Markdown files alongside the JSON ticket store.
"""

from __future__ import annotations

import argparse
import csv
import html as html_mod
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from enum import Enum
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:  # Standard library; enables GNU readline editing for input().
    import readline  # noqa: F401
except ImportError:  # pragma: no cover - platform without readline
    readline = None  # type: ignore[assignment]

try:  # POSIX-only; the TUI degrades to line input when unavailable.
    import termios
    import tty
except ImportError:  # pragma: no cover - non-POSIX platforms
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# ANSI color support
# ---------------------------------------------------------------------------

class _Color:
    """ANSI escape codes for terminal coloring.

    All methods return plain text when color is disabled via --no-color
    or when stdout is not a TTY.
    """

    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    REVERSE = "\033[7m"
    RESET = "\033[0m"

    def __init__(self) -> None:
        """Initialize with color enabled by default."""
        self.enabled: bool = True

    def _wrap(self, code: str, text: str) -> str:
        """Wrap text in an ANSI escape sequence.

        Args:
            code: The ANSI escape code to apply.
            text: The text to colorize.

        Returns:
            The wrapped string, or the original text if color is off.
        """
        if not self.enabled:
            return text
        return f"{code}{text}{self.RESET}"

    def red(self, text: str) -> str:
        """Apply red color to text."""
        return self._wrap(self.RED, text)

    def green(self, text: str) -> str:
        """Apply green color to text."""
        return self._wrap(self.GREEN, text)

    def yellow(self, text: str) -> str:
        """Apply yellow color to text."""
        return self._wrap(self.YELLOW, text)

    def bold(self, text: str) -> str:
        """Apply bold styling to text."""
        return self._wrap(self.BOLD, text)

    def dim(self, text: str) -> str:
        """Apply dim styling to text."""
        return self._wrap(self.DIM, text)

    def reverse(self, text: str) -> str:
        """Apply reverse-video styling to text."""
        return self._wrap(self.REVERSE, text)


color = _Color()


def _color_priority(value: str) -> str:
    """Colorize a priority value.

    Args:
        value: The priority string (low, medium, high, critical).

    Returns:
        The colorized string.
    """
    if value in ("critical", "high"):
        return color.red(value)
    if value == "medium":
        return color.yellow(value)
    return value


def _color_status(value: str) -> str:
    """Colorize a status value.

    Args:
        value: The status string (open, in-progress, resolved, closed).

    Returns:
        The colorized string.
    """
    if value in ("resolved", "closed"):
        return color.green(value)
    return value


def _pad_colored(text: str, raw: str, width: int) -> str:
    """Left-pad a possibly-colored string to a fixed visible width.

    ANSI codes are invisible but consume characters in the string.
    This pads based on the *raw* (uncolored) length so columns align.

    Args:
        text: The string that may contain ANSI codes.
        raw: The plain-text version (no ANSI codes).
        width: The desired visible column width.

    Returns:
        The padded string.
    """
    padding = width - len(raw)
    if padding > 0:
        return text + " " * padding
    return text


# ---------------------------------------------------------------------------
# SLA thresholds (hours)
# ---------------------------------------------------------------------------

SLA_THRESHOLDS: Dict[str, int] = {
    "critical": 4,
    "high": 8,
    "medium": 24,
    "low": 72,
}


def _color_sla(value: str) -> str:
    """Colorize an SLA status string.

    Args:
        value: The SLA status (on-track, warning, breached).

    Returns:
        The colorized string.
    """
    if value == "breached":
        return color.red(value)
    if value == "warning":
        return color.yellow(value)
    return color.green(value)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class Category(str, Enum):
    """Valid ticket categories."""

    HARDWARE = "hardware"
    SOFTWARE = "software"
    NETWORK = "network"
    AV_EQUIPMENT = "av-equipment"
    ACCOUNT = "account"
    OTHER = "other"


class Priority(str, Enum):
    """Valid ticket priority levels (ascending severity)."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Status(str, Enum):
    """Valid ticket lifecycle statuses."""

    OPEN = "open"
    IN_PROGRESS = "in-progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


# ---------------------------------------------------------------------------
# Ticket dataclass
# ---------------------------------------------------------------------------

def _generate_id() -> str:
    """Generate a unique ticket ID."""
    return uuid.uuid4().hex[:8]


def _now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Ticket:
    """Represents a single help desk ticket.

    Attributes:
        id: Unique identifier for the ticket.
        title: Short summary of the issue.
        description: Detailed description of the problem.
        category: The area the issue falls under.
        priority: How urgent the issue is.
        status: Current lifecycle state of the ticket.
        assigned_to: The person or team the ticket is assigned to.
        created_at: ISO 8601 timestamp of when the ticket was created.
        updated_at: ISO 8601 timestamp of the last modification.
        history: Audit log — a list of dicts recording every change.
    """

    title: str
    description: str
    category: Category
    priority: Priority
    id: str = field(default_factory=_generate_id)
    status: Status = Status.OPEN
    assigned_to: str = ""
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    history: List[dict] = field(default_factory=list)

    def log_event(
        self,
        action: str,
        old_value: Optional[str] = None,
        new_value: Optional[str] = None,
    ) -> None:
        """Append an entry to the ticket's audit history.

        Args:
            action: Short label like "created", "status_changed", etc.
            old_value: The previous value (None for creation events).
            new_value: The new value.
        """
        self.history.append({
            "timestamp": _now_iso(),
            "action": action,
            "old_value": old_value,
            "new_value": new_value,
        })

    def sla_status(self) -> str:
        """Calculate the current SLA status for this ticket.

        Compares elapsed time since creation against the SLA threshold
        for the ticket's priority level.

        Returns:
            ``"on-track"`` if under 75 % of the threshold,
            ``"warning"`` if 75 %+ elapsed but not yet breached,
            ``"breached"`` if the threshold has been exceeded.
        """
        threshold_hours = SLA_THRESHOLDS.get(self.priority.value, 72)
        threshold = timedelta(hours=threshold_hours)
        created = datetime.fromisoformat(self.created_at)
        elapsed = datetime.now(timezone.utc) - created

        if elapsed >= threshold:
            return "breached"
        if elapsed >= threshold * 0.75:
            return "warning"
        return "on-track"

    def to_dict(self) -> dict:
        """Serialize the ticket to a plain dictionary.

        Enum values are stored as their string representations so the
        JSON file stays human-readable.

        Returns:
            A dictionary suitable for JSON serialization.
        """
        data = asdict(self)
        data["category"] = self.category.value
        data["priority"] = self.priority.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Ticket:
        """Deserialize a ticket from a plain dictionary.

        Args:
            data: Dictionary with ticket field values.

        Returns:
            A fully constructed Ticket instance.

        Raises:
            KeyError: If a required field is missing.
            ValueError: If an enum value is invalid.
        """
        return cls(
            id=data["id"],
            title=data["title"],
            description=data["description"],
            category=Category(data["category"]),
            priority=Priority(data["priority"]),
            status=Status(data["status"]),
            assigned_to=data.get("assigned_to", ""),
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            history=data.get("history", []),
        )


# ---------------------------------------------------------------------------
# Ticket store (JSON persistence)
# ---------------------------------------------------------------------------

class TicketStore:
    """Handles reading and writing tickets to a local JSON file.

    The store keeps all tickets in a single ``tickets.json`` file.  On
    every write the entire list is serialized; on every read it is
    deserialized back into :class:`Ticket` objects.

    Attributes:
        path: The filesystem path to the JSON data file.
    """

    DEFAULT_FILE = "tickets.json"

    def __init__(self, path: Optional[str] = None) -> None:
        """Initialize the ticket store.

        Args:
            path: Optional path to the JSON file.  Defaults to
                ``tickets.json`` in the current working directory.
        """
        self.path: Path = Path(path) if path else Path(self.DEFAULT_FILE)

    def load(self) -> List[Ticket]:
        """Read all tickets from the JSON file.

        Returns:
            A list of Ticket objects.  Returns an empty list when the
            file does not yet exist.

        Raises:
            SystemExit: If the file exists but contains malformed JSON
                or ticket data that cannot be deserialized.
        """
        if not self.path.exists():
            return []

        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"Error: could not read {self.path}: {exc}")
            raise SystemExit(1)

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"Error: {self.path} contains invalid JSON: {exc}")
            raise SystemExit(1)

        if not isinstance(data, list):
            print(f"Error: {self.path} should contain a JSON array.")
            raise SystemExit(1)

        tickets: List[Ticket] = []
        for i, entry in enumerate(data):
            try:
                tickets.append(Ticket.from_dict(entry))
            except (KeyError, ValueError) as exc:
                print(f"Error: ticket at index {i} is malformed: {exc}")
                raise SystemExit(1)

        return tickets

    def save(self, tickets: List[Ticket]) -> None:
        """Write the full list of tickets to the JSON file atomically.

        Writes to a temporary file in the same directory, then uses
        ``os.replace()`` to atomically swap it over the target path.
        This prevents data corruption if the process crashes mid-write.

        Args:
            tickets: The complete list of tickets to persist.

        Raises:
            SystemExit: If the file cannot be written.
        """
        data = [t.to_dict() for t in tickets]
        payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

        tmp_fd = None
        try:
            tmp_fd = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".tmp",
                dir=self.path.parent,
                delete=False,
            )
            tmp_fd.write(payload)
            tmp_fd.close()
            os.replace(tmp_fd.name, self.path)
        except OSError as exc:
            # Clean up the temp file on failure
            if tmp_fd is not None:
                try:
                    os.unlink(tmp_fd.name)
                except OSError:
                    pass
            print(f"Error: could not write {self.path}: {exc}")
            raise SystemExit(1)

    def find_by_id(self, ticket_id: str) -> Optional[Ticket]:
        """Look up a single ticket by its ID.

        Args:
            ticket_id: The unique ticket identifier to search for.

        Returns:
            The matching Ticket, or None if not found.
        """
        tickets = self.load()
        for ticket in tickets:
            if ticket.id == ticket_id:
                return ticket
        return None


# ---------------------------------------------------------------------------
# Project store (directory-per-project, Markdown ticket files)
# ---------------------------------------------------------------------------

PROJECT_SLUG_MAX_LENGTH = 30
PROJECT_TICKET_SUFFIX = ".md"
PROJECT_HEADER_SEPARATOR = "---"


def _slugify_project_name(text: str, max_length: int = PROJECT_SLUG_MAX_LENGTH) -> str:
    """Turn a free-form description into a safe project directory name.

    The result is lowercase, contains only letters, digits, hyphens and
    underscores, and is truncated on a word boundary so it stays within
    ``max_length`` characters.

    Args:
        text: The brief project description supplied by the user.
        max_length: Maximum length of the generated slug.

    Returns:
        A whitespace-free directory name such as ``printer-jam-3rd-floor``.
    """
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9_-]+", "-", ascii_text)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_")

    if len(slug) > max_length:
        truncated = slug[:max_length]
        boundary = max(truncated.rfind("-"), truncated.rfind("_"))
        if boundary > 0:
            truncated = truncated[:boundary]
        slug = truncated.rstrip("-_")

    return slug or "project"


def _validate_project_slug(
    name: str, max_length: int = PROJECT_SLUG_MAX_LENGTH
) -> Optional[str]:
    """Validate a user-edited project directory name.

    Args:
        name: The proposed directory name.
        max_length: Maximum allowed length.

    Returns:
        ``None`` when the name is valid, otherwise a human-readable error.
    """
    if not name:
        return "Project directory name cannot be empty."
    if len(name) > max_length:
        return f"Project directory name must be {max_length} characters or fewer."
    if name in (".", ".."):
        return "Project directory name cannot be '.' or '..'."
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return "Use only letters, digits, hyphens and underscores (no spaces)."
    return None


def _unique_project_slug(
    base: str, taken: List[str], max_length: int = PROJECT_SLUG_MAX_LENGTH
) -> str:
    """Return ``base`` or the first available numbered variant of it.

    Args:
        base: The preferred slug.
        taken: Slugs that already exist in the project store.
        max_length: Maximum allowed length.

    Returns:
        A slug that is not present in ``taken``.
    """
    existing = set(taken)
    if base not in existing:
        return base

    counter = 2
    while True:
        suffix = f"-{counter}"
        stem = base[: max_length - len(suffix)].rstrip("-_") or "project"
        candidate = f"{stem}{suffix}"
        if candidate not in existing:
            return candidate
        counter += 1


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text to ``path`` atomically using a sibling temp file.

    Args:
        path: Destination file.
        text: Complete file contents.

    Raises:
        OSError: If the file cannot be written or replaced.
    """
    tmp_name: Optional[str] = None
    try:
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".tmp",
            dir=str(path.parent),
            delete=False,
        )
        tmp_name = handle.name
        handle.write(text)
        handle.close()
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


@dataclass
class ProjectTicket:
    """A single ticket stored as a Markdown file inside a project directory.

    Attributes:
        id: Unique identifier for the ticket.
        title: Short summary shown in the collated project view.
        description: Full Markdown/plain-text body of the ticket.
        category: Ticket category as stored in the file.
        priority: Ticket priority as stored in the file.
        status: Ticket status as stored in the file.
        assigned_to: Team or person assigned to the ticket.
        created_at: ISO 8601 creation timestamp.
        updated_at: ISO 8601 last-modified timestamp.
        path: Location of the source file on disk.
    """

    id: str
    title: str
    description: str
    category: str
    priority: str
    status: str
    assigned_to: str
    created_at: str
    updated_at: str
    path: Path = field(default_factory=Path)

    def sla_status(self) -> str:
        """Calculate an SLA status using the same thresholds as Ticket."""
        threshold = timedelta(hours=SLA_THRESHOLDS.get(self.priority, 72))
        try:
            created = datetime.fromisoformat(self.created_at)
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return "on-track"

        elapsed = datetime.now(timezone.utc) - created
        if elapsed >= threshold:
            return "breached"
        if elapsed >= threshold * 0.75:
            return "warning"
        return "on-track"


@dataclass
class Project:
    """A project directory and the tickets parsed from its files."""

    slug: str
    path: Path
    tickets: List[ProjectTicket] = field(default_factory=list)

    @property
    def title(self) -> str:
        """Return the opening ticket's title, or a fallback label."""
        return self.tickets[0].title if self.tickets else self.slug

    @property
    def updated_at(self) -> str:
        """Return the most recent ticket timestamp, if any."""
        if not self.tickets:
            return ""
        return max(ticket.updated_at or ticket.created_at for ticket in self.tickets)


@dataclass
class ProjectMatch:
    """A file in a project whose contents matched a regular expression."""

    project_slug: str
    path: Path
    filename: str
    snippets: List[str] = field(default_factory=list)


def _format_project_ticket(ticket: ProjectTicket) -> str:
    """Serialize a project ticket to the canonical Markdown file format.

    Args:
        ticket: The ticket to serialize.

    Returns:
        A complete Markdown document with a metadata header and body.
    """
    title = " ".join(ticket.title.split()) or "(untitled)"
    body = ticket.description.strip("\n")
    lines = [
        f"# {title}",
        "",
        f"ID: {ticket.id}",
        f"Category: {ticket.category}",
        f"Priority: {ticket.priority}",
        f"Status: {ticket.status}",
        f"Assigned: {ticket.assigned_to}",
        f"Created: {ticket.created_at}",
        f"Updated: {ticket.updated_at}",
        "",
        PROJECT_HEADER_SEPARATOR,
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def _read_project_ticket(path: Path) -> Optional[ProjectTicket]:
    """Parse a Markdown ticket file, returning ``None`` when unreadable.

    The parser is deliberately forgiving: missing metadata falls back to
    sensible defaults so a half-edited file does not crash the project
    viewer or search.

    Args:
        path: The ticket file to read.

    Returns:
        A ProjectTicket, or ``None`` if the file cannot be read.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1

    title = path.stem
    if index < len(lines) and lines[index].lstrip().startswith("#"):
        heading = lines[index].lstrip().lstrip("#").strip()
        if heading:
            title = heading
        index += 1

    fields: Dict[str, str] = {}
    body_start = len(lines)
    while index < len(lines):
        line = lines[index]
        if line.strip() == PROJECT_HEADER_SEPARATOR:
            body_start = index + 1
            break
        if ":" in line:
            key, value = line.split(":", 1)
            key = key.strip().lower().replace(" ", "_")
            if key in {
                "id",
                "category",
                "priority",
                "status",
                "assigned",
                "assigned_to",
                "created",
                "created_at",
                "updated",
                "updated_at",
            }:
                fields[key] = value.strip()
        index += 1

    description = "\n".join(lines[body_start:]).strip("\n")
    created_at = (
        fields.get("created_at")
        or fields.get("created")
        or _now_iso()
    )
    updated_at = (
        fields.get("updated_at")
        or fields.get("updated")
        or created_at
    )

    return ProjectTicket(
        id=fields.get("id") or path.stem.rsplit("-", 1)[-1][:8],
        title=title,
        description=description,
        category=fields.get("category", "other"),
        priority=fields.get("priority", "medium"),
        status=fields.get("status", "open"),
        assigned_to=fields.get("assigned_to", fields.get("assigned", "")),
        created_at=created_at,
        updated_at=updated_at,
        path=path,
    )


def _project_ticket_filename(ticket: ProjectTicket) -> str:
    """Build a sortable, collision-resistant filename for a ticket.

    Args:
        ticket: The ticket whose creation time and ID seed the name.

    Returns:
        A filename such as ``20261203T084500Z-a1b2c3d4.md``.
    """
    try:
        created = datetime.fromisoformat(ticket.created_at)
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        stamp = created.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    except (TypeError, ValueError):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", ticket.id) or _generate_id()
    return f"{stamp}-{safe_id}{PROJECT_TICKET_SUFFIX}"


class ProjectStore:
    """Read and write projects stored as directories of Markdown tickets.

    Each project is a directory below ``root``.  Every ``.md`` file in a
    project directory is treated as one ticket/update, and files are
    ordered by their ``Created`` metadata (with filename as a fallback).

    Attributes:
        root: The directory that contains all project subdirectories.
    """

    DEFAULT_DIR = "projects"

    def __init__(self, root: Optional[str] = None) -> None:
        """Initialize the project store.

        Args:
            root: Optional path to the projects directory.  Defaults to
                ``projects`` in the current working directory.
        """
        self.root: Path = Path(root) if root else Path(self.DEFAULT_DIR)

    def list_projects(self) -> List[Project]:
        """Load and return every project directory.

        Returns:
            Projects sorted by slug.  Missing or non-directory roots yield
            an empty list.
        """
        if not self.root.is_dir():
            return []

        projects: List[Project] = []
        for entry in sorted(self.root.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            projects.append(self._load_project(entry))
        return projects

    def list_slugs(self) -> List[str]:
        """Return the names of all project directories.

        Returns:
            A sorted list of project slugs.
        """
        return [project.slug for project in self.list_projects()]

    def get_project(self, slug: str) -> Optional[Project]:
        """Load one project by directory name.

        Args:
            slug: The project directory name.

        Returns:
            The project, or ``None`` when it does not exist or the name is
            unsafe (for example ``../escape``).
        """
        if _validate_project_slug(slug) is not None:
            return None
        path = self.root / slug
        if not path.is_dir():
            return None
        return self._load_project(path)

    def project_exists(self, slug: str) -> bool:
        """Return whether a project directory already exists."""
        return (self.root / slug).is_dir()

    def unique_slug(self, base: str) -> str:
        """Return an unused variant of ``base``."""
        return _unique_project_slug(base, self.list_slugs())

    def create_project(self, slug: str, tickets: Optional[List[ProjectTicket]] = None) -> Project:
        """Create a new project directory.

        Args:
            slug: Validated, unique directory name.
            tickets: Optional initial tickets to write into the project.

        Returns:
            The newly created project.

        Raises:
            FileExistsError: If the directory already exists.
            ValueError: If ``slug`` is not a legal project directory name.
        """
        error = _validate_project_slug(slug)
        if error:
            raise ValueError(error)

        path = self.root / slug
        path.mkdir(parents=True, exist_ok=False)
        project = Project(slug=slug, path=path, tickets=list(tickets or []))
        for ticket in project.tickets:
            self.save_ticket(slug, ticket)
        return project

    def save_ticket(self, project_slug: str, ticket: ProjectTicket) -> Path:
        """Write a ticket to its project directory.

        Existing ticket paths are rewritten in place; new tickets get a
        timestamp-and-ID filename.

        Args:
            project_slug: The project that owns the ticket.
            ticket: The ticket to persist.

        Returns:
            The path that was written.

        Raises:
            ValueError: If the project does not exist.
        """
        project = self.get_project(project_slug)
        if project is None:
            raise ValueError(f"Project '{project_slug}' not found.")

        if ticket.path.is_file() and ticket.path.parent == project.path:
            path = ticket.path
        else:
            path = project.path / _project_ticket_filename(ticket)
            counter = 1
            while path.exists():
                path = project.path / (
                    f"{_project_ticket_filename(ticket)[:-len(PROJECT_TICKET_SUFFIX)]}"
                    f"-{counter}{PROJECT_TICKET_SUFFIX}"
                )
                counter += 1

        _atomic_write_text(path, _format_project_ticket(ticket))
        ticket.path = path
        return path

    def search(self, pattern: str) -> List[ProjectMatch]:
        """Search every file in every project with a regular expression.

        Matching is case-insensitive.  Each returned file includes up to
        two matching lines as snippets for display.

        Args:
            pattern: A Python regular expression.

        Returns:
            One ProjectMatch per matching file, sorted by project and file.

        Raises:
            re.error: If ``pattern`` is not a valid regular expression.
        """
        regex = re.compile(pattern, re.IGNORECASE)
        matches: List[ProjectMatch] = []

        for project in self.list_projects():
            files = sorted(
                (path for path in project.path.rglob("*") if path.is_file()),
                key=lambda path: str(path).lower(),
            )
            for path in files:
                if any(part.startswith(".") for part in path.relative_to(project.path).parts):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue

                snippets: List[str] = []
                for line_number, line in enumerate(text.splitlines(), 1):
                    if regex.search(line):
                        snippet = line.strip()
                        if len(snippet) > 160:
                            snippet = snippet[:157] + "..."
                        snippets.append(f"L{line_number}: {snippet}")
                        if len(snippets) >= 2:
                            break

                if snippets:
                    matches.append(
                        ProjectMatch(
                            project_slug=project.slug,
                            path=path,
                            filename=str(path.relative_to(project.path)),
                            snippets=snippets,
                        )
                    )

        return matches

    def _load_project(self, path: Path) -> Project:
        """Parse all Markdown ticket files in a project directory."""
        tickets: List[ProjectTicket] = []
        for ticket_path in sorted(path.glob(f"*{PROJECT_TICKET_SUFFIX}")):
            ticket = _read_project_ticket(ticket_path)
            if ticket is not None:
                tickets.append(ticket)

        tickets.sort(key=lambda ticket: (ticket.created_at, ticket.id))
        return Project(slug=path.name, path=path, tickets=tickets)


# ---------------------------------------------------------------------------
# Template & assignment-rule loading
# ---------------------------------------------------------------------------

_SCRIPT_DIR = Path(__file__).resolve().parent

TEMPLATES_FILE = _SCRIPT_DIR / "templates.json"
ASSIGNMENT_RULES_FILE = _SCRIPT_DIR / "assignment_rules.json"
NOTIFICATIONS_DIR = _SCRIPT_DIR / "notifications"

NOTIFICATION_SENDER = "helpdesk@collin-it.local"


def load_templates() -> Dict[str, dict]:
    """Load ticket templates from templates.json.

    Returns:
        A dict mapping template name to its field values.
        Returns an empty dict if the file is missing.
    """
    if not TEMPLATES_FILE.exists():
        return {}
    try:
        return json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Warning: could not load {TEMPLATES_FILE}: {exc}")
        return {}


def save_templates(templates: Dict[str, dict]) -> None:
    """Write the full templates dict back to templates.json.

    Args:
        templates: The complete template mapping to persist.

    Raises:
        SystemExit: If the file cannot be written.
    """
    payload = json.dumps(templates, indent=2, ensure_ascii=False) + "\n"
    try:
        TEMPLATES_FILE.write_text(payload, encoding="utf-8")
    except OSError as exc:
        print(f"Error: could not write {TEMPLATES_FILE}: {exc}")
        raise SystemExit(1)


def load_assignment_rules() -> Dict[str, str]:
    """Load category-to-assignee mappings from assignment_rules.json.

    Returns:
        A dict mapping category value to a default assignee string.
        Returns an empty dict if the file is missing.
    """
    if not ASSIGNMENT_RULES_FILE.exists():
        return {}
    try:
        return json.loads(ASSIGNMENT_RULES_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Warning: could not load {ASSIGNMENT_RULES_FILE}: {exc}")
        return {}


def _save_notification(ticket: Ticket, action: str, details: str = "") -> None:
    """Generate and save an email notification as a .eml file.

    Builds a MIME multipart email with an HTML body summarizing the
    ticket and the action that triggered the notification.  The file
    is saved to the ``notifications/`` directory.

    Args:
        ticket: The ticket the notification is about.
        action: A short action label (e.g. "created", "updated",
            "sla_breached").
        details: Optional extra detail text to include in the body.
    """
    NOTIFICATIONS_DIR.mkdir(exist_ok=True)

    recipient = ticket.assigned_to if ticket.assigned_to else "unassigned@collin-it.local"
    now = datetime.now(timezone.utc)
    ts_file = now.strftime("%Y%m%d-%H%M%S")
    subject = f"[Helpdesk] Ticket {ticket.id} — {action}"

    # Build HTML body
    sla = ticket.sla_status()
    sla_color = "#d63031" if sla == "breached" else "#e17055" if sla == "warning" else "#00b894"
    pri_color = "#d63031" if ticket.priority.value in ("critical", "high") else "#e17055" if ticket.priority.value == "medium" else "#636e72"

    html_body = f"""\
<html>
<body style="font-family: -apple-system, 'Segoe UI', sans-serif; color: #2d3436; max-width: 600px;">
  <div style="background: #2d3436; color: #fff; padding: 16px 20px; border-radius: 6px 6px 0 0;">
    <h2 style="margin: 0; font-size: 1.1rem;">Help Desk Notification</h2>
  </div>
  <div style="border: 1px solid #dfe6e9; border-top: none; padding: 20px; border-radius: 0 0 6px 6px;">
    <p style="margin-top: 0;"><strong>Action:</strong> {html_mod.escape(action)}</p>
    {f'<p>{html_mod.escape(details)}</p>' if details else ''}
    <table style="width: 100%; border-collapse: collapse; font-size: 0.9rem;">
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Ticket ID</strong></td><td style="padding: 6px 0; font-family: monospace;">{html_mod.escape(ticket.id)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Title</strong></td><td style="padding: 6px 0;">{html_mod.escape(ticket.title)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Category</strong></td><td style="padding: 6px 0;">{html_mod.escape(ticket.category.value)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Priority</strong></td><td style="padding: 6px 0; color: {pri_color}; font-weight: 600;">{html_mod.escape(ticket.priority.value)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Status</strong></td><td style="padding: 6px 0;">{html_mod.escape(ticket.status.value)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Assigned To</strong></td><td style="padding: 6px 0;">{html_mod.escape(ticket.assigned_to or '(unassigned)')}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>SLA Status</strong></td><td style="padding: 6px 0; color: {sla_color}; font-weight: 600;">{html_mod.escape(sla)}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Created</strong></td><td style="padding: 6px 0;">{html_mod.escape(_format_datetime(ticket.created_at))}</td></tr>
      <tr><td style="padding: 6px 0; color: #636e72;"><strong>Updated</strong></td><td style="padding: 6px 0;">{html_mod.escape(_format_datetime(ticket.updated_at))}</td></tr>
    </table>
    <p style="margin-bottom: 0; font-size: 0.8rem; color: #b2bec3;">
      This notification was generated by Help Desk Ticket Logger at {html_mod.escape(now.strftime('%Y-%m-%d %H:%M UTC'))}.
    </p>
  </div>
</body>
</html>"""

    msg = MIMEMultipart("alternative")
    msg["From"] = NOTIFICATION_SENDER
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Date"] = now.strftime("%a, %d %b %Y %H:%M:%S +0000")

    # Plain-text fallback
    plain = (
        f"Help Desk Notification\n"
        f"Action: {action}\n"
        f"{'Details: ' + details + chr(10) if details else ''}"
        f"Ticket: {ticket.id}\n"
        f"Title: {ticket.title}\n"
        f"Category: {ticket.category.value}\n"
        f"Priority: {ticket.priority.value}\n"
        f"Status: {ticket.status.value}\n"
        f"Assigned: {ticket.assigned_to or '(unassigned)'}\n"
        f"SLA: {ticket.sla_status()}\n"
        f"Created: {_format_datetime(ticket.created_at)}\n"
        f"Updated: {_format_datetime(ticket.updated_at)}\n"
    )

    msg.attach(MIMEText(plain, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    filename = f"ticket-{ticket.id}-{action}-{ts_file}.eml"
    filepath = NOTIFICATIONS_DIR / filename

    try:
        filepath.write_text(msg.as_string(), encoding="utf-8")
    except OSError:
        pass  # Best-effort — don't crash the command on notification failure


RECURRING_FILE = _SCRIPT_DIR / "recurring.json"


def load_recurring() -> List[dict]:
    """Load recurring ticket definitions from recurring.json.

    Returns:
        A list of recurring-definition dicts.  Returns an empty list
        if the file is missing.
    """
    if not RECURRING_FILE.exists():
        return []
    try:
        data = json.loads(RECURRING_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        return data
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Warning: could not load {RECURRING_FILE}: {exc}")
        return []


def save_recurring(definitions: List[dict]) -> None:
    """Write the full recurring definitions list to recurring.json.

    Args:
        definitions: The complete list of recurring definitions.

    Raises:
        SystemExit: If the file cannot be written.
    """
    payload = json.dumps(definitions, indent=2, ensure_ascii=False) + "\n"
    try:
        RECURRING_FILE.write_text(payload, encoding="utf-8")
    except OSError as exc:
        print(f"Error: could not write {RECURRING_FILE}: {exc}")
        raise SystemExit(1)


def _fill_template_description(template_desc: str) -> str:
    """Interactively fill in blanks (___) in a template description.

    Each ``___`` placeholder is replaced by user input.  The rest of
    the template text is kept as-is.

    Args:
        template_desc: The description string with ``___`` placeholders.

    Returns:
        The description with all blanks filled in.
    """
    parts = template_desc.split("___")
    if len(parts) <= 1:
        return template_desc

    # Extract the label before each blank (e.g. "Printer model: ")
    result_parts: List[str] = []
    for i, part in enumerate(parts):
        result_parts.append(part)
        if i < len(parts) - 1:
            # Derive a prompt label from the text just before the blank
            label = part.strip().rstrip(":").split("\n")[-1].strip()
            if not label:
                label = f"Field {i + 1}"
            value = _prompt_text(f"  {label}")
            result_parts.append(value)

    return "".join(result_parts)


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------

def _select_matches(typed: str, choices: List[str]) -> List[str]:
    """Return choices whose text starts with *typed* (case-insensitive)."""
    prefix = typed.strip().lower()
    if not prefix:
        return list(choices)
    return [choice for choice in choices if choice.lower().startswith(prefix)]


def _resolve_select(
    typed: str,
    choices: List[str],
    default: Optional[str] = None,
    allow_empty: bool = False,
) -> Tuple[Optional[str], List[str]]:
    """Resolve a typed prefix to a single choice.

    An exact value wins.  Otherwise the prefix must match exactly one
    choice.  A blank entry accepts *default* (or returns ``""`` when
    *allow_empty* is set).

    Args:
        typed: The characters entered so far.
        choices: The allowed values.
        default: Value accepted when the user presses Enter on a blank line.
        allow_empty: Whether a blank entry is a valid value.

    Returns:
        A ``(choice, matches)`` pair.  ``choice`` is ``None`` when the entry
        is blank without a default, matches nothing, or is ambiguous.
    """
    typed = typed.strip()
    if not typed:
        if default is not None:
            return default, [default]
        if allow_empty:
            return "", []
        return None, []

    lowered = typed.lower()
    exact = [choice for choice in choices if choice.lower() == lowered]
    if exact:
        return exact[0], exact

    matches = [
        choice for choice in choices if choice.lower().startswith(lowered)
    ]
    if len(matches) == 1:
        return matches[0], matches
    return None, matches


def _display_width(text: str) -> int:
    """Return the terminal column width of *text*.

    Combining marks take no columns and East-Asian wide/fullwidth
    characters take two.  ANSI escape sequences are not expected in the
    strings this helper is used with.
    """
    width = 0
    for char in text:
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _word_start(text: str, cursor: int) -> int:
    """Return the position at the start of the word before *cursor*."""
    index = cursor
    while index > 0 and not (
        text[index - 1].isalnum() or text[index - 1] == "_"
    ):
        index -= 1
    while index > 0 and (text[index - 1].isalnum() or text[index - 1] == "_"):
        index -= 1
    return index


def _word_end(text: str, cursor: int) -> int:
    """Return the position at the end of the word after *cursor*."""
    index = cursor
    while index < len(text) and not (
        text[index].isalnum() or text[index] == "_"
    ):
        index += 1
    while index < len(text) and (text[index].isalnum() or text[index] == "_"):
        index += 1
    return index


def _apply_line_edit(
    text: str,
    cursor: int,
    key: str,
    kill_buffer: str = "",
) -> Tuple[str, int, str, bool]:
    """Apply one readline-style editing key to a text buffer.

    Args:
        text: The current line text.
        cursor: Insertion point, from 0 through ``len(text)``.
        key: A key name returned by :func:`_tui_read_key`, or a printable
            character.
        kill_buffer: Text saved by the most recent kill command.

    Returns:
        A ``(text, cursor, kill_buffer, handled)`` tuple.  ``handled`` is
        ``False`` when the key is not an editing command.
    """
    cursor = max(0, min(cursor, len(text)))

    if key in ("left", "\x02"):
        return text, max(0, cursor - 1), kill_buffer, True
    if key in ("right", "\x06"):
        return text, min(len(text), cursor + 1), kill_buffer, True
    if key in ("home", "\x01"):
        return text, 0, kill_buffer, True
    if key in ("end", "\x05"):
        return text, len(text), kill_buffer, True

    if key in ("\x7f", "\x08", "backspace"):
        if cursor > 0:
            text = text[: cursor - 1] + text[cursor:]
            cursor -= 1
        return text, cursor, kill_buffer, True

    if key == "delete":
        if cursor < len(text):
            text = text[:cursor] + text[cursor + 1:]
        return text, cursor, kill_buffer, True

    if key == "\x04":  # Ctrl-D deletes at point; EOF is handled by callers.
        if cursor < len(text):
            text = text[:cursor] + text[cursor + 1:]
            return text, cursor, kill_buffer, True
        return text, cursor, kill_buffer, False

    if key == "\x0b":  # Ctrl-K kills to end of line.
        kill_buffer = text[cursor:]
        return text[:cursor], cursor, kill_buffer, True

    if key == "\x15":  # Ctrl-U kills to start of line.
        kill_buffer = text[:cursor]
        return text[cursor:], 0, kill_buffer, True

    if key == "\x17":  # Ctrl-W kills the previous word.
        start = _word_start(text, cursor)
        kill_buffer = text[start:cursor]
        return text[:start] + text[cursor:], start, kill_buffer, True

    if key == "\x19":  # Ctrl-Y yanks the last killed text.
        if kill_buffer:
            text = text[:cursor] + kill_buffer + text[cursor:]
            cursor += len(kill_buffer)
        return text, cursor, kill_buffer, True

    if key == "alt-b":
        return text, _word_start(text, cursor), kill_buffer, True

    if key == "alt-f":
        return text, _word_end(text, cursor), kill_buffer, True

    if key == "\x14":  # Ctrl-T transposes the characters around point.
        if len(text) >= 2 and cursor > 0:
            index = len(text) - 2 if cursor >= len(text) else cursor - 1
            text = (
                text[:index]
                + text[index + 1]
                + text[index]
                + text[index + 2:]
            )
            cursor = min(len(text), index + 2)
        return text, cursor, kill_buffer, True

    if len(key) == 1 and key.isprintable():
        text = text[:cursor] + key + text[cursor:]
        return text, cursor + 1, kill_buffer, True

    return text, cursor, kill_buffer, False


def _render_select_choice(
    choice: str,
    typed: str,
    annotation: Optional[str] = None,
) -> str:
    """Render one choice with the typed prefix highlighted."""
    length = len(typed.strip())
    if length and color.enabled:
        text = color.reverse(choice[:length]) + choice[length:]
    else:
        text = choice
    if annotation:
        text = f"{text}  {color.dim(annotation)}"
    return text


def _select_prompt_prefix(
    prompt_text: str,
    choices: List[str],
    inline_choices: bool,
    default: Optional[str],
    allow_empty: bool,
) -> str:
    """Return the fixed text shown before the typed selection input."""
    inline = f" [{', '.join(choices)}]" if inline_choices else ""
    hint = ""
    if default is not None:
        hint = f" (Enter keeps {default})"
    elif allow_empty:
        hint = " (Enter skips)"
    return f"{prompt_text}{inline}{hint}: "


def _select_block(
    prompt_text: str,
    typed: str,
    choices: List[str],
    annotations: Optional[Dict[str, str]],
    inline_choices: bool,
    width: int,
    default: Optional[str] = None,
    allow_empty: bool = False,
) -> List[str]:
    """Build the redrawable lines for an interactive selection prompt."""
    prefix = _select_prompt_prefix(
        prompt_text, choices, inline_choices, default, allow_empty
    )
    lines = [f"{prefix}{typed}"]

    if not typed.strip() and inline_choices and not annotations:
        return lines

    matches = _select_matches(typed, choices)
    if not matches:
        lines.append(color.dim("    (no matches)"))
        return lines

    limit = 10
    for choice in matches[:limit]:
        annotation = annotations.get(choice) if annotations else None
        if annotation:
            room = max(0, width - len(choice) - 10)
            annotation = _truncate(annotation, room) if room else ""
        lines.append("    " + _render_select_choice(choice, typed, annotation or None))
    if len(matches) > limit:
        lines.append(color.dim(f"    … {len(matches) - limit} more"))
    return lines


def _erase_select_block(count: int) -> None:
    """Move up and clear *count* lines previously drawn for a prompt."""
    if count <= 0:
        return
    sys.stdout.write(f"\033[{count}A")
    for _ in range(count):
        sys.stdout.write("\r\033[2K\033[1B")
    sys.stdout.write(f"\033[{count}A\r")
    sys.stdout.flush()


def _place_select_cursor(
    prefix: str, typed: str, cursor: int, drawn: int
) -> None:
    """Move the terminal cursor to *cursor* within the prompt's first line."""
    if drawn <= 0:
        return
    column = _display_width(prefix) + _display_width(typed[:cursor])
    sys.stdout.write(f"\033[{drawn}A\r")
    if column:
        sys.stdout.write(f"\033[{column}C")
    sys.stdout.flush()


def _select_cursor_to_bottom(drawn: int) -> None:
    """Move from the prompt's first line back below the drawn block."""
    if drawn > 0:
        sys.stdout.write(f"\033[{drawn}B\r")
        sys.stdout.flush()


def _prompt_select_line(
    prompt_text: str,
    choices: List[str],
    default: Optional[str],
    allow_empty: bool,
    annotations: Optional[Dict[str, str]],
) -> str:
    """Line-oriented fallback used when live key input is unavailable."""
    choices_str = ", ".join(choices)
    lowered = [choice.lower() for choice in choices]
    default_value = default.lower() if default else None
    hint = (
        f" (Enter keeps {default_value})"
        if default_value in lowered
        else ""
    )
    while True:
        typed = input(f"{prompt_text} [{choices_str}]{hint}: ").strip()
        choice, matches = _resolve_select(typed, choices, default, allow_empty)
        if choice is not None:
            return choice
        if not matches:
            print(f"  Invalid choice. Please enter one of: {choices_str}")
        else:
            shown = ", ".join(matches[:8])
            more = f" (+{len(matches) - 8} more)" if len(matches) > 8 else ""
            print(f"  Ambiguous prefix '{typed}'. Matches: {shown}{more}")


def _prompt_select(
    prompt_text: str,
    choices: List[str],
    *,
    default: Optional[str] = None,
    allow_empty: bool = False,
    annotations: Optional[Dict[str, str]] = None,
) -> str:
    """Prompt the user to pick from a list by shortest unique prefix.

    On a terminal, keystrokes are read live and the matching choices are
    redrawn with the typed prefix highlighted.  The typed prefix supports
    readline-style cursor movement and editing.  The user presses Enter to
    accept once the prefix identifies a single choice.  Otherwise the entry
    is read a line at a time.

    Args:
        prompt_text: The label shown before the options.
        choices: The allowed values.
        default: Value accepted when the user presses Enter with no input.
        allow_empty: Whether a blank entry is a valid value.
        annotations: Optional extra text shown beside each choice.

    Returns:
        The selected choice (or ``""`` when *allow_empty* applies).

    Raises:
        EOFError: When the user cancels or reaches end-of-file.
    """
    if not choices:
        return "" if allow_empty else default or ""

    choices = [str(choice) for choice in choices]
    if default is not None and default not in choices:
        default = None
    inline_choices = (
        not annotations
        and len(choices) <= 8
        and sum(len(choice) for choice in choices) + 2 * len(choices) <= 60
    )

    if termios is None or tty is None or not sys.stdin.isatty():
        return _prompt_select_line(
            prompt_text, choices, default, allow_empty, annotations
        )

    typed = ""
    cursor = 0
    kill_buffer = ""
    drawn = 0
    while True:
        width = max(20, shutil.get_terminal_size().columns)
        lines = _select_block(
            prompt_text,
            typed,
            choices,
            annotations,
            inline_choices,
            width,
            default,
            allow_empty,
        )
        prefix = _select_prompt_prefix(
            prompt_text, choices, inline_choices, default, allow_empty
        )
        _erase_select_block(drawn)
        for line in lines:
            sys.stdout.write(line + "\n")
        sys.stdout.flush()
        drawn = len(lines)
        _place_select_cursor(prefix, typed, cursor, drawn)

        try:
            key = _tui_read_key()
        except KeyboardInterrupt:
            _select_cursor_to_bottom(drawn)
            _erase_select_block(drawn)
            raise
        _select_cursor_to_bottom(drawn)
        if key in ("eof", "esc"):
            _erase_select_block(drawn)
            raise EOFError
        if key == "enter":
            choice, _matches = _resolve_select(
                typed, choices, default, allow_empty
            )
            if choice is not None:
                _erase_select_block(drawn)
                sys.stdout.write(f"{prompt_text}: {choice}\n")
                sys.stdout.flush()
                return choice
            sys.stdout.write("\a")
            sys.stdout.flush()
            continue
        if key == "\x04" and not typed:
            _erase_select_block(drawn)
            raise EOFError
        typed, cursor, kill_buffer, _handled = _apply_line_edit(
            typed, cursor, key, kill_buffer
        )


def _prompt_choice(
    prompt_text: str, choices: List[str], default: Optional[str] = None
) -> str:
    """Prompt the user to pick from a list of valid choices.

    Accepts the shortest unique prefix of a choice (for example ``l`` for
    ``low`` when no other choice starts with ``l``).  Re-prompts until the
    entry identifies a single valid value.  When ``default`` is supplied,
    pressing Enter without typing accepts it.

    Args:
        prompt_text: The label shown before the options.
        choices: The allowed values.
        default: Optional value returned when the user presses Enter.

    Returns:
        The validated user choice.
    """
    return _prompt_select(prompt_text, choices, default=default)


def _prompt_text(prompt_text: str) -> str:
    """Prompt the user for a non-empty string.

    Re-prompts until the user provides at least one non-whitespace
    character.

    Args:
        prompt_text: The label displayed to the user.

    Returns:
        The trimmed user input.
    """
    while True:
        value = input(f"{prompt_text}: ").strip()
        if value:
            return value
        print("  This field cannot be empty.")


def _prompt_multiline(prompt_text: str) -> str:
    """Prompt for a multi-line document body.

    The user finishes by entering a line containing only a period, which
    keeps full ticket descriptions editable from a plain terminal.

    Args:
        prompt_text: The label displayed before the input block.

    Returns:
        The entered text with surrounding blank lines removed.
    """
    print(f"{prompt_text} (finish with a line containing only '.'):")
    lines: List[str] = []
    while True:
        try:
            line = input("  | ")
        except EOFError:
            if lines:
                break
            raise
        if line.strip() == ".":
            break
        lines.append(line)

    return "\n".join(lines).strip("\n") or "(no description)"


def _prompt_optional_multiline(prompt_text: str) -> Optional[str]:
    """Prompt for a replacement multi-line body.

    The user finishes by entering a line containing only a period.  Entering
    that line immediately (with no body lines) keeps the existing value.

    Args:
        prompt_text: The label displayed before the input block.

    Returns:
        The entered text, or ``None`` when the user chose to keep the
        current description.
    """
    print(
        f"{prompt_text} (finish with a line containing only '.', "
        "or enter '.' alone to keep current):"
    )
    lines: List[str] = []
    while True:
        try:
            line = input("  | ")
        except EOFError:
            if lines:
                break
            raise
        if line.strip() == ".":
            break
        lines.append(line)

    text = "\n".join(lines).strip("\n")
    return text if text.strip() else None


def _format_datetime(iso_string: str) -> str:
    """Convert an ISO 8601 string to a short human-readable form.

    Args:
        iso_string: An ISO 8601 datetime string.

    Returns:
        A formatted date string like '2026-04-13 14:30 UTC'.
    """
    try:
        dt = datetime.fromisoformat(iso_string)
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return iso_string


def _truncate(text: str, width: int) -> str:
    """Truncate text to a given width, adding ellipsis if needed.

    Args:
        text: The string to truncate.
        width: Maximum allowed character width.

    Returns:
        The original or truncated string.
    """
    if len(text) <= width:
        return text
    return text[: width - 3] + "..."


# ---------------------------------------------------------------------------
# Shared table display
# ---------------------------------------------------------------------------

def _print_ticket_table(tickets: List[Ticket], *, label: str = "Total") -> None:
    """Print a list of tickets as a formatted table.

    Shared by the ``list`` and ``search`` commands so the output format
    stays consistent.  Priority and status columns are colorized.

    Args:
        tickets: The tickets to display.
        label: The noun used in the summary line (e.g. "Total", "Match").
    """
    id_w, title_w, cat_w, pri_w, stat_w, date_w = 10, 30, 14, 10, 13, 18

    header = (
        f"{color.bold('ID'):<{id_w}} "
        f"{color.bold('TITLE'):<{title_w}} "
        f"{color.bold('CATEGORY'):<{cat_w}} "
        f"{color.bold('PRIORITY'):<{pri_w}} "
        f"{color.bold('STATUS'):<{stat_w}} "
        f"{color.bold('CREATED'):<{date_w}}"
    ) if color.enabled else (
        f"{'ID':<{id_w}} "
        f"{'TITLE':<{title_w}} "
        f"{'CATEGORY':<{cat_w}} "
        f"{'PRIORITY':<{pri_w}} "
        f"{'STATUS':<{stat_w}} "
        f"{'CREATED':<{date_w}}"
    )
    # Separator width based on raw (uncolored) column widths
    raw_width = id_w + 1 + title_w + 1 + cat_w + 1 + pri_w + 1 + stat_w + 1 + date_w
    separator = "-" * raw_width

    print(separator)
    print(header)
    print(separator)

    for t in tickets:
        pri_colored = _pad_colored(
            _color_priority(t.priority.value), t.priority.value, pri_w
        )
        stat_colored = _pad_colored(
            _color_status(t.status.value), t.status.value, stat_w
        )
        row = (
            f"{t.id:<{id_w}} "
            f"{_truncate(t.title, title_w):<{title_w}} "
            f"{t.category.value:<{cat_w}} "
            f"{pri_colored} "
            f"{stat_colored} "
            f"{_format_datetime(t.created_at):<{date_w}}"
        )
        print(row)

    print(separator)
    print(f"{label}: {len(tickets)} ticket(s)")


# ---------------------------------------------------------------------------
# CLI command handlers
# ---------------------------------------------------------------------------

def cmd_create(args: argparse.Namespace) -> None:
    """Interactively create a new ticket and save it.

    Supports ``--template <name>`` to pre-fill category, priority, and
    description from a template.  Supports ``--assign <name>`` to
    override auto-assignment.  Without ``--assign``, the ticket is
    auto-assigned based on category using assignment_rules.json.

    Args:
        args: Parsed CLI arguments (contains ``file``, ``template``,
            and ``assign``).
    """
    store = TicketStore(args.file)
    template: Optional[dict] = None

    # --- Resolve template if provided ---
    if args.template:
        templates = load_templates()
        if args.template not in templates:
            print(f"Error: unknown template '{args.template}'.")
            names = ", ".join(sorted(templates)) if templates else "(none)"
            print(f"  Available templates: {names}")
            raise SystemExit(1)
        template = templates[args.template]
        print(f"=== Create Ticket from '{args.template}' template ===\n")
    else:
        print("=== Create a New Ticket ===\n")

    # --- Title (always asked) ---
    title = _prompt_text("Title")

    # --- Description ---
    if template:
        print(f"\n  Template description: {template['description']}")
        print("  Fill in the blanks below:\n")
        description = _fill_template_description(template["description"])
    else:
        description = _prompt_text("Description")

    # --- Category ---
    if template:
        category = template["category"]
        print(f"\n  Category (from template): {category}")
    else:
        category = _prompt_choice("Category", [c.value for c in Category])

    # --- Priority ---
    if template:
        priority = template["priority"]
        print(f"  Priority (from template): {priority}")
    else:
        priority = _prompt_choice("Priority", [p.value for p in Priority])

    # --- Assignment ---
    if args.assign:
        assigned_to = args.assign
    else:
        rules = load_assignment_rules()
        assigned_to = rules.get(category, "")

    ticket = Ticket(
        title=title,
        description=description,
        category=Category(category),
        priority=Priority(priority),
        assigned_to=assigned_to,
    )
    ticket.log_event("created", new_value=f"{title} [{category}/{priority}]")
    if assigned_to:
        ticket.log_event("assigned", new_value=assigned_to)

    tickets = store.load()
    tickets.append(ticket)
    store.save(tickets)
    _save_notification(ticket, "created", f"New ticket: {ticket.title}")

    print(f"\n{color.green('Ticket created successfully.')}")
    print(f"  ID:       {ticket.id}")
    print(f"  Title:    {ticket.title}")
    print(f"  Assigned: {ticket.assigned_to or '(unassigned)'}")
    print(f"  Status:   {_color_status(ticket.status.value)}")
    print(f"  Created:  {_format_datetime(ticket.created_at)}")


def _prompt_project_slug(project_store: ProjectStore, description: str) -> str:
    """Derive a project slug and let the user edit it.

    The generated slug is shown as the default value.  User edits are
    validated for character set, length, and uniqueness before being
    accepted.

    Args:
        project_store: Store used to test uniqueness.
        description: Brief description used to generate the default slug.

    Returns:
        A validated, unused project directory name.
    """
    default = project_store.unique_slug(_slugify_project_name(description))
    while True:
        entered = input(f"  Project directory [{default}]: ").strip()
        slug = entered or default

        error = _validate_project_slug(slug)
        if error:
            print(f"  {error}")
            continue
        if project_store.project_exists(slug):
            print(f"  A project named '{slug}' already exists. Choose another name.")
            continue
        return slug


def _project_ticket_defaults(project: Optional[Project]) -> Optional[Tuple[str, str]]:
    """Return the opening ticket's category and priority, when valid.

    Subtickets inherit these values by default so routine updates do not
    have to answer category/priority prompts.  The opening ticket is the
    project's anchor (the same ticket used for :attr:`Project.title`).

    Args:
        project: The project to inspect, or ``None``.

    Returns:
        A ``(category, priority)`` pair, or ``None`` when the project has
        no opening ticket or its values are not valid choices.
    """
    if project is None or not project.tickets:
        return None
    opening = project.tickets[0]
    category = opening.category.strip().lower()
    priority = opening.priority.strip().lower()
    if category in {c.value for c in Category} and priority in {
        p.value for p in Priority
    }:
        return category, priority
    return None


def _prompt_project_ticket(
    description_hint: str = "",
    default_category: Optional[str] = None,
    default_priority: Optional[str] = None,
    choose_category_priority: bool = True,
    inherit_note: bool = True,
    initial_description: Optional[str] = None,
) -> ProjectTicket:
    """Prompt for the fields of a new ticket inside a project.

    Args:
        description_hint: Optional hint used as the title default.
        default_category: Category to offer (or inherit).
        default_priority: Priority to offer (or inherit).
        choose_category_priority: When ``True``, prompt for category and
            priority with the defaults pre-selected on Enter.  When
            ``False``, skip both prompts and use the defaults silently.
        inherit_note: When ``True``, label silently applied defaults as
            inherited from the project.  Set ``False`` when the caller
            supplied explicit overrides.
        initial_description: When supplied, the description is captured as
            a new document seeded with this text.  On a terminal this opens
            the user's editor; otherwise the line-oriented prompt is used.

    Returns:
        An unsaved ProjectTicket.
    """
    hint = f" [{description_hint}]" if description_hint else ""
    while True:
        title = input(f"  Ticket title{hint}: ").strip() or description_hint
        if title:
            break
        print("  This field cannot be empty.")

    if initial_description is None:
        description = _prompt_multiline("  Ticket description")
    else:
        description = _prompt_new_description(initial_description)

    categories = [c.value for c in Category]
    priorities = [p.value for p in Priority]
    if default_category not in categories:
        default_category = None
    if default_priority not in priorities:
        default_priority = None

    if not choose_category_priority and default_category and default_priority:
        category = default_category
        priority = default_priority
        note = f" {_DIM}(inherited from project){_RESET}" if inherit_note else ""
        print(f"  Category: {category}{note}")
        print(f"  Priority: {priority}{note}")
    else:
        category = _prompt_choice(
            "  Category", categories, default=default_category
        )
        priority = _prompt_choice(
            "  Priority", priorities, default=default_priority
        )

    rules = load_assignment_rules()
    assigned_to = rules.get(category, "")
    now = _now_iso()
    return ProjectTicket(
        id=_generate_id(),
        title=title,
        description=description,
        category=category,
        priority=priority,
        status=Status.OPEN.value,
        assigned_to=assigned_to,
        created_at=now,
        updated_at=now,
    )


def _create_project_interactive(project_store: ProjectStore) -> Optional[Project]:
    """Prompt for a brief description, slug, and opening ticket.

    Args:
        project_store: Store to create the project in.

    Returns:
        The newly created project, or ``None`` if input ended early.
    """
    print(f"\n  {color.bold('=== New Project ===')}\n")
    try:
        description = _prompt_text("  Brief project description")
        slug = _prompt_project_slug(project_store, description)
        print(f"\n  Creating project directory: {slug}\n")
        ticket = _prompt_project_ticket(
            description_hint=description,
            initial_description=description,
        )
    except EOFError:
        return None

    project = project_store.create_project(slug)
    project_store.save_ticket(slug, ticket)
    project = project_store.get_project(slug) or project
    return project


def _print_project_table(projects: List[Project]) -> None:
    """Print a compact table of projects to stdout."""
    if not projects:
        print("No projects found. Create one with: python helpdesk.py project create")
        return

    slug_w, count_w, updated_w, title_w = 30, 8, 20, 40
    header = (
        f"{'PROJECT':<{slug_w}} "
        f"{'TICKETS':>{count_w}} "
        f"{'UPDATED':<{updated_w}} "
        f"{'TITLE':<{title_w}}"
    )
    separator = "-" * len(header)
    print(separator)
    print(color.bold(header) if color.enabled else header)
    print(separator)
    for project in projects:
        print(
            f"{_truncate(project.slug, slug_w):<{slug_w}} "
            f"{len(project.tickets):>{count_w}} "
            f"{_format_datetime(project.updated_at):<{updated_w}} "
            f"{_truncate(project.title, title_w):<{title_w}}"
        )
    print(separator)
    print(f"Total: {len(projects)} project(s)")


def _print_project_tickets(project: Project) -> None:
    """Print all tickets in a project as a collated document."""
    if not project.tickets:
        print(f"Project '{project.slug}' has no ticket files.")
        return

    total = len(project.tickets)
    for index, ticket in enumerate(project.tickets, 1):
        if index > 1:
            print()
        print("=" * 72)
        print(f"  Ticket {index}/{total}  ·  {_format_datetime(ticket.created_at)}")
        print(f"  {color.bold(ticket.title)}")
        print("=" * 72)
        print(f"  ID:       {ticket.id}")
        print(f"  Category: {ticket.category}")
        print(f"  Priority: {_color_priority(ticket.priority)}")
        print(f"  Status:   {_color_status(ticket.status)}")
        print(f"  Assigned: {ticket.assigned_to or '(unassigned)'}")
        print(f"  SLA:      {_color_sla(ticket.sla_status())}")
        print(f"  File:     {ticket.path.name}")
        print()
        print(ticket.description or "(no description)")
        print()


def _print_project_matches(matches: List[ProjectMatch]) -> None:
    """Print regex search results for projects."""
    if not matches:
        print("No project files matched.")
        return

    current_project = ""
    for match in matches:
        if match.project_slug != current_project:
            current_project = match.project_slug
            print(f"\n{color.bold(current_project)}")
        print(f"  {match.filename}")
        for snippet in match.snippets:
            print(f"    {snippet}")
    print(f"\n{len(matches)} matching file(s).")


def cmd_project(args: argparse.Namespace) -> None:
    """Manage directory-based projects from the command line.

    Args:
        args: Parsed CLI arguments containing ``projects`` and the
            ``project_command`` action.
    """
    project_store = ProjectStore(args.projects)
    action = args.project_command or "list"

    if action == "list":
        _print_project_table(project_store.list_projects())
        return

    if action == "create":
        project = _create_project_interactive(project_store)
        if project is None:
            print(color.yellow("Project creation cancelled."))
            return
        print(f"\n{color.green('Project created successfully.')}")
        print(f"  Directory: {project.path}")
        print(f"  Tickets:   {len(project.tickets)}")
        return

    if action == "view":
        project = project_store.get_project(args.slug)
        if project is None:
            print(f"Error: no project found named '{args.slug}'.")
            raise SystemExit(1)
        _print_project_tickets(project)
        return

    if action == "search":
        try:
            matches = project_store.search(args.pattern)
        except re.error as exc:
            print(f"Error: invalid regular expression: {exc}")
            raise SystemExit(1)
        _print_project_matches(matches)
        return

    if action == "add":
        project = project_store.get_project(args.slug)
        if project is None:
            print(f"Error: no project found named '{args.slug}'.")
            raise SystemExit(1)
        print(f"\n{color.bold('=== New Ticket in ' + project.slug + ' ===')}\n")

        inherited = _project_ticket_defaults(project)
        inherited_category, inherited_priority = inherited or (None, None)
        overridden = bool(args.category or args.priority)
        category = args.category or inherited_category
        priority = args.priority or inherited_priority
        try:
            ticket = _prompt_project_ticket(
                default_category=category,
                default_priority=priority,
                choose_category_priority=not (category and priority),
                inherit_note=not overridden,
            )
        except EOFError:
            print(color.yellow("Ticket creation cancelled."))
            return
        path = project_store.save_ticket(project.slug, ticket)
        print(f"\n{color.green('Ticket created successfully.')}")
        print(f"  File:  {path}")
        print(f"  Title: {ticket.title}")
        return

    print(f"Error: unknown project action '{action}'.")
    raise SystemExit(1)


def cmd_list(args: argparse.Namespace) -> None:
    """Display all tickets in a formatted table.

    Shows ID, title, category, priority, status, and created date.
    Prints a friendly message when no tickets exist yet.

    Args:
        args: Parsed CLI arguments (contains ``file`` for store path).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    if not tickets:
        print("No tickets found. Create one with: python helpdesk.py create")
        return

    _print_ticket_table(tickets)


def cmd_view(args: argparse.Namespace) -> None:
    """Display the full details of a single ticket.

    Args:
        args: Parsed CLI arguments (contains ``id`` and ``file``).
    """
    store = TicketStore(args.file)
    ticket = store.find_by_id(args.id)

    if ticket is None:
        print(f"Error: no ticket found with ID '{args.id}'.")
        raise SystemExit(1)

    sla = ticket.sla_status()

    print(f"{'='*40}")
    print(f"  Ticket:      {color.bold(ticket.id)}")
    print(f"{'='*40}")
    print(f"  Title:       {ticket.title}")
    print(f"  Description: {ticket.description}")
    print(f"  Category:    {ticket.category.value}")
    print(f"  Priority:    {_color_priority(ticket.priority.value)}")
    print(f"  Status:      {_color_status(ticket.status.value)}")
    print(f"  Assigned to: {ticket.assigned_to or '(unassigned)'}")
    print(f"  SLA:         {_color_sla(sla)}")
    print(f"  Created:     {_format_datetime(ticket.created_at)}")
    print(f"  Updated:     {_format_datetime(ticket.updated_at)}")

    if ticket.history:
        print(f"{'='*40}")
        print(f"  {color.bold('History:')}")
        for entry in ticket.history:
            ts = _format_datetime(entry["timestamp"])
            action = entry["action"]
            old = entry.get("old_value")
            new = entry.get("new_value")
            if old:
                detail = f"{old} -> {new}"
            elif new:
                detail = new
            else:
                detail = ""
            print(f"    {ts}  {action}: {detail}")

    print(f"{'='*40}")


def cmd_update(args: argparse.Namespace) -> None:
    """Update a ticket's status, priority, category, or description.

    Presents the current values and prompts the user to enter new ones.
    Pressing Enter without typing keeps the existing value.  The
    description opens in your editor pre-populated with the current text;
    without an editor, enter a line containing only ``.`` to finish (or
    enter it immediately to keep the current text).  The ``updated_at``
    timestamp is refreshed on any change.

    Args:
        args: Parsed CLI arguments (contains ``id`` and ``file``).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    target: Optional[Ticket] = None
    for ticket in tickets:
        if ticket.id == args.id:
            target = ticket
            break

    if target is None:
        print(f"Error: no ticket found with ID '{args.id}'.")
        raise SystemExit(1)

    print(f"=== Update Ticket {target.id} ===")
    print(f"  Current title:    {target.title}")
    print(f"  Current status:   {target.status.value}")
    print(f"  Current priority: {target.priority.value}")
    print(f"  Current category: {target.category.value}")
    print()
    print("Press Enter to keep the current value.\n")

    changed = False

    # --- Status ---
    new_status = _prompt_select(
        "New status",
        [s.value for s in Status],
        default=target.status.value,
    )
    if new_status != target.status.value:
        old = target.status.value
        target.status = Status(new_status)
        target.log_event("status_changed", old_value=old, new_value=new_status)
        changed = True

    # --- Priority ---
    new_priority = _prompt_select(
        "New priority",
        [p.value for p in Priority],
        default=target.priority.value,
    )
    if new_priority != target.priority.value:
        old = target.priority.value
        target.priority = Priority(new_priority)
        target.log_event("priority_changed", old_value=old, new_value=new_priority)
        changed = True

    # --- Category ---
    new_category = _prompt_select(
        "New category",
        [c.value for c in Category],
        default=target.category.value,
    )
    if new_category != target.category.value:
        old = target.category.value
        target.category = Category(new_category)
        target.log_event("category_changed", old_value=old, new_value=new_category)
        changed = True

    # --- Description ---
    try:
        new_description = _prompt_description_update(
            target.description, "New description"
        )
    except EOFError:
        new_description = None
    if new_description is not None and new_description != target.description:
        old = target.description
        target.description = new_description
        target.log_event("description_changed", old_value=old, new_value=new_description)
        changed = True

    if changed:
        target.updated_at = _now_iso()
        store.save(tickets)
        _save_notification(target, "updated", "Ticket fields changed.")
        print(f"\n{color.green('Ticket ' + target.id + ' updated successfully.')}")
    else:
        print(f"\n{color.yellow('No changes made.')}")


def cmd_search(args: argparse.Namespace) -> None:
    """Search tickets with optional filters (AND-combined).

    Supported filters: --category, --priority, --status, --keyword.
    The keyword flag does a case-insensitive substring match against
    both the title and description fields.

    Args:
        args: Parsed CLI arguments with optional filter values.
    """
    store = TicketStore(args.file)
    tickets = store.load()

    if not tickets:
        print("No tickets found. Create one with: python helpdesk.py create")
        return

    results = tickets

    if args.category:
        results = [t for t in results if t.category.value == args.category]

    if args.priority:
        results = [t for t in results if t.priority.value == args.priority]

    if args.status:
        results = [t for t in results if t.status.value == args.status]

    if args.keyword:
        kw = args.keyword.lower()
        results = [
            t for t in results
            if kw in t.title.lower() or kw in t.description.lower()
        ]

    if args.assigned_to:
        at = args.assigned_to.lower()
        results = [t for t in results if at in t.assigned_to.lower()]

    if not results:
        print("No tickets matched the given filters.")
        return

    _print_ticket_table(results, label="Matched")


def _get_resolution_time(ticket: Ticket) -> Optional[timedelta]:
    """Calculate the resolution time for a closed/resolved ticket.

    Looks for the most recent ``status_changed`` history entry whose
    ``new_value`` is ``"closed"`` or ``"resolved"`` and computes the
    delta from ``created_at`` to that timestamp.

    Args:
        ticket: The ticket to inspect.

    Returns:
        A timedelta if a closing event exists, otherwise None.
    """
    closed_ts: Optional[str] = None
    for entry in ticket.history:
        if (
            entry.get("action") == "status_changed"
            and entry.get("new_value") in ("closed", "resolved")
        ):
            closed_ts = entry["timestamp"]

    if closed_ts is None:
        return None

    created = datetime.fromisoformat(ticket.created_at)
    closed = datetime.fromisoformat(closed_ts)
    return closed - created


def _format_delta(td: timedelta) -> str:
    """Format a timedelta as a human-readable string.

    Args:
        td: The time delta to format.

    Returns:
        A string like ``"2d 5h 30m"`` or ``"45m"``.
    """
    total_seconds = int(td.total_seconds())
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60

    parts: List[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _was_resolved_within_sla(ticket: Ticket) -> bool:
    """Check whether a resolved/closed ticket met its SLA threshold.

    Args:
        ticket: A ticket with status resolved or closed.

    Returns:
        True if the resolution time is within the SLA threshold.
    """
    res_time = _get_resolution_time(ticket)
    if res_time is None:
        return False
    threshold_hours = SLA_THRESHOLDS.get(ticket.priority.value, 72)
    return res_time <= timedelta(hours=threshold_hours)


def cmd_report(args: argparse.Namespace) -> None:
    """Print a summary report and generate a markdown report file.

    Includes total count, breakdown by status / category / priority,
    average resolution time, SLA compliance, longest-open tickets,
    and overdue tickets.  Saves a ``report_YYYY-MM-DD.md`` file.

    Args:
        args: Parsed CLI arguments (contains ``file`` for store path).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    if not tickets:
        print("No tickets found. Create one with: python helpdesk.py create")
        return

    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")

    # ---- Bucket tickets ----
    status_counts: Counter[str] = Counter(t.status.value for t in tickets)
    category_counts: Counter[str] = Counter(t.category.value for t in tickets)
    priority_counts: Counter[str] = Counter(t.priority.value for t in tickets)

    resolved_tickets = [
        t for t in tickets
        if t.status in (Status.RESOLVED, Status.CLOSED)
    ]
    active_tickets = [
        t for t in tickets
        if t.status in (Status.OPEN, Status.IN_PROGRESS)
    ]

    # ---- Average resolution time ----
    res_times: List[timedelta] = []
    for t in resolved_tickets:
        rt = _get_resolution_time(t)
        if rt is not None:
            res_times.append(rt)

    avg_res: Optional[timedelta] = None
    if res_times:
        avg_res = sum(res_times, timedelta()) / len(res_times)

    # ---- SLA compliance ----
    sla_met = sum(1 for t in resolved_tickets if _was_resolved_within_sla(t))
    sla_pct = (sla_met / len(resolved_tickets) * 100) if resolved_tickets else 0.0

    # ---- Longest open tickets ----
    longest_open = sorted(active_tickets, key=lambda t: t.created_at)[:5]

    # ---- Overdue tickets ----
    overdue = [t for t in active_tickets if t.sla_status() == "breached"]

    # ---- Resolution time by category ----
    cat_res: Dict[str, List[timedelta]] = {c.value: [] for c in Category}
    for t in resolved_tickets:
        rt = _get_resolution_time(t)
        if rt is not None:
            cat_res[t.category.value].append(rt)

    # ---- Resolution time by priority ----
    pri_res: Dict[str, List[timedelta]] = {p.value: [] for p in Priority}
    for t in resolved_tickets:
        rt = _get_resolution_time(t)
        if rt is not None:
            pri_res[t.priority.value].append(rt)

    # ==================================================================
    # Terminal output
    # ==================================================================
    width = 58
    divider = "=" * width

    print(divider)
    print(f"  {color.bold('HELP DESK SUMMARY REPORT')}  ({today})")
    print(divider)
    print(f"  Total tickets: {color.bold(str(len(tickets)))}")
    print()

    print(f"  {color.bold('Tickets by Status:')}")
    for status in Status:
        count = status_counts.get(status.value, 0)
        bar = "#" * count
        label = _pad_colored(
            _color_status(status.value), status.value, 13
        )
        print(f"    {label} {count:>4}  {bar}")
    print()

    avg_str = _format_delta(avg_res) if avg_res else "N/A"
    print(f"  {color.bold('Avg resolution time:')} {avg_str}")
    print(f"  {color.bold('SLA compliance:')}      {sla_pct:.0f}% ({sla_met}/{len(resolved_tickets)})")
    print()

    print(f"  {color.bold('Tickets by Category:')}")
    for cat in Category:
        count = category_counts.get(cat.value, 0)
        bar = "#" * count
        print(f"    {cat.value:<14} {count:>4}  {bar}")
    print()

    print(f"  {color.bold('Tickets by Priority:')}")
    for pri in Priority:
        count = priority_counts.get(pri.value, 0)
        bar = "#" * count
        label = _pad_colored(
            _color_priority(pri.value), pri.value, 10
        )
        print(f"    {label} {count:>4}  {bar}")
    print()

    if longest_open:
        print(f"  {color.bold('Longest Open Tickets:')}")
        for t in longest_open:
            age = now - datetime.fromisoformat(t.created_at)
            sla = t.sla_status()
            print(
                f"    [{color.bold(t.id)}] {_truncate(t.title, 28)}  "
                f"age: {_format_delta(age)}  sla: {_color_sla(sla)}"
            )
        print()

    if overdue:
        print(f"  {color.bold(color.red('Overdue Tickets:'))}")
        for t in overdue:
            age = now - datetime.fromisoformat(t.created_at)
            threshold = SLA_THRESHOLDS.get(t.priority.value, 72)
            print(
                f"    {color.red('[' + t.id + ']')} {t.title}  "
                f"({_format_delta(age)} / {threshold}h SLA)"
            )
        print()

    print(divider)

    # ==================================================================
    # Markdown report file
    # ==================================================================
    md_lines: List[str] = []
    md = md_lines.append

    md(f"# Help Desk Report — {today}")
    md("")
    md(f"**Generated:** {now.strftime('%Y-%m-%d %H:%M UTC')}")
    md("")

    md("## Overview")
    md("")
    md(f"| Metric | Value |")
    md(f"|--------|-------|")
    md(f"| Total tickets | {len(tickets)} |")
    md(f"| Open | {status_counts.get('open', 0)} |")
    md(f"| In-progress | {status_counts.get('in-progress', 0)} |")
    md(f"| Resolved | {status_counts.get('resolved', 0)} |")
    md(f"| Closed | {status_counts.get('closed', 0)} |")
    md(f"| Avg resolution time | {avg_str} |")
    md(f"| SLA compliance | {sla_pct:.0f}% ({sla_met}/{len(resolved_tickets)}) |")
    md("")

    md("## Breakdown by Category")
    md("")
    md("| Category | Count | Avg Resolution Time |")
    md("|----------|------:|---------------------|")
    for cat in Category:
        count = category_counts.get(cat.value, 0)
        times = cat_res[cat.value]
        if times:
            avg = sum(times, timedelta()) / len(times)
            avg_s = _format_delta(avg)
        else:
            avg_s = "—"
        md(f"| {cat.value} | {count} | {avg_s} |")
    md("")

    md("## Breakdown by Priority")
    md("")
    md("| Priority | Count | Avg Resolution Time |")
    md("|----------|------:|---------------------|")
    for pri in Priority:
        count = priority_counts.get(pri.value, 0)
        times = pri_res[pri.value]
        if times:
            avg = sum(times, timedelta()) / len(times)
            avg_s = _format_delta(avg)
        else:
            avg_s = "—"
        md(f"| {pri.value} | {count} | {avg_s} |")
    md("")

    md("## 5 Longest-Open Tickets")
    md("")
    if longest_open:
        md("| ID | Title | Category | Priority | Age | SLA Status |")
        md("|----|-------|----------|----------|-----|------------|")
        for t in longest_open:
            age = now - datetime.fromisoformat(t.created_at)
            md(
                f"| {t.id} | {t.title} | {t.category.value} "
                f"| {t.priority.value} | {_format_delta(age)} "
                f"| {t.sla_status()} |"
            )
    else:
        md("No active tickets.")
    md("")

    md("## Overdue Tickets")
    md("")
    if overdue:
        md("| ID | Title | Priority | Age | SLA Threshold |")
        md("|----|-------|----------|-----|---------------|")
        for t in overdue:
            age = now - datetime.fromisoformat(t.created_at)
            threshold = SLA_THRESHOLDS.get(t.priority.value, 72)
            md(
                f"| {t.id} | {t.title} | {t.priority.value} "
                f"| {_format_delta(age)} | {threshold}h |"
            )
    else:
        md("All active tickets are within SLA thresholds.")
    md("")

    if args.output:
        report_path = Path(args.output)
    else:
        report_path = store.path.parent / f"report_{today}.md"
    try:
        report_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"Error: could not write {report_path}: {exc}")
        raise SystemExit(1)

    print(f"  Report saved to {color.green(str(report_path.resolve()))}")


def cmd_sla(args: argparse.Namespace) -> None:
    """List tickets that are at-risk or breached against SLA thresholds.

    Only tickets with status ``open`` or ``in-progress`` are evaluated.
    Breached tickets are shown in red, warnings in yellow.

    Args:
        args: Parsed CLI arguments (contains ``file`` for store path).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    if not tickets:
        print("No tickets found. Create one with: python helpdesk.py create")
        return

    active = [
        t for t in tickets
        if t.status in (Status.OPEN, Status.IN_PROGRESS)
    ]

    if not active:
        print("No active (open/in-progress) tickets to evaluate.")
        return

    at_risk: List[Ticket] = []
    for t in active:
        sla = t.sla_status()
        if sla in ("warning", "breached"):
            at_risk.append(t)
            if sla == "breached":
                threshold = SLA_THRESHOLDS.get(t.priority.value, 72)
                _save_notification(
                    t, "sla_breached",
                    f"SLA breached — {t.priority.value} threshold is {threshold}h.",
                )

    if not at_risk:
        print(color.green("All active tickets are within SLA thresholds."))
        return

    id_w, title_w, pri_w, sla_w, elapsed_w = 10, 30, 10, 10, 14

    header_raw = (
        f"{'ID':<{id_w}} "
        f"{'TITLE':<{title_w}} "
        f"{'PRIORITY':<{pri_w}} "
        f"{'SLA':<{sla_w}} "
        f"{'ELAPSED':<{elapsed_w}}"
    )
    raw_width = id_w + 1 + title_w + 1 + pri_w + 1 + sla_w + 1 + elapsed_w
    separator = "-" * raw_width

    print(separator)
    if color.enabled:
        print(
            f"{color.bold('ID'):<{id_w}} "
            f"{color.bold('TITLE'):<{title_w}} "
            f"{color.bold('PRIORITY'):<{pri_w}} "
            f"{color.bold('SLA'):<{sla_w}} "
            f"{color.bold('ELAPSED'):<{elapsed_w}}"
        )
    else:
        print(header_raw)
    print(separator)

    for t in at_risk:
        sla = t.sla_status()
        created = datetime.fromisoformat(t.created_at)
        elapsed = datetime.now(timezone.utc) - created
        hours = elapsed.total_seconds() / 3600
        threshold = SLA_THRESHOLDS.get(t.priority.value, 72)
        elapsed_str = f"{hours:.1f}h / {threshold}h"

        pri_colored = _pad_colored(
            _color_priority(t.priority.value), t.priority.value, pri_w
        )
        sla_colored = _pad_colored(
            _color_sla(sla), sla, sla_w
        )
        row = (
            f"{t.id:<{id_w}} "
            f"{_truncate(t.title, title_w):<{title_w}} "
            f"{pri_colored} "
            f"{sla_colored} "
            f"{elapsed_str:<{elapsed_w}}"
        )
        print(row)

    print(separator)
    print(f"At-risk: {len(at_risk)} ticket(s)")


def cmd_export(args: argparse.Namespace) -> None:
    """Export all tickets to a CSV file.

    Flattens every field into a column.  The ``history`` field is
    serialized as a JSON string so it fits in a single CSV cell.

    Args:
        args: Parsed CLI arguments (contains ``file`` and ``output``).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    if not tickets:
        print("No tickets found. Nothing to export.")
        return

    output_path = Path(args.output)
    fieldnames = [
        "id", "title", "description", "category", "priority",
        "status", "assigned_to", "created_at", "updated_at",
        "sla_status", "history",
    ]

    try:
        with open(output_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for t in tickets:
                writer.writerow({
                    "id": t.id,
                    "title": t.title,
                    "description": t.description,
                    "category": t.category.value,
                    "priority": t.priority.value,
                    "status": t.status.value,
                    "assigned_to": t.assigned_to,
                    "created_at": t.created_at,
                    "updated_at": t.updated_at,
                    "sla_status": t.sla_status(),
                    "history": json.dumps(t.history),
                })
    except OSError as exc:
        print(f"Error: could not write {output_path}: {exc}")
        raise SystemExit(1)

    resolved = output_path.resolve()
    print(f"{color.green('Exported')} {len(tickets)} ticket(s) to {resolved}")


def cmd_templates(args: argparse.Namespace) -> None:
    """List available ticket templates, or add a new custom template.

    With ``--add``, interactively prompts the user for a template name,
    category, priority, and description (with ``___`` placeholders for
    blanks), then saves it to templates.json.

    Args:
        args: Parsed CLI arguments (contains ``add`` flag).
    """
    templates = load_templates()

    if args.add:
        print("=== Add a Custom Template ===\n")
        name = _prompt_text("Template name (e.g. 'server-reboot')").lower().strip()
        if name in templates:
            print(f"  Template '{name}' already exists. Choose a different name.")
            raise SystemExit(1)
        category = _prompt_choice("Category", [c.value for c in Category])
        priority = _prompt_choice("Priority", [p.value for p in Priority])
        print("\n  Use ___ for blanks the user will fill in.")
        description = _prompt_text("Description template")

        templates[name] = {
            "category": category,
            "priority": priority,
            "description": description,
        }
        save_templates(templates)
        print(f"\n{color.green('Template added successfully:' )} {name}")
        return

    if not templates:
        print("No templates found.")
        return

    name_w, cat_w, pri_w = 20, 14, 10
    raw_width = name_w + 1 + cat_w + 1 + pri_w + 1 + 40
    separator = "-" * raw_width

    print(separator)
    if color.enabled:
        print(
            f"{color.bold('TEMPLATE'):<{name_w}} "
            f"{color.bold('CATEGORY'):<{cat_w}} "
            f"{color.bold('PRIORITY'):<{pri_w}} "
            f"{color.bold('DESCRIPTION')}"
        )
    else:
        print(
            f"{'TEMPLATE':<{name_w}} "
            f"{'CATEGORY':<{cat_w}} "
            f"{'PRIORITY':<{pri_w}} "
            f"{'DESCRIPTION'}"
        )
    print(separator)

    for name, tmpl in sorted(templates.items()):
        desc_preview = _truncate(tmpl.get("description", ""), 40)
        pri_colored = _pad_colored(
            _color_priority(tmpl.get("priority", "")),
            tmpl.get("priority", ""),
            pri_w,
        )
        print(
            f"{name:<{name_w}} "
            f"{tmpl.get('category', ''):<{cat_w}} "
            f"{pri_colored} "
            f"{desc_preview}"
        )

    print(separator)
    print(f"Total: {len(templates)} template(s)")
    print(f"\nUse: python helpdesk.py create --template <name>")


def _build_dashboard_html(store: TicketStore) -> str:
    """Generate the full HTML dashboard page from current ticket data.

    Reads tickets fresh from disk on every call so auto-refresh picks
    up changes made via the CLI while the server is running.

    Args:
        store: The TicketStore to load tickets from.

    Returns:
        A complete HTML document as a string.
    """
    tickets = store.load()
    now = datetime.now(timezone.utc)
    esc = html_mod.escape

    # ---- Compute stats ----
    total = len(tickets)
    open_count = sum(1 for t in tickets if t.status in (Status.OPEN, Status.IN_PROGRESS))
    overdue_count = sum(
        1 for t in tickets
        if t.status in (Status.OPEN, Status.IN_PROGRESS) and t.sla_status() == "breached"
    )
    resolved = [t for t in tickets if t.status in (Status.RESOLVED, Status.CLOSED)]
    sla_met = sum(1 for t in resolved if _was_resolved_within_sla(t))
    sla_pct = (sla_met / len(resolved) * 100) if resolved else 0.0

    cat_counts = Counter(t.category.value for t in tickets)
    max_cat = max(cat_counts.values()) if cat_counts else 1

    # ---- Build ticket rows JSON for JS filtering ----
    ticket_data: List[dict] = []
    for t in tickets:
        age = now - datetime.fromisoformat(t.created_at)
        sla = t.sla_status()
        history_html = ""
        if t.history:
            history_html += '<div class="history"><strong>History:</strong><ul>'
            for entry in t.history:
                ts = _format_datetime(entry["timestamp"])
                action = esc(entry["action"])
                old = entry.get("old_value")
                new_val = entry.get("new_value")
                if old:
                    detail = f"{esc(str(old))} &rarr; {esc(str(new_val))}"
                elif new_val:
                    detail = esc(str(new_val))
                else:
                    detail = ""
                history_html += f"<li><span class='hist-ts'>{esc(ts)}</span> <strong>{action}</strong>: {detail}</li>"
            history_html += "</ul></div>"

        ticket_data.append({
            "id": t.id,
            "title": esc(t.title),
            "description": esc(t.description),
            "category": t.category.value,
            "priority": t.priority.value,
            "status": t.status.value,
            "assigned_to": esc(t.assigned_to or "(unassigned)"),
            "created": _format_datetime(t.created_at),
            "updated": _format_datetime(t.updated_at),
            "age": _format_delta(age),
            "sla": sla,
            "history_html": history_html,
        })

    tickets_json = json.dumps(ticket_data)

    # ---- Bar chart data ----
    bar_html_parts: List[str] = []
    bar_colors = {
        "hardware": "#4a90d9", "software": "#50c878", "network": "#e8915c",
        "av-equipment": "#9b59b6", "account": "#e74c3c", "other": "#95a5a6",
    }
    for cat in Category:
        count = cat_counts.get(cat.value, 0)
        pct = (count / max_cat * 100) if max_cat else 0
        clr = bar_colors.get(cat.value, "#95a5a6")
        bar_html_parts.append(
            f'<div class="bar-row">'
            f'<span class="bar-label">{esc(cat.value)}</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{pct:.0f}%;background:{clr};"></div></div>'
            f'<span class="bar-count">{count}</span>'
            f'</div>'
        )
    bars_html = "\n".join(bar_html_parts)

    # ---- Filter option lists ----
    cat_options = "".join(f'<option value="{c.value}">{c.value}</option>' for c in Category)
    pri_options = "".join(f'<option value="{p.value}">{p.value}</option>' for p in Priority)
    stat_options = "".join(f'<option value="{s.value}">{s.value}</option>' for s in Status)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="refresh" content="30">
<title>Help Desk Dashboard</title>
<style>
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ font-family: -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
         background:#f5f6fa; color:#2d3436; }}
  .header {{ background:#2d3436; color:#fff; padding:16px 24px; display:flex;
             align-items:center; justify-content:space-between; }}
  .header h1 {{ font-size:1.3rem; font-weight:600; }}
  .header .ts {{ font-size:0.8rem; opacity:0.7; }}
  .kpi-row {{ display:flex; gap:16px; padding:20px 24px; flex-wrap:wrap; }}
  .kpi {{ background:#fff; border-radius:8px; padding:16px 24px; flex:1; min-width:160px;
          box-shadow:0 1px 3px rgba(0,0,0,0.08); text-align:center; }}
  .kpi .value {{ font-size:2rem; font-weight:700; }}
  .kpi .label {{ font-size:0.8rem; text-transform:uppercase; color:#636e72; margin-top:4px; }}
  .kpi.danger .value {{ color:#d63031; }}
  .kpi.success .value {{ color:#00b894; }}
  .container {{ padding:0 24px 24px; }}
  .card {{ background:#fff; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,0.08);
           padding:20px; margin-bottom:20px; }}
  .card h2 {{ font-size:1rem; margin-bottom:12px; color:#2d3436; }}
  .filters {{ display:flex; gap:12px; margin-bottom:16px; flex-wrap:wrap; align-items:center; }}
  .filters select {{ padding:6px 10px; border:1px solid #dfe6e9; border-radius:4px;
                     font-size:0.85rem; background:#fff; }}
  .filters label {{ font-size:0.8rem; color:#636e72; text-transform:uppercase; }}
  table {{ width:100%; border-collapse:collapse; font-size:0.85rem; }}
  th {{ background:#f5f6fa; text-align:left; padding:10px 12px; font-weight:600;
       border-bottom:2px solid #dfe6e9; white-space:nowrap; }}
  td {{ padding:10px 12px; border-bottom:1px solid #f1f2f6; vertical-align:top; }}
  tr:hover {{ background:#f8f9fa; }}
  tr.expanded {{ background:#fafbfc; }}
  .id-link {{ cursor:pointer; color:#0984e3; text-decoration:underline; font-family:monospace; }}
  .detail-row td {{ padding:12px 24px; background:#fafbfc; }}
  .detail-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(200px,1fr));
                  gap:8px; margin-bottom:10px; }}
  .detail-grid .field {{ font-size:0.82rem; }}
  .detail-grid .field strong {{ color:#636e72; }}
  .history {{ font-size:0.82rem; }}
  .history ul {{ list-style:none; padding-left:0; margin-top:6px; }}
  .history li {{ padding:3px 0; border-bottom:1px solid #f1f2f6; }}
  .hist-ts {{ color:#636e72; font-family:monospace; font-size:0.78rem; }}
  .pri-critical,.pri-high {{ color:#d63031; font-weight:600; }}
  .pri-medium {{ color:#e17055; font-weight:600; }}
  .pri-low {{ color:#636e72; }}
  .sla-breached {{ background:#ffeaa7; color:#d63031; padding:2px 8px; border-radius:3px;
                   font-size:0.78rem; font-weight:600; }}
  .sla-warning {{ background:#ffeaa7; color:#e17055; padding:2px 8px; border-radius:3px;
                  font-size:0.78rem; font-weight:600; }}
  .sla-on-track {{ background:#dfe6e9; color:#00b894; padding:2px 8px; border-radius:3px;
                   font-size:0.78rem; }}
  .status-badge {{ padding:2px 8px; border-radius:3px; font-size:0.78rem; font-weight:500; }}
  .status-open {{ background:#dfe6e9; color:#2d3436; }}
  .status-in-progress {{ background:#81ecec; color:#00796b; }}
  .status-resolved {{ background:#55efc4; color:#006644; }}
  .status-closed {{ background:#b2bec3; color:#2d3436; }}
  .bar-row {{ display:flex; align-items:center; margin-bottom:8px; }}
  .bar-label {{ width:110px; font-size:0.82rem; text-align:right; padding-right:12px; }}
  .bar-track {{ flex:1; background:#f1f2f6; border-radius:4px; height:22px; overflow:hidden; }}
  .bar-fill {{ height:100%; border-radius:4px; transition:width 0.3s ease; }}
  .bar-count {{ width:36px; text-align:right; font-size:0.82rem; font-weight:600; padding-left:8px; }}
  @media (max-width:768px) {{
    .kpi-row {{ flex-direction:column; }}
    table {{ font-size:0.78rem; }}
    .detail-grid {{ grid-template-columns:1fr; }}
  }}
</style>
</head>
<body>
<div class="header">
  <h1>Help Desk Dashboard</h1>
  <span class="ts">Auto-refreshes every 30s &middot; {esc(now.strftime('%Y-%m-%d %H:%M UTC'))}</span>
</div>

<div class="kpi-row">
  <div class="kpi"><div class="value">{total}</div><div class="label">Total Tickets</div></div>
  <div class="kpi{'  danger' if open_count else ''}"><div class="value">{open_count}</div><div class="label">Open</div></div>
  <div class="kpi{' danger' if overdue_count else ''}"><div class="value">{overdue_count}</div><div class="label">Overdue</div></div>
  <div class="kpi success"><div class="value">{sla_pct:.0f}%</div><div class="label">SLA Compliance</div></div>
</div>

<div class="container">
  <div class="card">
    <h2>Tickets by Category</h2>
    {bars_html}
  </div>

  <div class="card">
    <h2>All Tickets</h2>
    <div class="filters">
      <div><label>Category</label><br>
        <select id="fCat"><option value="">All</option>{cat_options}</select></div>
      <div><label>Priority</label><br>
        <select id="fPri"><option value="">All</option>{pri_options}</select></div>
      <div><label>Status</label><br>
        <select id="fStat"><option value="">All</option>{stat_options}</select></div>
    </div>
    <table>
      <thead>
        <tr>
          <th>ID</th><th>Title</th><th>Category</th><th>Priority</th>
          <th>Status</th><th>Assigned</th><th>Age</th><th>SLA</th>
        </tr>
      </thead>
      <tbody id="tBody"></tbody>
    </table>
  </div>
</div>

<script>
const T = {tickets_json};
let expanded = {{}};

function priCls(p) {{ return 'pri-' + p; }}
function slaCls(s) {{ return 'sla-' + s; }}
function statCls(s) {{ return 'status-' + s.replace('-',''); }}

function render() {{
  const fc = document.getElementById('fCat').value;
  const fp = document.getElementById('fPri').value;
  const fs = document.getElementById('fStat').value;
  const tbody = document.getElementById('tBody');
  tbody.innerHTML = '';

  T.forEach(t => {{
    if (fc && t.category !== fc) return;
    if (fp && t.priority !== fp) return;
    if (fs && t.status !== fs) return;

    const tr = document.createElement('tr');
    tr.innerHTML =
      '<td class="id-link" data-id="' + t.id + '">' + t.id + '</td>' +
      '<td>' + t.title + '</td>' +
      '<td>' + t.category + '</td>' +
      '<td class="' + priCls(t.priority) + '">' + t.priority + '</td>' +
      '<td><span class="status-badge ' + statCls(t.status) + '">' + t.status + '</span></td>' +
      '<td>' + t.assigned_to + '</td>' +
      '<td>' + t.age + '</td>' +
      '<td><span class="' + slaCls(t.sla) + '">' + t.sla + '</span></td>';
    tbody.appendChild(tr);

    if (expanded[t.id]) {{
      const dr = document.createElement('tr');
      dr.className = 'detail-row';
      dr.innerHTML = '<td colspan="8">' +
        '<div class="detail-grid">' +
        '<div class="field"><strong>ID:</strong> ' + t.id + '</div>' +
        '<div class="field"><strong>Description:</strong> ' + t.description + '</div>' +
        '<div class="field"><strong>Created:</strong> ' + t.created + '</div>' +
        '<div class="field"><strong>Updated:</strong> ' + t.updated + '</div>' +
        '<div class="field"><strong>Assigned:</strong> ' + t.assigned_to + '</div>' +
        '<div class="field"><strong>SLA:</strong> ' + t.sla + '</div>' +
        '</div>' + t.history_html + '</td>';
      tbody.appendChild(dr);
    }}
  }});

  tbody.querySelectorAll('.id-link').forEach(el => {{
    el.addEventListener('click', () => {{
      const id = el.getAttribute('data-id');
      expanded[id] = !expanded[id];
      render();
    }});
  }});
}}

document.getElementById('fCat').addEventListener('change', render);
document.getElementById('fPri').addEventListener('change', render);
document.getElementById('fStat').addEventListener('change', render);
render();
</script>
</body>
</html>"""


def cmd_dashboard(args: argparse.Namespace) -> None:
    """Start a local web server serving a live HTML dashboard.

    The dashboard reads ticket data fresh from disk on every request,
    so changes made via the CLI are reflected on the next auto-refresh
    (every 30 seconds).

    Args:
        args: Parsed CLI arguments (contains ``file`` and ``port``).
    """
    store = TicketStore(args.file)
    port: int = args.port

    class _Handler(BaseHTTPRequestHandler):
        """HTTP request handler that serves the dashboard HTML."""

        def do_GET(self) -> None:
            """Serve the dashboard page for any GET request."""
            page = _build_dashboard_html(store)
            payload = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *log_args: object) -> None:
            """Suppress default access-log noise."""
            pass

    server = HTTPServer(("127.0.0.1", port), _Handler)
    print(f"Dashboard running at http://127.0.0.1:{port} — press Ctrl+C to stop")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
        server.server_close()


# ---------------------------------------------------------------------------
# Interactive TUI
# ---------------------------------------------------------------------------

# ANSI escape sequences for screen control
_CLEAR_SCREEN = "\033[2J\033[H"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RESET = "\033[0m"
_BG_DARK = "\033[48;5;236m"
_FG_WHITE = "\033[97m"
_BG_RESET = "\033[49m"
_REVERSE = "\033[7m"


def _get_term_width() -> int:
    """Return the current terminal width, with a safe fallback.

    Returns:
        The number of columns, or 100 if detection fails.
    """
    try:
        return shutil.get_terminal_size((100, 24)).columns
    except Exception:
        return 100


def _get_term_height() -> int:
    """Return the current terminal height, with a safe fallback.

    Returns:
        The number of rows, or 24 if detection fails.
    """
    try:
        return shutil.get_terminal_size((100, 24)).lines
    except Exception:
        return 24


def _tui_header_bar(width: int) -> str:
    """Build the dark header bar with app name, time, and stats.

    Args:
        width: Terminal width in columns.

    Returns:
        A formatted string for the header (multiple lines).
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    title = "HELP DESK TICKET LOGGER"
    right = f"Last refresh: {now}"
    padding = width - len(title) - len(right)
    if padding < 2:
        padding = 2
    return (
        f"{_BG_DARK}{_FG_WHITE}{_BOLD}"
        f" {title}{' ' * padding}{right} "
        f"{_RESET}"
    )


def _tui_stats_row(tickets: List[Ticket], width: int, project_count: int = 0) -> str:
    """Build the KPI stats row below the header.

    Args:
        tickets: All loaded tickets.
        width: Terminal width in columns.
        project_count: Number of directory-based projects in the store.

    Returns:
        A formatted stats string.
    """
    total = len(tickets)
    open_count = sum(
        1 for t in tickets if t.status in (Status.OPEN, Status.IN_PROGRESS)
    )
    overdue = sum(
        1 for t in tickets
        if t.status in (Status.OPEN, Status.IN_PROGRESS)
        and t.sla_status() == "breached"
    )
    resolved = [t for t in tickets if t.status in (Status.RESOLVED, Status.CLOSED)]
    sla_met = sum(1 for t in resolved if _was_resolved_within_sla(t))
    sla_pct = (sla_met / len(resolved) * 100) if resolved else 0.0

    parts = [
        f"  Total: {color.bold(str(total))}",
        f"Open: {color.bold(str(open_count))}",
        f"Overdue: {color.red(str(overdue)) if overdue else '0'}",
        f"SLA: {color.green(f'{sla_pct:.0f}%')}",
        f"Projects: {color.bold(str(project_count))}",
    ]
    return "    ".join(parts)


def _tui_ticket_table(tickets: List[Ticket], width: int, max_rows: int) -> List[str]:
    """Build the ticket table lines for the TUI.

    Shows the most recent tickets that fit within ``max_rows``, with
    color-coded priority and status.

    Args:
        tickets: All loaded tickets (will be sorted newest-first).
        width: Terminal width in columns.
        max_rows: Maximum number of data rows to display.

    Returns:
        A list of formatted strings (one per line).
    """
    lines: List[str] = []
    id_w, title_w, cat_w, pri_w, stat_w, sla_w, date_w = 10, 24, 14, 10, 13, 10, 18

    # Adjust title width to fill available space
    fixed = id_w + cat_w + pri_w + stat_w + sla_w + date_w + 8  # 8 = column gaps
    avail_title = width - fixed - 2  # 2 for left margin
    if avail_title > 10:
        title_w = avail_title
    if title_w < 10:
        title_w = 10

    header = (
        f"  {color.bold('ID'):<{id_w}} "
        f"{color.bold('TITLE'):<{title_w}} "
        f"{color.bold('CATEGORY'):<{cat_w}} "
        f"{color.bold('PRIORITY'):<{pri_w}} "
        f"{color.bold('STATUS'):<{stat_w}} "
        f"{color.bold('SLA'):<{sla_w}} "
        f"{color.bold('CREATED')}"
    ) if color.enabled else (
        f"  {'ID':<{id_w}} "
        f"{'TITLE':<{title_w}} "
        f"{'CATEGORY':<{cat_w}} "
        f"{'PRIORITY':<{pri_w}} "
        f"{'STATUS':<{stat_w}} "
        f"{'SLA':<{sla_w}} "
        f"{'CREATED'}"
    )

    raw_sep_width = id_w + title_w + cat_w + pri_w + stat_w + sla_w + date_w + 8
    separator = f"  {'-' * raw_sep_width}"

    lines.append(separator)
    lines.append(header)
    lines.append(separator)

    recent = sorted(tickets, key=lambda t: t.created_at, reverse=True)[:max_rows]

    for t in recent:
        sla = t.sla_status()
        pri_c = _pad_colored(_color_priority(t.priority.value), t.priority.value, pri_w)
        stat_c = _pad_colored(_color_status(t.status.value), t.status.value, stat_w)
        sla_c = _pad_colored(_color_sla(sla), sla, sla_w)
        row = (
            f"  {t.id:<{id_w}} "
            f"{_truncate(t.title, title_w):<{title_w}} "
            f"{t.category.value:<{cat_w}} "
            f"{pri_c} "
            f"{stat_c} "
            f"{sla_c} "
            f"{_format_datetime(t.created_at)}"
        )
        lines.append(row)

    lines.append(separator)
    shown = len(recent)
    hidden = len(tickets) - shown
    summary = f"  Showing {shown} of {len(tickets)} ticket(s)"
    if hidden > 0:
        summary += f"  ({hidden} older tickets not shown)"
    lines.append(summary)

    return lines


def _tui_command_bar(width: int) -> str:
    """Build the bottom command bars.

    Args:
        width: Terminal width in columns (reserved for future wrapping).

    Returns:
        A formatted, two-line command menu.
    """
    primary = [
        f"{_REVERSE} C {_RESET} New Project",
        f"{_REVERSE} P {_RESET} Projects",
        f"{_REVERSE} T {_RESET} New Ticket",
        f"{_REVERSE} Q {_RESET} Quit",
    ]
    secondary = [
        f"{_REVERSE} U {_RESET} Update",
        f"{_REVERSE} V {_RESET} View",
        f"{_REVERSE} S {_RESET} Search",
        f"{_REVERSE} R {_RESET} Report",
        f"{_REVERSE} D {_RESET} Delete",
    ]
    return (
        "  " + "   ".join(primary) + "\n"
        "  " + "   ".join(secondary)
    )


def _tui_read_key() -> str:
    """Read one keypress for arrow-key navigation.

    Uses a short-lived cbreak mode on POSIX terminals.  When stdin is not
    a TTY (for example in a pipeline) it falls back to reading a line and
    accepting words such as ``up`` or ``down``.

    Returns:
        One of ``up``, ``down``, ``left``, ``right``, ``home``, ``end``,
        ``pageup``, ``pagedown``, ``delete``, ``alt-b``, ``alt-f``,
        ``enter``, ``esc``, ``eof``, or the typed character.
    """
    if termios is None or tty is None or not sys.stdin.isatty():
        try:
            line = input().strip().lower()
        except EOFError:
            return "eof"
        aliases = {
            "": "enter",
            "j": "down",
            "k": "up",
            "h": "home",
            "l": "end",
        }
        return aliases.get(line, line)

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        first = os.read(fd, 1)
        if not first:
            return "eof"
        if first == b"\x03":
            raise KeyboardInterrupt
        if first in (b"\r", b"\n"):
            return "enter"
        if first == b"\x1b":
            sequence = b""
            while select.select([fd], [], [], 0.02)[0]:
                sequence += os.read(fd, 1)
            arrows = {
                b"[A": "up",
                b"OA": "up",
                b"[B": "down",
                b"OB": "down",
                b"[C": "right",
                b"OC": "right",
                b"[D": "left",
                b"OD": "left",
                b"[H": "home",
                b"OH": "home",
                b"[F": "end",
                b"OF": "end",
                b"[3~": "delete",
                b"[5~": "pageup",
                b"[6~": "pagedown",
            }
            if sequence in arrows:
                return arrows[sequence]
            if sequence in (b"[1~", b"[7~"):
                return "home"
            if sequence in (b"[4~", b"[8~"):
                return "end"
            if sequence in (b"b", b"B"):
                return "alt-b"
            if sequence in (b"f", b"F"):
                return "alt-f"
            return "esc"
        try:
            return first.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    except OSError:
        return "eof"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def _tui_wrap(text: str, width: int) -> List[str]:
    """Wrap plain text to ``width`` columns, preserving blank lines."""
    if width < 10:
        width = 10
    wrapped: List[str] = []
    for line in text.splitlines() or [""]:
        if not line.strip():
            wrapped.append("")
            continue
        wrapped.extend(
            textwrap.wrap(line, width=width, replace_whitespace=False) or [""]
        )
    return wrapped


def _tui_select_list(
    title: str,
    items: List[List[str]],
    *,
    footer: str = "↑/↓ move   Enter select   Q back",
) -> Optional[int]:
    """Display a scrollable, arrow-key-selectable list.

    Args:
        title: Heading shown above the list.
        items: One list of display lines per selectable item.
        footer: Hint shown at the bottom of the screen.

    Returns:
        The selected item index, or ``None`` when the user backs out.
    """
    if not items:
        return None

    selected = 0
    scroll = 0
    while True:
        width = _get_term_width()
        height = _get_term_height()
        body_height = max(height - 7, 3)

        heights = [len(item) for item in items]
        offsets: List[int] = []
        running = 0
        for item_height in heights:
            offsets.append(running)
            running += item_height

        item_start = offsets[selected]
        item_end = item_start + heights[selected]
        if item_start < scroll:
            scroll = item_start
        if item_end > scroll + body_height:
            scroll = item_end - body_height
        scroll = max(0, min(scroll, max(0, running - body_height)))

        flat: List[str] = []
        for index, item in enumerate(items):
            for line in item:
                rendered = f"  {line}"
                if index == selected:
                    rendered = (
                        f"{_REVERSE}{rendered}{_RESET}"
                        if color.enabled
                        else f"> {line}"
                    )
                flat.append(rendered)

        output = [
            _CLEAR_SCREEN,
            _tui_header_bar(width),
            "",
            f"  {color.bold(title)}",
            "",
        ]
        output.extend(flat[scroll:scroll + body_height])
        output.append("")
        output.append(f"  {_DIM}{footer}{_RESET}")
        sys.stdout.write("\n".join(output) + "\n")
        sys.stdout.flush()

        key = _tui_read_key()
        if key in ("up", "k"):
            selected = max(0, selected - 1)
        elif key in ("down", "j"):
            selected = min(len(items) - 1, selected + 1)
        elif key == "home":
            selected = 0
        elif key == "end":
            selected = len(items) - 1
        elif key == "pageup":
            scroll = max(0, scroll - body_height)
        elif key in ("pagedown", " "):
            scroll = min(max(0, running - body_height), scroll + body_height)
        elif key == "enter":
            return selected
        elif key in ("q", "esc", "eof"):
            return None


def _tui_editor_command() -> List[str]:
    """Return the user's preferred editor command as an argument list.

    Respects ``$VISUAL`` then ``$EDITOR``, falling back to common terminal
    editors.  Returns an empty list when no editor can be found.
    """
    configured = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ""
    if configured:
        try:
            parts = shlex.split(configured)
        except ValueError:
            parts = [configured]
        if parts and shutil.which(parts[0]):
            return parts

    for candidate in ("nano", "vim", "vi", "emacs"):
        if shutil.which(candidate):
            return [candidate]
    return []


def _tui_open_in_editor(path: Path) -> bool:
    """Open a file in the user's editor, then return to the TUI.

    Args:
        path: The file to edit.

    Returns:
        ``True`` if an editor was launched, ``False`` if none was found.
    """
    command = _tui_editor_command()
    if not command:
        return False
    try:
        subprocess.call(command + [str(path)])
    except OSError:
        return False
    return True


def _edit_text_with_editor(initial: str) -> Tuple[bool, Optional[str]]:
    """Open *initial* in the user's editor and return the edited text.

    The editor is seeded with the existing text so small edits (fixing a
    typo, continuing a sentence) can be made in place.

    Args:
        initial: The text used to pre-populate the editor.

    Returns:
        A ``(launched, text)`` pair.  ``launched`` is ``False`` when no
        editor could be started.  ``text`` is ``None`` when the text was
        left unchanged or emptied, otherwise it is the edited text.
    """
    command = _tui_editor_command()
    if not command:
        return False, None

    fd, temp_name = tempfile.mkstemp(suffix=".md", prefix="helpdesk-desc-")
    path = Path(temp_name)
    os.close(fd)
    try:
        path.write_text(initial, encoding="utf-8")
        try:
            subprocess.call(command + [str(path)])
        except OSError:
            return False, None

        edited = path.read_text(encoding="utf-8").strip("\n")
        if not edited.strip() or edited == initial:
            return True, None
        return True, edited
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def _prompt_new_description(
    initial: str, prompt_text: str = "  Ticket description"
) -> str:
    """Prompt for a new document body seeded with *initial* text.

    When an editor is available and the session is attached to a terminal,
    *initial* is opened for editing.  Saving it unchanged (or emptying it)
    keeps *initial*.  Otherwise the line-oriented prompt is used.

    Args:
        initial: Text used to pre-populate the editor.
        prompt_text: Label used for the prompt and the editor notice.

    Returns:
        The edited text, or *initial* when the editor was left unchanged.

    Raises:
        EOFError: If the fallback prompt reaches end-of-file before input.
    """
    if sys.stdin.isatty():
        command = _tui_editor_command()
        if command:
            print(
                f"{prompt_text}: opening {command[0]} with the brief "
                "description pre-filled (save and quit to apply)."
            )
            launched, edited = _edit_text_with_editor(initial)
            if launched:
                return edited if edited is not None else initial

    return _prompt_multiline(prompt_text)


def _prompt_description_update(
    current: str, prompt_text: str = "New description"
) -> Optional[str]:
    """Prompt for an edited description, pre-populated with *current*.

    When an editor is available and the session is attached to a terminal,
    the existing description is opened for in-place editing.  Otherwise the
    line-oriented prompt is used.

    Args:
        current: The ticket's current description.
        prompt_text: Label used for the prompt and the editor notice.

    Returns:
        The replacement text, or ``None`` to keep the current description.

    Raises:
        EOFError: If the fallback prompt reaches end-of-file before input.
    """
    if sys.stdin.isatty():
        command = _tui_editor_command()
        if command:
            print(
                f"{prompt_text}: opening {command[0]} with the current text "
                "(save and quit to apply; leave it unchanged to keep it)."
            )
            launched, edited = _edit_text_with_editor(current)
            if launched:
                return edited

    print(
        f"  Current description: "
        f"{_truncate(current.replace(chr(10), ' '), 60)}"
    )
    return _prompt_optional_multiline(prompt_text)


def _tui_project_document(
    project: Project,
    width: int,
    selected: Optional[int] = None,
) -> Tuple[List[str], List[int]]:
    """Render all project tickets as one collated document.

    Args:
        project: The project to render.
        width: Terminal width in columns.
        selected: Index of the currently selected ticket header.

    Returns:
        A tuple of ``(lines, header_line_offsets)``.  ``header_line_offsets``
        maps each ticket index to the line number of its first header line.
    """
    lines: List[str] = []
    header_offsets: List[int] = []
    total = len(project.tickets)
    rule = "─" * max(10, min(width - 2, 100))

    for index, ticket in enumerate(project.tickets):
        if index > 0:
            lines.extend(["", ""])

        header_offsets.append(len(lines))
        meta = (
            f"#{index + 1}/{total}  {_format_datetime(ticket.created_at)}  ·  "
            f"{ticket.category}  ·  {ticket.priority}  ·  {ticket.status}"
        )
        first = f"┏━ {_truncate(meta, max(width - 6, 20))}"
        second = f"┃  {_truncate(ticket.title, max(width - 6, 20))}"

        if selected == index:
            if color.enabled:
                first = f"{_REVERSE}{first}{_RESET}"
                second = f"{_REVERSE}{second}{_RESET}"
            else:
                first = f">> {first}"
                second = f">> {second}"
        else:
            first = color.bold(first) if color.enabled else first

        lines.append(first)
        lines.append(second)

        body = ticket.description.strip("\n") or "(no description)"
        for body_line in _tui_wrap(body, max(width - 6, 20)):
            lines.append(f"    {body_line}".rstrip())
        lines.append(f"    {_DIM}File: {ticket.path.name}{_RESET}")

    if project.tickets:
        lines.extend(["", rule])
    else:
        lines.extend(["  This project has no ticket files yet.", "", rule])
    lines.append(
        "  [N] New ticket (inherits category/priority)   "
        "[C] New custom ticket   [E] Edit selected   "
        "[U] Update selected   [PgUp/PgDn] Scroll   [Q] Back"
    )
    return lines, header_offsets


def _tui_update_project_ticket(
    project_store: ProjectStore, project_slug: str, ticket: ProjectTicket
) -> str:
    """Prompt for status/priority/category/description changes to a project ticket."""
    print()
    print(f"  Updating: {color.bold(ticket.title)}")
    print(
        f"  Current status: {ticket.status} | priority: {ticket.priority} | "
        f"category: {ticket.category}"
    )
    print(f"  {_DIM}Press Enter to keep the current value.{_RESET}\n")

    changed = False
    try:
        status = _prompt_select(
            "  New status",
            [s.value for s in Status],
            default=ticket.status,
        )
        if status != ticket.status:
            ticket.status = status
            changed = True

        priority = _prompt_select(
            "  New priority",
            [p.value for p in Priority],
            default=ticket.priority,
        )
        if priority != ticket.priority:
            ticket.priority = priority
            changed = True

        category = _prompt_select(
            "  New category",
            [c.value for c in Category],
            default=ticket.category,
        )
        if category != ticket.category:
            ticket.category = category
            changed = True

        description = _prompt_description_update(
            ticket.description, "  New description"
        )
        if description is not None and description != ticket.description:
            ticket.description = description
            changed = True
    except EOFError:
        return color.yellow("Update cancelled.")

    if not changed:
        return color.yellow("No changes made.")

    ticket.updated_at = _now_iso()
    project_store.save_ticket(project_slug, ticket)
    return color.green(f"Ticket {ticket.id} updated.")


def _tui_new_project_ticket(
    project_store: ProjectStore, project_slug: str, custom: bool = False
) -> str:
    """Prompt for and save a new ticket inside an existing project.

    Args:
        project_store: Store containing the project.
        project_slug: Directory name of the project.
        custom: When ``True``, prompt for category and priority with the
            project defaults pre-selected.  When ``False`` (the default),
            inherit them without asking.

    Returns:
        A status message for the viewer.
    """
    project = project_store.get_project(project_slug)
    inherited = _project_ticket_defaults(project)
    default_category, default_priority = inherited or (None, None)
    choose = custom or inherited is None

    print(f"\n  {color.bold('=== New Ticket in ' + project_slug + ' ===')}\n")
    try:
        ticket = _prompt_project_ticket(
            default_category=default_category,
            default_priority=default_priority,
            choose_category_priority=choose,
        )
    except EOFError:
        return color.yellow("Ticket creation cancelled.")

    path = project_store.save_ticket(project_slug, ticket)
    return color.green(f"Ticket {ticket.id} created ({path.name}).")


def _tui_project_viewer(project_store: ProjectStore, project_slug: str) -> str:
    """Open the collated project viewer until the user goes back.

    Args:
        project_store: Store containing the project.
        project_slug: Directory name of the project to view.

    Returns:
        A status message for the main screen.
    """
    project = project_store.get_project(project_slug)
    if project is None:
        return color.red(f"Project '{project_slug}' not found.")

    selected = 0
    scroll = 0
    status = ""

    while True:
        project = project_store.get_project(project_slug)
        if project is None:
            return color.red(f"Project '{project_slug}' no longer exists.")

        width = _get_term_width()
        height = _get_term_height()
        body_height = max(height - 7, 3)

        if project.tickets:
            selected = max(0, min(selected, len(project.tickets) - 1))
        else:
            selected = 0

        document, header_offsets = _tui_project_document(
            project, width, selected if project.tickets else None
        )
        if header_offsets:
            header_line = header_offsets[selected]
            if header_line < scroll:
                scroll = header_line
            if header_line + 2 > scroll + body_height:
                scroll = header_line + 2 - body_height
        max_scroll = max(0, len(document) - body_height)
        scroll = max(0, min(scroll, max_scroll))

        output = [
            _CLEAR_SCREEN,
            _tui_header_bar(width),
            "",
            (
                f"  {color.bold('Project:')} {project.slug}   "
                f"{len(project.tickets)} ticket(s)   "
                f"{_DIM}↑/↓ select · Enter edit · N new · C custom · U update · Q back{_RESET}"
            ),
            "",
        ]
        output.extend(document[scroll:scroll + body_height])
        output.append("")
        if status:
            output.append(f"  {status}")
        sys.stdout.write("\n".join(output) + "\n")
        sys.stdout.flush()

        key = _tui_read_key()
        if key in ("up", "k"):
            selected = max(0, selected - 1)
            status = ""
        elif key in ("down", "j"):
            selected = min(max(0, len(project.tickets) - 1), selected + 1)
            status = ""
        elif key == "home":
            selected = 0
        elif key == "end":
            selected = max(0, len(project.tickets) - 1)
        elif key in ("pageup", "b"):
            scroll = max(0, scroll - body_height)
        elif key in ("pagedown", " "):
            scroll = min(max_scroll, scroll + body_height)
        elif key in ("enter", "e"):
            if project.tickets:
                path = project.tickets[selected].path
                if _tui_open_in_editor(path):
                    status = color.green(f"Edited {path.name}.")
                else:
                    status = color.red(
                        "No editor found. Set $EDITOR or $VISUAL."
                    )
        elif key == "n":
            status = _tui_new_project_ticket(project_store, project.slug)
            refreshed = project_store.get_project(project.slug)
            if refreshed is not None:
                selected = max(0, len(refreshed.tickets) - 1)
        elif key == "c":
            status = _tui_new_project_ticket(
                project_store, project.slug, custom=True
            )
            refreshed = project_store.get_project(project.slug)
            if refreshed is not None:
                selected = max(0, len(refreshed.tickets) - 1)
        elif key == "u":
            if project.tickets:
                status = _tui_update_project_ticket(
                    project_store, project.slug, project.tickets[selected]
                )
        elif key in ("q", "esc", "eof"):
            return status


def _tui_projects(project_store: ProjectStore) -> str:
    """Run the project search and browse component.

    A regular expression searches every file in every project.  Blank
    input lists all projects instead.  Selecting a result opens the
    project viewer.

    Args:
        project_store: The store to search.

    Returns:
        A status message for the main screen.
    """
    print(f"\n  {color.bold('=== Project Search ===')}")
    print(
        f"  {_DIM}Enter a regular expression, or leave blank to list "
        f"all projects.{_RESET}\n"
    )

    try:
        pattern = input("  Regex: ").strip()
    except EOFError:
        return ""

    if not pattern:
        projects = project_store.list_projects()
        if not projects:
            try:
                create = input("  No projects yet. Create one now? [Y/n]: ").strip().lower()
            except EOFError:
                return ""
            if create in ("", "y", "yes"):
                project = _create_project_interactive(project_store)
                if project is None:
                    return color.yellow("Project creation cancelled.")
                return color.green(
                    f"Project {project.slug} created with {len(project.tickets)} ticket(s)."
                )
            return color.yellow("No projects found.")

        items = [
            [
                project.slug,
                f"    {len(project.tickets)} ticket(s) · {project.title}",
            ]
            for project in projects
        ]
        selected = _tui_select_list(
            "Projects", items, footer="↑/↓ move   Enter open   Q back"
        )
        if selected is None:
            return ""
        return _tui_project_viewer(project_store, projects[selected].slug)

    try:
        matches = project_store.search(pattern)
    except re.error as exc:
        return color.red(f"Invalid regular expression: {exc}")

    if not matches:
        return color.yellow(f"No project files matched {pattern!r}.")

    items = []
    for match in matches:
        lines = [f"{match.project_slug}/{match.filename}"]
        lines.extend(f"    {snippet}" for snippet in match.snippets)
        items.append(lines)

    selected = _tui_select_list(
        f"Matches for {pattern!r}",
        items,
        footer="↑/↓ move   Enter open project   Q back",
    )
    if selected is None:
        return ""
    return _tui_project_viewer(project_store, matches[selected].project_slug)


def _tui_create_project(project_store: ProjectStore) -> str:
    """Create a project and its opening ticket from the TUI."""
    project = _create_project_interactive(project_store)
    if project is None:
        return color.yellow("Project creation cancelled.")
    return color.green(
        f"Project {project.slug} created with {len(project.tickets)} opening ticket(s)."
    )


def _tui_draw(
    store: TicketStore,
    status_msg: str = "",
    project_count: int = 0,
) -> str:
    """Clear the screen and redraw the entire TUI.

    Reads tickets fresh from disk so the display always reflects the
    current state of the JSON file.

    Args:
        store: The TicketStore to load from.
        status_msg: An optional one-line message shown above the
            command bar (e.g. "Ticket abc123 created.").
        project_count: Number of directory-based projects to show in the
            stats row.

    Returns:
        An empty string on success, or a short error description if
        drawing failed due to a recoverable issue (e.g. terminal
        resize).  The caller can display this on the next redraw.

    Raises:
        BrokenPipeError: If stdout is no longer writable.
        OSError: If an unrecoverable I/O error occurs on stdout.
    """
    try:
        width = _get_term_width()
        height = _get_term_height()

        # Reserve lines: header(1) + blank(1) + stats(1) + blank(1)
        #   + table header(3) + separator(1) + summary(1) + blank(1)
        #   + status(1) + command bars(2) + prompt(1) = ~13 overhead
        max_rows = max(height - 13, 3)
        if max_rows > 15:
            max_rows = 15

        tickets = store.load()

        output: List[str] = []
        output.append(_CLEAR_SCREEN)
        output.append(_tui_header_bar(width))
        output.append("")
        output.append(_tui_stats_row(tickets, width, project_count))
        output.append("")
        output.extend(_tui_ticket_table(tickets, width, max_rows))
        output.append("")

        if status_msg:
            output.append(f"  {status_msg}")
            output.append("")

        output.append(_tui_command_bar(width))

        sys.stdout.write("\n".join(output) + "\n")
        sys.stdout.flush()
        return ""
    except (BrokenPipeError, OSError):
        raise
    except Exception as exc:
        return f"Draw error: {type(exc).__name__}: {exc}"


def _tui_pause(msg: str = "Press Enter to continue...") -> None:
    """Pause and wait for the user to press Enter.

    Args:
        msg: The prompt message to display.
    """
    try:
        input(f"\n  {_DIM}{msg}{_RESET}")
    except EOFError:
        pass


def _tui_create_legacy(store: TicketStore) -> str:
    """Run the legacy single-file ticket create flow inside the TUI.

    Args:
        store: The TicketStore to save to.

    Returns:
        A status message string for the main screen.
    """
    print(f"\n  {color.bold('=== Create a New Ticket ===')}\n")
    try:
        title = _prompt_text("  Title")
        description = _prompt_text("  Description")
        category = _prompt_choice("  Category", [c.value for c in Category])
        priority = _prompt_choice("  Priority", [p.value for p in Priority])
    except EOFError:
        return color.yellow("Create cancelled.")

    rules = load_assignment_rules()
    assigned_to = rules.get(category, "")

    ticket = Ticket(
        title=title,
        description=description,
        category=Category(category),
        priority=Priority(priority),
        assigned_to=assigned_to,
    )
    ticket.log_event("created", new_value=f"{title} [{category}/{priority}]")
    if assigned_to:
        ticket.log_event("assigned", new_value=assigned_to)

    tickets = store.load()
    tickets.append(ticket)
    store.save(tickets)

    return color.green(f"Ticket {ticket.id} created — assigned to {assigned_to or '(none)'}.")


def _tui_update(store: TicketStore) -> str:
    """Run the interactive update flow inside the TUI.

    Args:
        store: The TicketStore to read/write.

    Returns:
        A status message string for the main screen.
    """
    print()
    tickets = store.load()
    if not tickets:
        return color.yellow("No tickets found. Create one with T first.")
    try:
        ticket_id = _prompt_select(
            "  Ticket ID to update",
            [t.id for t in tickets],
            annotations={t.id: t.title for t in tickets},
        )
    except EOFError:
        return ""

    target: Optional[Ticket] = None
    for t in tickets:
        if t.id == ticket_id:
            target = t
            break

    if target is None:
        return color.red(f"No ticket found with ID '{ticket_id}'.")

    print(f"\n  Updating: {color.bold(target.title)}")
    print(f"  Status: {target.status.value} | Priority: {target.priority.value} | Category: {target.category.value}")
    print(f"  {_DIM}Press Enter to keep current value.{_RESET}\n")

    changed = False

    try:
        new_status = _prompt_select(
            "  New status",
            [s.value for s in Status],
            default=target.status.value,
        )
        if new_status != target.status.value:
            old = target.status.value
            target.status = Status(new_status)
            target.log_event("status_changed", old_value=old, new_value=new_status)
            changed = True

        new_priority = _prompt_select(
            "  New priority",
            [p.value for p in Priority],
            default=target.priority.value,
        )
        if new_priority != target.priority.value:
            old = target.priority.value
            target.priority = Priority(new_priority)
            target.log_event("priority_changed", old_value=old, new_value=new_priority)
            changed = True

        new_category = _prompt_select(
            "  New category",
            [c.value for c in Category],
            default=target.category.value,
        )
        if new_category != target.category.value:
            old = target.category.value
            target.category = Category(new_category)
            target.log_event("category_changed", old_value=old, new_value=new_category)
            changed = True

        new_description = _prompt_description_update(
            target.description, "  New description"
        )
        if new_description is not None and new_description != target.description:
            old = target.description
            target.description = new_description
            target.log_event("description_changed", old_value=old, new_value=new_description)
            changed = True
    except EOFError:
        return color.yellow("Update cancelled.")

    if changed:
        target.updated_at = _now_iso()
        store.save(tickets)
        return color.green(f"Ticket {target.id} updated.")
    return color.yellow("No changes made.")


def _tui_view(store: TicketStore) -> str:
    """Show full ticket details inside the TUI.

    Args:
        store: The TicketStore to read from.

    Returns:
        A status message string for the main screen.
    """
    print()
    tickets = store.load()
    if not tickets:
        return color.yellow("No tickets found. Create one with T first.")
    try:
        ticket_id = _prompt_select(
            "  Ticket ID to view",
            [t.id for t in tickets],
            annotations={t.id: t.title for t in tickets},
        )
    except EOFError:
        return ""

    ticket = store.find_by_id(ticket_id)
    if ticket is None:
        return color.red(f"No ticket found with ID '{ticket_id}'.")

    sla = ticket.sla_status()
    print(f"\n  {'=' * 44}")
    print(f"  Ticket:      {color.bold(ticket.id)}")
    print(f"  {'=' * 44}")
    print(f"  Title:       {ticket.title}")
    print(f"  Description: {ticket.description}")
    print(f"  Category:    {ticket.category.value}")
    print(f"  Priority:    {_color_priority(ticket.priority.value)}")
    print(f"  Status:      {_color_status(ticket.status.value)}")
    print(f"  Assigned to: {ticket.assigned_to or '(unassigned)'}")
    print(f"  SLA:         {_color_sla(sla)}")
    print(f"  Created:     {_format_datetime(ticket.created_at)}")
    print(f"  Updated:     {_format_datetime(ticket.updated_at)}")

    if ticket.history:
        print(f"  {'=' * 44}")
        print(f"  {color.bold('History:')}")
        for entry in ticket.history:
            ts = _format_datetime(entry["timestamp"])
            action = entry["action"]
            old = entry.get("old_value")
            new = entry.get("new_value")
            if old:
                detail = f"{old} -> {new}"
            elif new:
                detail = new
            else:
                detail = ""
            print(f"    {ts}  {action}: {detail}")

    print(f"  {'=' * 44}")
    _tui_pause()
    return ""


def _tui_search(store: TicketStore) -> str:
    """Run a search and display results inside the TUI.

    Args:
        store: The TicketStore to search.

    Returns:
        A status message string for the main screen.
    """
    print(f"\n  {color.bold('=== Search Tickets ===')}")
    print(f"  {_DIM}Leave blank to skip a filter.{_RESET}\n")

    try:
        kw = input("  Keyword (title/description): ").strip()
        cat = _prompt_select(
            "  Category", [c.value for c in Category], allow_empty=True
        )
        pri = _prompt_select(
            "  Priority", [p.value for p in Priority], allow_empty=True
        )
        stat = _prompt_select(
            "  Status", [s.value for s in Status], allow_empty=True
        )
    except EOFError:
        return ""

    tickets = store.load()
    results = tickets

    if cat and cat in [c.value for c in Category]:
        results = [t for t in results if t.category.value == cat]
    if pri and pri in [p.value for p in Priority]:
        results = [t for t in results if t.priority.value == pri]
    if stat and stat in [s.value for s in Status]:
        results = [t for t in results if t.status.value == stat]
    if kw:
        kw_lower = kw.lower()
        results = [
            t for t in results
            if kw_lower in t.title.lower() or kw_lower in t.description.lower()
        ]

    if not results:
        print(f"\n  {color.yellow('No tickets matched.')}")
    else:
        print()
        _print_ticket_table(results, label="Matched")

    _tui_pause()
    return f"Search returned {len(results)} result(s)." if results else ""


def _tui_report(store: TicketStore, file_arg: Optional[str]) -> str:
    """Run the report command inside the TUI.

    Args:
        store: The TicketStore to report on.
        file_arg: The --file path (passed to cmd_report).

    Returns:
        A status message string for the main screen.
    """
    print()

    class _NS:
        """Minimal namespace to satisfy cmd_report's args interface."""
        file = file_arg

    cmd_report(_NS())  # type: ignore[arg-type]
    _tui_pause()
    return "Report generated."


def _tui_delete(store: TicketStore) -> str:
    """Run the delete flow inside the TUI.

    Args:
        store: The TicketStore to read/write.

    Returns:
        A status message string for the main screen.
    """
    print()
    tickets = store.load()
    if not tickets:
        return color.yellow("No tickets found.")
    try:
        ticket_id = _prompt_select(
            "  Ticket ID to delete",
            [t.id for t in tickets],
            annotations={t.id: t.title for t in tickets},
        )
    except EOFError:
        return ""

    target: Optional[Ticket] = None
    target_index: int = -1
    for i, t in enumerate(tickets):
        if t.id == ticket_id:
            target = t
            target_index = i
            break

    if target is None:
        return color.red(f"No ticket found with ID '{ticket_id}'.")

    print(f"\n  {color.yellow('About to delete:')}")
    print(f"  ID:    {target.id}")
    print(f"  Title: {target.title}")

    try:
        confirm = input("  Are you sure? (y/N): ").strip().lower()
    except EOFError:
        return "Delete cancelled."

    if confirm != "y":
        return "Delete cancelled."

    tickets.pop(target_index)
    store.save(tickets)
    return color.red(f"Ticket {target.id} deleted.")


def cmd_interactive(args: argparse.Namespace) -> None:
    """Launch the persistent interactive terminal UI.

    Clears the screen and presents a live ticket dashboard with
    single-letter command navigation.  Redraws after each action.  The
    project commands operate on the directory-based project store, while
    the legacy ticket commands continue to use the JSON file.

    Args:
        args: Parsed CLI arguments (contains ``file`` and ``projects``).
    """
    store = TicketStore(args.file)
    project_store = ProjectStore(args.projects)
    status_msg = color.green("Welcome! Ready to manage tickets and projects.")

    while True:
        try:
            project_count = len(project_store.list_projects())
            draw_err = _tui_draw(store, status_msg, project_count)
            status_msg = color.red(draw_err) if draw_err else ""

            try:
                cmd = input("\n  > ").strip().lower()
            except EOFError:
                break

            if cmd in ("q", "quit", "exit"):
                print(_CLEAR_SCREEN)
                print("  Goodbye!")
                break
            elif cmd in ("c", "create", "new-project"):
                status_msg = _tui_create_project(project_store)
            elif cmd in ("p", "projects"):
                status_msg = _tui_projects(project_store)
            elif cmd in ("t", "ticket"):
                status_msg = _tui_create_legacy(store)
            elif cmd in ("u", "update"):
                status_msg = _tui_update(store)
            elif cmd in ("v", "view"):
                status_msg = _tui_view(store)
            elif cmd in ("s", "search"):
                status_msg = _tui_search(store)
            elif cmd in ("r", "report"):
                status_msg = _tui_report(store, args.file)
            elif cmd in ("d", "delete"):
                status_msg = _tui_delete(store)
            elif cmd == "":
                continue
            else:
                status_msg = color.yellow(
                    f"Unknown command '{cmd}'. Use C/P/T/U/V/S/R/D/Q."
                )

        except KeyboardInterrupt:
            print(_CLEAR_SCREEN)
            print("  Goodbye!")
            break
        except (BrokenPipeError, OSError):
            break
        except Exception as exc:
            status_msg = color.red(f"Error: {exc}")


def cmd_recurring(args: argparse.Namespace) -> None:
    """Manage recurring ticket definitions.

    Supports adding, listing, pausing, resuming, deleting, and running
    recurring ticket definitions.  The ``--run`` flag checks all active
    definitions against the current time and creates tickets for any
    that are due.

    Args:
        args: Parsed CLI arguments with action flags and optional ``rec_id``.
    """
    definitions = load_recurring()
    templates = load_templates()

    # ---- --add: create a new recurring definition ----
    if args.add:
        if not templates:
            print("Error: no templates found. Create one first with: python helpdesk.py templates --add")
            raise SystemExit(1)

        print("=== Add Recurring Ticket ===\n")
        print(f"  Available templates: {', '.join(sorted(templates))}\n")
        tmpl_name = _prompt_text("Template name").strip().lower()
        if tmpl_name not in templates:
            print(f"Error: unknown template '{tmpl_name}'.")
            raise SystemExit(1)

        while True:
            freq_str = input("Frequency in days (e.g. 7 for weekly): ").strip()
            if freq_str.isdigit() and int(freq_str) > 0:
                frequency_days = int(freq_str)
                break
            print("  Please enter a positive integer.")

        default_start = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        start_input = input(f"Start date [YYYY-MM-DD] (default: {default_start}): ").strip()
        if not start_input:
            start_input = default_start
        try:
            start_date = datetime.strptime(start_input, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            print("Error: invalid date format. Use YYYY-MM-DD.")
            raise SystemExit(1)

        rec_id = uuid.uuid4().hex[:8]
        next_due = start_date.isoformat()

        definition = {
            "id": rec_id,
            "template_name": tmpl_name,
            "frequency_days": frequency_days,
            "last_created": None,
            "next_due": next_due,
            "active": True,
        }
        definitions.append(definition)
        save_recurring(definitions)

        print(f"\n{color.green('Recurring ticket added.')}")
        print(f"  ID:        {rec_id}")
        print(f"  Template:  {tmpl_name}")
        print(f"  Frequency: every {frequency_days} day(s)")
        print(f"  Next due:  {_format_datetime(next_due)}")
        return

    # ---- --pause <id> ----
    if args.pause:
        for defn in definitions:
            if defn["id"] == args.pause:
                if not defn["active"]:
                    print(f"Recurring ticket {args.pause} is already paused.")
                    return
                defn["active"] = False
                save_recurring(definitions)
                print(f"{color.yellow('Paused')} recurring ticket {args.pause}.")
                return
        print(f"Error: no recurring definition with ID '{args.pause}'.")
        raise SystemExit(1)

    # ---- --resume <id> ----
    if args.resume:
        for defn in definitions:
            if defn["id"] == args.resume:
                if defn["active"]:
                    print(f"Recurring ticket {args.resume} is already active.")
                    return
                defn["active"] = True
                save_recurring(definitions)
                print(f"{color.green('Resumed')} recurring ticket {args.resume}.")
                return
        print(f"Error: no recurring definition with ID '{args.resume}'.")
        raise SystemExit(1)

    # ---- --delete <id> ----
    if args.rec_delete:
        for i, defn in enumerate(definitions):
            if defn["id"] == args.rec_delete:
                definitions.pop(i)
                save_recurring(definitions)
                print(f"{color.red('Deleted')} recurring definition {args.rec_delete}.")
                return
        print(f"Error: no recurring definition with ID '{args.rec_delete}'.")
        raise SystemExit(1)

    # ---- --run: create tickets for all due definitions ----
    if args.run:
        store = TicketStore(args.file)
        rules = load_assignment_rules()
        now = datetime.now(timezone.utc)
        created_count = 0
        changed = False
        tickets = store.load()

        for defn in definitions:
            if not defn["active"]:
                continue

            next_due = datetime.fromisoformat(defn["next_due"])
            if next_due > now:
                continue

            tmpl_name = defn["template_name"]
            if tmpl_name not in templates:
                print(
                    f"  {color.yellow('Warning:')} template '{tmpl_name}' "
                    f"not found for recurring {defn['id']}, skipping."
                )
                continue

            tmpl = templates[tmpl_name]
            category = tmpl["category"]
            priority = tmpl["priority"]
            description = tmpl["description"]
            assigned_to = rules.get(category, "")

            title = f"[Recurring] {tmpl_name}"
            ticket = Ticket(
                title=title,
                description=description,
                category=Category(category),
                priority=Priority(priority),
                assigned_to=assigned_to,
            )
            ticket.log_event(
                "created",
                new_value=f"{title} [{category}/{priority}] (recurring:{defn['id']})",
            )
            if assigned_to:
                ticket.log_event("assigned", new_value=assigned_to)

            tickets.append(ticket)

            # Advance next_due forward, skipping any missed intervals
            freq = timedelta(days=defn["frequency_days"])
            new_next = next_due + freq
            while new_next <= now:
                new_next += freq

            defn["last_created"] = now.isoformat()
            defn["next_due"] = new_next.isoformat()
            changed = True
            created_count += 1

            print(
                f"  {color.green('Created')} ticket {color.bold(ticket.id)} "
                f"from '{tmpl_name}' — next due {_format_datetime(new_next.isoformat())}"
            )

        if changed:
            store.save(tickets)
            save_recurring(definitions)

        if created_count == 0:
            print("No recurring tickets are due at this time.")
        else:
            print(f"\n{created_count} recurring ticket(s) created.")
        return

    # ---- --list (default action) ----
    if not definitions:
        print("No recurring ticket definitions. Add one with: python helpdesk.py recurring --add")
        return

    id_w, tmpl_w, freq_w, status_w, next_w, last_w = 10, 20, 10, 10, 20, 20
    raw_width = id_w + tmpl_w + freq_w + status_w + next_w + last_w + 7
    separator = "-" * raw_width

    print(separator)
    if color.enabled:
        print(
            f"{color.bold('ID'):<{id_w}} "
            f"{color.bold('TEMPLATE'):<{tmpl_w}} "
            f"{color.bold('FREQUENCY'):<{freq_w}} "
            f"{color.bold('STATUS'):<{status_w}} "
            f"{color.bold('NEXT DUE'):<{next_w}} "
            f"{color.bold('LAST CREATED')}"
        )
    else:
        print(
            f"{'ID':<{id_w}} "
            f"{'TEMPLATE':<{tmpl_w}} "
            f"{'FREQUENCY':<{freq_w}} "
            f"{'STATUS':<{status_w}} "
            f"{'NEXT DUE':<{next_w}} "
            f"{'LAST CREATED'}"
        )
    print(separator)

    for defn in definitions:
        status_str = "active" if defn["active"] else "paused"
        status_colored = (
            color.green(status_str) if defn["active"]
            else color.yellow(status_str)
        )
        status_padded = _pad_colored(status_colored, status_str, status_w)

        freq_str = f"{defn['frequency_days']}d"
        next_str = _format_datetime(defn["next_due"]) if defn["next_due"] else "—"
        last_str = _format_datetime(defn["last_created"]) if defn["last_created"] else "never"

        # Check if overdue
        if defn["active"] and defn["next_due"]:
            next_dt = datetime.fromisoformat(defn["next_due"])
            if next_dt <= datetime.now(timezone.utc):
                next_str = color.red(next_str + " (DUE)")
                next_str = _pad_colored(
                    next_str,
                    _format_datetime(defn["next_due"]) + " (DUE)",
                    next_w + 6,
                )

        print(
            f"{defn['id']:<{id_w}} "
            f"{_truncate(defn['template_name'], tmpl_w):<{tmpl_w}} "
            f"{freq_str:<{freq_w}} "
            f"{status_padded} "
            f"{next_str:<{next_w}} "
            f"{last_str}"
        )

    print(separator)
    print(f"Total: {len(definitions)} recurring definition(s)")


def cmd_notifications(args: argparse.Namespace) -> None:
    """List recent email notification files from the notifications/ directory.

    Shows the most recent .eml files with filename, size, and
    modification time.

    Args:
        args: Parsed CLI arguments (unused beyond standard flags).
    """
    if not NOTIFICATIONS_DIR.exists():
        print("No notifications directory found. Notifications are created when tickets are created, updated, or breach SLA.")
        return

    eml_files = sorted(NOTIFICATIONS_DIR.glob("*.eml"), key=lambda p: p.stat().st_mtime, reverse=True)

    if not eml_files:
        print("No notification files found.")
        return

    limit = 20
    shown = eml_files[:limit]

    name_w, size_w, date_w = 52, 8, 20
    raw_width = name_w + size_w + date_w + 4
    separator = "-" * raw_width

    print(separator)
    if color.enabled:
        print(
            f"{color.bold('FILE'):<{name_w}} "
            f"{color.bold('SIZE'):<{size_w}} "
            f"{color.bold('DATE')}"
        )
    else:
        print(
            f"{'FILE':<{name_w}} "
            f"{'SIZE':<{size_w}} "
            f"{'DATE'}"
        )
    print(separator)

    for fp in shown:
        stat = fp.stat()
        size = f"{stat.st_size}B"
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        date_str = mtime.strftime("%Y-%m-%d %H:%M UTC")
        print(
            f"{_truncate(fp.name, name_w):<{name_w}} "
            f"{size:<{size_w}} "
            f"{date_str}"
        )

    print(separator)
    total = len(eml_files)
    print(f"Showing {len(shown)} of {total} notification(s)")
    print(f"Directory: {NOTIFICATIONS_DIR.resolve()}")


def cmd_delete(args: argparse.Namespace) -> None:
    """Delete a ticket after user confirmation.

    Args:
        args: Parsed CLI arguments (contains ``id`` and ``file``).
    """
    store = TicketStore(args.file)
    tickets = store.load()

    target: Optional[Ticket] = None
    target_index: int = -1
    for i, ticket in enumerate(tickets):
        if ticket.id == args.id:
            target = ticket
            target_index = i
            break

    if target is None:
        print(f"Error: no ticket found with ID '{args.id}'.")
        raise SystemExit(1)

    print(f"{color.yellow('About to delete ticket:')}")
    print(f"  ID:    {target.id}")
    print(f"  Title: {target.title}")
    confirm = input("Are you sure? (y/N): ").strip().lower()

    if confirm != "y":
        print("Delete cancelled.")
        return

    tickets.pop(target_index)
    store.save(tickets)
    print(f"{color.red('Ticket ' + target.id + ' deleted.')}")


# ---------------------------------------------------------------------------
# Argument parser & entry point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser with all subcommands.

    Returns:
        A fully configured ArgumentParser instance.
    """
    parser = argparse.ArgumentParser(
        prog="helpdesk",
        description="Help Desk Ticket Logger — manage support tickets from the command line.",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="Path to the tickets JSON file (default: tickets.json).",
    )
    parser.add_argument(
        "--projects",
        default=None,
        help="Path to the projects directory (default: projects).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=False,
        help="Disable colored terminal output.",
    )

    subparsers = parser.add_subparsers(
        dest="command",
        title="commands",
        description="Available commands:",
    )

    # create
    sp_create = subparsers.add_parser(
        "create",
        help="Create a new ticket interactively.",
    )
    sp_create.add_argument(
        "--template",
        default=None,
        help="Use a predefined template to pre-fill fields.",
    )
    sp_create.add_argument(
        "--assign",
        default=None,
        help="Override auto-assignment with a specific person or team.",
    )
    sp_create.set_defaults(func=cmd_create)

    # templates
    sp_templates = subparsers.add_parser(
        "templates",
        help="List available ticket templates or add a new one.",
    )
    sp_templates.add_argument(
        "--add",
        action="store_true",
        default=False,
        help="Interactively add a new custom template.",
    )
    sp_templates.set_defaults(func=cmd_templates)

    # list
    sp_list = subparsers.add_parser(
        "list",
        help="List all tickets in a table.",
    )
    sp_list.set_defaults(func=cmd_list)

    # view
    sp_view = subparsers.add_parser(
        "view",
        help="View full details of a ticket.",
    )
    sp_view.add_argument("id", help="The ticket ID to view.")
    sp_view.set_defaults(func=cmd_view)

    # update
    sp_update = subparsers.add_parser(
        "update",
        help="Update a ticket's status, priority, category, or description.",
    )
    sp_update.add_argument("id", help="The ticket ID to update.")
    sp_update.set_defaults(func=cmd_update)

    # search
    sp_search = subparsers.add_parser(
        "search",
        help="Search tickets by category, priority, status, or keyword.",
    )
    sp_search.add_argument(
        "--category",
        choices=[c.value for c in Category],
        help="Filter by category.",
    )
    sp_search.add_argument(
        "--priority",
        choices=[p.value for p in Priority],
        help="Filter by priority.",
    )
    sp_search.add_argument(
        "--status",
        choices=[s.value for s in Status],
        help="Filter by status.",
    )
    sp_search.add_argument(
        "--keyword",
        help="Search title and description (case-insensitive).",
    )
    sp_search.add_argument(
        "--assigned-to",
        default=None,
        help="Filter by assigned person or team (case-insensitive).",
    )
    sp_search.set_defaults(func=cmd_search)

    # report
    sp_report = subparsers.add_parser(
        "report",
        help="Print a summary report of all tickets.",
    )
    sp_report.add_argument(
        "--output",
        default=None,
        help="Custom output path for the markdown report file.",
    )
    sp_report.set_defaults(func=cmd_report)

    # sla
    sp_sla = subparsers.add_parser(
        "sla",
        help="List tickets at-risk or breached against SLA thresholds.",
    )
    sp_sla.set_defaults(func=cmd_sla)

    # export
    sp_export = subparsers.add_parser(
        "export",
        help="Export all tickets to a CSV file.",
    )
    sp_export.add_argument(
        "--output",
        default="tickets_export.csv",
        help="Output CSV file path (default: tickets_export.csv).",
    )
    sp_export.set_defaults(func=cmd_export)

    # recurring
    sp_recurring = subparsers.add_parser(
        "recurring",
        help="Manage recurring ticket definitions.",
    )
    sp_recurring.add_argument(
        "--add",
        action="store_true",
        default=False,
        help="Add a new recurring ticket definition.",
    )
    sp_recurring.add_argument(
        "--list",
        action="store_true",
        default=False,
        dest="rec_list",
        help="List all recurring definitions (default action).",
    )
    sp_recurring.add_argument(
        "--pause",
        default=None,
        metavar="ID",
        help="Pause a recurring definition by ID.",
    )
    sp_recurring.add_argument(
        "--resume",
        default=None,
        metavar="ID",
        help="Resume a paused recurring definition by ID.",
    )
    sp_recurring.add_argument(
        "--delete",
        default=None,
        metavar="ID",
        dest="rec_delete",
        help="Delete a recurring definition by ID.",
    )
    sp_recurring.add_argument(
        "--run",
        action="store_true",
        default=False,
        help="Create tickets for all due recurring definitions.",
    )
    sp_recurring.set_defaults(func=cmd_recurring)

    # notifications
    sp_notifications = subparsers.add_parser(
        "notifications",
        help="List recent email notification files.",
    )
    sp_notifications.set_defaults(func=cmd_notifications)

    # project
    sp_project = subparsers.add_parser(
        "project",
        help="Manage directory-based projects of Markdown tickets.",
        description=(
            "Create, list, search, and view projects. Each project is a "
            "directory containing one Markdown file per ticket or update."
        ),
    )
    sp_project.set_defaults(func=cmd_project)
    project_sub = sp_project.add_subparsers(
        dest="project_command",
        title="project commands",
    )

    project_list = project_sub.add_parser(
        "list",
        help="List all projects (default when no action is given).",
    )
    project_list.set_defaults(func=cmd_project)

    project_create = project_sub.add_parser(
        "create",
        help="Create a project directory and its opening ticket.",
    )
    project_create.set_defaults(func=cmd_project)

    project_view = project_sub.add_parser(
        "view",
        help="Print every ticket in a project, collated in order.",
    )
    project_view.add_argument("slug", help="The project directory name.")
    project_view.set_defaults(func=cmd_project)

    project_search = project_sub.add_parser(
        "search",
        help="Search all project files with a regular expression.",
    )
    project_search.add_argument("pattern", help="Python regular expression.")
    project_search.set_defaults(func=cmd_project)

    project_add = project_sub.add_parser(
        "add",
        help="Add a new ticket file to an existing project.",
        description=(
            "Add a ticket to an existing project. Category and priority "
            "inherit from the project's opening ticket unless overridden."
        ),
    )
    project_add.add_argument("slug", help="The project directory name.")
    project_add.add_argument(
        "--category",
        choices=[c.value for c in Category],
        help="Category for the new ticket (default: inherited from the project).",
    )
    project_add.add_argument(
        "--priority",
        choices=[p.value for p in Priority],
        help="Priority for the new ticket (default: inherited from the project).",
    )
    project_add.set_defaults(func=cmd_project)

    # interactive
    sp_interactive = subparsers.add_parser(
        "interactive",
        help="Launch the persistent interactive ticket/project UI.",
    )
    sp_interactive.set_defaults(func=cmd_interactive)

    # dashboard
    sp_dashboard = subparsers.add_parser(
        "dashboard",
        help="Start a local web dashboard on port 8080.",
    )
    sp_dashboard.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to serve the dashboard on (default: 8080).",
    )
    sp_dashboard.set_defaults(func=cmd_dashboard)

    # delete
    sp_delete = subparsers.add_parser(
        "delete",
        help="Delete a ticket (with confirmation).",
    )
    sp_delete.add_argument("id", help="The ticket ID to delete.")
    sp_delete.set_defaults(func=cmd_delete)

    return parser


def main() -> None:
    """Parse arguments and dispatch to the appropriate command handler."""
    parser = build_parser()
    args = parser.parse_args()

    # Disable color when explicitly requested, when stdout is not a TTY
    # (e.g. piped to a file), or when the NO_COLOR env var is set.
    if args.no_color or not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        color.enabled = False

    if args.command is None:
        # With no subcommand, drop straight into the interactive UI instead of
        # printing usage.  ``--help`` still exits with the usage statement
        # because argparse handles it before this point.
        args.func = cmd_interactive

    args.func(args)


if __name__ == "__main__":
    main()
