# Preface (A note from The Forker)

This project was forked by me, Rax Fichord, and then hacked to pieces.
Mohammed, I'm sorry for mangling your nice project.  

It is my intention, if I follow through, to add features that simplify
management of multiple long-duration projects.  The original application design
has features I can use from the terminals in which I live my life. Additional
features that I would like to add (and I will update this list, removing them
as I implement them), are:

    * Changing the Description field to be full document instead of a line.
      (Hence the usefulness of a directory.)
    * Adding note text for each update. (you probably already figured this
      out.)
    * Ability to review the entire project history in sequence with single
      command, (eg. collated and piped to less)

I do not work with a team so team features will not be added. I'll try to
include a note about that to my LLM dev team and maybe that can keep the 
team stuff updated.

It is extremely likely that I will use OpenCode's Big Pickle, Anthropic's
Claude, or other "AI" tools for working with code. If you don't like LLM
generated code, this project probably won't be something you would like.

I expect to die in obscurity and I'm OK with that.

# helpdesk-cli

A command-line tool for managing IT support tickets. Think of it like a simplified version of ServiceNow or WebTMA that runs entirely in your terminal. You can create tickets, assign them to teams, track whether they're being resolved fast enough, and generate reports showing how your help desk is performing.

The whole thing runs on Python's standard library. No packages to install, no database to set up, no server to configure. Just clone it and run it.

## Why I Built This

I work as a campus support intern where I use ticketing systems every day to log and track work orders. I wanted to understand how these systems actually work under the hood, so I built one from scratch. The categories I used (hardware, software, network, AV equipment, accounts) are the same ones I'd triage in a real IT support role.

## What It Can Do

**The basics** work like any ticketing system. You create a ticket, give it a title and description, pick a category and priority, and the tool saves it to a local JSON file. You can list all your tickets, view one in detail, update its status, search with filters, or delete it.

**Templates** save you time on repeat issues. Instead of typing out the same printer problem description every week, you pick the "printer" template and just fill in the blanks (model, location, what's wrong). There are five built-in templates and you can add your own.

**Auto-assignment** routes tickets to the right team automatically. When you create a hardware ticket, it gets assigned to "Hardware Team." Network tickets go to "Network Admin." These rules live in a simple JSON config file you can edit.

**SLA tracking** tells you if tickets are being handled fast enough. Each priority level has a time limit: critical tickets need attention within 4 hours, high within 8, medium within 24, low within 72. The tool checks every ticket against these thresholds and flags anything that's overdue or getting close.

**Audit history** logs every change. When a ticket is created, updated, reassigned, or closed, the tool records what changed, what the old value was, and when it happened. You can see the full timeline by viewing any ticket.

**Reports** give you the big picture. Run the report command and you get a summary showing total tickets, how many are open or closed, average resolution time, SLA compliance percentage, and which categories are generating the most work. It prints to the terminal and also saves a clean markdown file you could paste into an email or a wiki.

**CSV export** lets you pull your data into Excel or Google Sheets for further analysis.

**Recurring tickets** handle scheduled maintenance. If you need to check projector bulbs every 30 days, set it up once and the tool creates a new ticket automatically when it's due. You can pause, resume, or delete recurring definitions anytime.

**Email notifications** are generated as .eml files whenever a ticket is created, updated, or breaches its SLA. The tool doesn't actually send emails (there's no mail server), but it builds properly formatted MIME messages that demonstrate the notification pipeline.

**Web dashboard** gives you a browser-based view of everything. Run `python helpdesk.py dashboard` and open localhost:8080. You'll see summary stats at the top, a filterable ticket table, and a bar chart showing tickets by category. It refreshes every 30 seconds.

**Interactive mode** turns your terminal into a live dashboard. It shows your ticket stats and a table of recent tickets, and you navigate with single-key commands: C to create a project, P to search projects, T to create a legacy ticket, U to update, S to search, R to run a report, Q to quit.

All of the terminal output is color-coded. Critical and overdue items show up in red, warnings in yellow, resolved tickets in green. If your terminal doesn't support colors or you're piping output to a file, use the `--no-color` flag.

**Choosing from a list** only requires the shortest unique prefix. For
example, when choosing a priority from `low, medium, high, critical`, type `c`
for critical. Ticket IDs and other lists narrow the same way: `2` selects
`2aaa4b66`, while the `ab…` IDs need `ab2` or `ab4` to disambiguate. As you
type, the matching items are redrawn with the typed prefix highlighted (when
color is enabled); press Enter to accept. Typing the full value always works.

**Editing text** in any prompt uses GNU readline line editing through the
standard-library `readline` module, so no extra packages are needed. Move with
Left/Right or Ctrl-B/Ctrl-F, jump with Home/End or Ctrl-A/Ctrl-E, and edit with
Backspace/Delete, Ctrl-U (kill to start), Ctrl-K (kill to end), or Ctrl-W (kill
the previous word). Alt-B/Alt-F move by word, Ctrl-Y yanks killed text, and
Ctrl-T transposes characters. Your `~/.inputrc` bindings are respected. The
live list-selection prompt supports the same cursor movements for its typed
prefix.

## Projects (directory-based tickets)

The original application keeps every ticket in one `tickets.json` file. The
project store is an additive, file-oriented alternative for long-running work.
Each project is a directory below `projects/`, and each ticket or update is a
separate, human-editable Markdown file.

```
projects/
  network-outage-building-a/
    20261203T084500Z-a1b2c3d4.md    # opening ticket
    20261204T131500Z-e5f6a7b8.md    # later update
  printer-jam-3rd-floor/
    20261203T101000Z-c9d0e1f2.md
```

Every ticket file has a small metadata header followed by the full description:

```
# Network outage in building A

ID: a1b2c3d4
Category: network
Priority: critical
Status: open
Assigned: Network Admin
Created: 2026-12-03T08:45:00+00:00
Updated: 2026-12-03T08:45:00+00:00

---

Building A switch is down.
Users cannot reach the VPN.
```

Creating a project prompts for a brief project description, derives a unique
directory name from it (maximum ~30 characters, no whitespace), and shows that
name for editing before anything is written. Edited names are validated for
legal characters, length, and uniqueness. The opening ticket's description then
opens in your preferred editor (`$VISUAL`, then `$EDITOR`, falling back to
`nano`, `vim`, or `vi`), pre-filled with the brief description so you can expand
it into the full document. Save and quit to continue; leaving the text unchanged
uses the brief description as written.

Without an editor (or when input is piped), the line-oriented prompt is used
instead. Descriptions can span multiple lines; finish the input with a line
containing only `.`.

### Adding tickets to an existing project

New tickets inherit the category and priority of the project's opening ticket,
so a routine update only asks for a title and description. The inherited values
are printed after the description instead of prompting:

```
=== New Ticket in network-outage-building-a ===

  Ticket title: Replaced the uplink cable
  Ticket description (finish with a line containing only '.'):
  | Cable between switches 3 and 4 was faulty.
  | .
  Category: network (inherited from project)
  Priority: critical (inherited from project)
```

To use different values, either pass `--category` / `--priority` on the command
line, press `C` in the TUI project viewer for a custom ticket (Enter keeps the
inherited value), or change them after creation with `U`.

### Project search and viewer in the TUI

Press `P` in interactive mode to search. Enter a Python regular expression
(blank lists all projects) and the TUI searches every file in every project.
Each result shows the project directory and filename, plus up to two matching
lines for context. Select a result with the arrow keys and press Enter to open
that project.

The project viewer collates every ticket in the project in creation order, with
spacing and a visible header for each ticket. Use the arrow keys to select a
ticket header; press Enter to open that ticket's original file in `$VISUAL` or
`$EDITOR` (falling back to `nano`, `vim`, or `vi`). The viewer also supports:

| Key | Action |
|-----|--------|
| `↑` / `↓` | Select the previous/next ticket header |
| `Enter` / `E` | Edit the selected ticket file in your editor |
| `N` | Create a new ticket, inheriting the project's category/priority |
| `C` | Create a new ticket and choose category/priority (Enter keeps inherited) |
| `U` | Update the selected ticket's status, priority, category, or description |
| `PgUp` / `PgDn` | Scroll the collated document |
| `Q` / `Esc` | Return to the project list/search |

The project menu is shown at the end of the collated document. In interactive
mode, `C` creates a new project, `P` opens project search, and `T` creates a
ticket in the legacy JSON store.

When `U` edits a description, your editor opens pre-populated with the current
text, so you can fix a typo or continue a sentence in place. Save and quit to
apply the change; leaving the text unchanged keeps the original. When no
editor is available (or input is piped), the line-oriented prompt is used
instead.

### Project commands

Projects are also available without the TUI:

```bash
python helpdesk.py project                 # list projects
python helpdesk.py project create          # create a project + opening ticket
python helpdesk.py project view <slug>     # print a collated project history
python helpdesk.py project search <regex>  # search every project file
python helpdesk.py project add <slug>      # add an update ticket to a project
python helpdesk.py project add <slug> --category software --priority high
```

`project add` inherits category and priority from the opening ticket; use
`--category` and/or `--priority` to override either value.

Use `--projects DIR` before any command to point at a different projects
directory (default: `./projects`).

## Getting Started

You need Python 3.9 or newer. That's it.

```bash
git clone https://github.com/fadhilmohammed/helpdesk-cli.git
cd helpdesk-cli
python helpdesk.py
```

Running with no arguments launches the interactive terminal UI. Use
`python helpdesk.py --help` to see the full command list without starting it.

No pip install, no virtual environment, no setup script.

## Quick Examples

Launch the interactive UI:

```
$ python helpdesk.py
```

Create a ticket:

```
$ python helpdesk.py create

=== Create a New Ticket ===

Title: Printer jam on 3rd floor
Description: HP LaserJet in room 310 has recurring paper jams
Category [hardware, software, network, av-equipment, account, other]: hardware
Priority [low, medium, high, critical]: high

Ticket created successfully.
  ID:       a1b2c3d4
  Title:    Printer jam on 3rd floor
  Assigned: Hardware Team
  Status:   open
  Created:  2026-04-13 18:30 UTC
```

Create one from a template (fills in the category and priority for you):

```
$ python helpdesk.py create --template printer

Title: Broken printer in lobby

  Printer model: HP LaserJet Pro
  Location: Main lobby, 1st floor
  Issue: Paper jam every 5 pages

Ticket created successfully.
  ID:       e5f6a7b8
  Assigned: Hardware Team
```

List all tickets:

```
$ python helpdesk.py list

ID         TITLE                          CATEGORY       PRIORITY   STATUS        CREATED
a1b2c3d4   Printer jam on 3rd floor       hardware       high       open          2026-04-13 18:30 UTC
e5f6a7b8   VPN disconnects randomly       network        critical   open          2026-04-13 17:15 UTC
c9d0e1f2   Outlook not syncing            software       medium     in-progress   2026-04-13 16:00 UTC
```

Search with filters (they stack, so you can combine them):

```
$ python helpdesk.py search --priority high --status open
$ python helpdesk.py search --keyword vpn
$ python helpdesk.py search --category network --priority critical
```

Check SLA status:

```
$ python helpdesk.py sla

ID         TITLE                          PRIORITY   SLA        ELAPSED
8b4b1b08   Laptop won't boot              critical   breached   6.0h / 4h
076ee257   Conference room B audio        high       breached   15.0h / 8h
```

Run a report:

```
$ python helpdesk.py report

  HELP DESK SUMMARY REPORT  (2026-04-14)

  Total tickets: 10

  Tickets by Status:
    open             4  ####
    in-progress      1  #
    resolved         2  ##
    closed           3  ###

  Avg resolution time: 5h 12m
  SLA compliance:      80% (4/5)

  Report saved to report_2026-04-14.md
```

Export to CSV:

```
$ python helpdesk.py export
Exported 10 ticket(s) to tickets_export.csv
```

Set up a recurring ticket:

```
$ python helpdesk.py recurring --add     # walks you through it
$ python helpdesk.py recurring --run     # creates any tickets that are due
$ python helpdesk.py recurring           # shows all recurring definitions
```

Create a directory-based project:

```
$ python helpdesk.py project create
  Brief project description: Network outage in building A
  Project directory [network-outage-in-building-a]:
  Ticket title [Network outage in building A]:
  Ticket description: opening nano with the brief description pre-filled
  (save and quit to continue)
  Category [hardware, software, network, av-equipment, account, other]: network
  Priority [low, medium, high, critical]: critical

Project created successfully.
  Directory: projects/network-outage-in-building-a
  Tickets:   1
```

Add an update, then review the whole project:

```
$ python helpdesk.py project add network-outage-in-building-a
$ python helpdesk.py project view network-outage-in-building-a
$ python helpdesk.py project search 'vpn|switch'
```

Launch the web dashboard:

```
$ python helpdesk.py dashboard
Dashboard running at http://127.0.0.1:8080 — press Ctrl+C to stop
```

Launch interactive terminal mode:

```
$ python helpdesk.py interactive
```

## All Commands

| Command | What it does |
|---------|-------------|
| `create` | Make a new ticket (add `--template name` to use a template) |
| `list` | Show all tickets in a table |
| `view <id>` | See full details and history for one ticket |
| `update <id>` | Change a ticket's status, priority, category, or description |
| `delete <id>` | Remove a ticket (asks for confirmation) |
| `search` | Find tickets by category, priority, status, or keyword |
| `report` | Generate a summary with stats and save a markdown file |
| `sla` | Show tickets that are overdue or at risk |
| `export` | Save all tickets to a CSV file |
| `templates` | List available templates (add `--add` to make a new one) |
| `recurring` | Manage scheduled tickets (`--add`, `--run`, `--pause`, `--resume`, `--delete`) |
| `notifications` | List generated email notification files |
| `project` | Manage directory-based projects (`list`, `create`, `view`, `search`, `add`) |
| `dashboard` | Open a web dashboard in your browser |
| `interactive` | Launch full-screen terminal mode |

Add `--no-color` before any command to disable colored output. Add `--file path.json` to use a different ticket data file. Add `--projects DIR` to use a different project store.

## How It Works

All your ticket data lives in a single `tickets.json` file. When you create or update a ticket, the tool reads the file, makes the change, and writes it back. There's no database, no server running in the background, no complicated setup.

I chose JSON over SQLite because you can open the file and actually read your data. It's just formatted text. You can copy one file to back up your entire ticket history, or email it to someone, or put it in version control.

The trade-off is that this approach reads and writes the whole file on every operation. For a personal tool or a small team handling hundreds of tickets, that's totally fine. If you needed thousands of concurrent users, you'd swap in SQLite (which is also in the standard library, so it would still require zero external packages).

Templates and assignment rules are stored in their own JSON files (`templates.json` and `assignment_rules.json`). You can edit these by hand or use the built-in commands.

Projects are stored separately as directories of Markdown files below
`projects/`. That store is independent of `tickets.json`, so the existing
list/report/SLA commands continue to operate on the JSON ticket file while the
project commands and TUI operate on the project directories.

The web dashboard works by starting a tiny HTTP server using Python's built-in `http.server` module. It generates the entire HTML page on the fly from your ticket data. No frontend framework, no npm, no build step.

Email notifications are built using Python's `email.mime` module, which creates properly structured MIME messages. They're saved as `.eml` files that you can open in any email client to see what they'd look like if they were actually sent.

## Project Files

```
helpdesk-cli/
  helpdesk.py            # all the code (single file)
  templates.json         # predefined ticket templates
  assignment_rules.json  # which team gets which category
  tickets.json           # your ticket data (created when you make your first ticket)
  projects/              # directory-based projects (created when you make one)
  recurring.json         # recurring ticket schedules (created when you add one)
  notifications/         # generated .eml files (created automatically)
  report_*.md            # generated reports
```

## How Projects Are Stored

A project is just a directory below `projects/`. Every `.md` file in that
directory is treated as one ticket or update. Files are sorted by their
`Created` metadata, so the opening ticket appears first and later updates
follow in chronological order.

Because the files are ordinary Markdown, you can edit them in any editor, grep
them, commit them to version control, or share a single project directory. The
TUI's project viewer uses `$VISUAL` or `$EDITOR` to open the selected file; if
neither is set it tries `nano`, `vim`, then `vi`.

## Tests

The project store and TUI helper logic have standard-library tests:

```bash
python -m unittest discover -s tests
```

## Ticket Fields

Every ticket has these fields:

| Field | What it is |
|-------|-----------|
| id | An auto-generated 8-character code (like `a1b2c3d4`) |
| title | A short summary of the issue |
| description | The full details of what's wrong |
| category | One of: hardware, software, network, av-equipment, account, other |
| priority | One of: low, medium, high, critical |
| status | One of: open, in-progress, resolved, closed |
| assigned_to | The team or person assigned (auto-filled based on category) |
| created_at | When the ticket was created |
| updated_at | When it was last changed |
| history | A log of every change that's been made |

## What I'd Build Next

If I were to keep developing this, here's where I'd go:

Replacing the JSON file with SQLite would let multiple people use the tool at the same time without stepping on each other's data. SQLite is already in Python's standard library, so it wouldn't add any dependencies.

Adding a REST API using Python's built-in HTTP server would let other tools create and update tickets over the network instead of only through the command line.

Connecting to a real SMTP server would let the tool actually send the email notifications it currently generates as files.

Adding webhook support for Slack or Teams would let the tool post alerts to a chat channel when a ticket is created or breaches its SLA.

Building a kanban board view in the web dashboard would give you a drag-and-drop interface for moving tickets between columns.

## Built With

Python 3.9+ standard library only. No external packages.

The specific modules used: `argparse` for the CLI, `dataclasses` for the data model, `json` for storage, `csv` for exports, `http.server` for the web dashboard, `email.mime` for notifications, `uuid` for ticket IDs, `datetime` for timestamps and SLA math, `re` for project search, `pathlib` for project directories, `subprocess`/`shlex` for launching your editor, `readline` for line editing, `termios`/`tty` for TUI key handling, and ANSI escape codes for terminal colors.

## License

MIT
