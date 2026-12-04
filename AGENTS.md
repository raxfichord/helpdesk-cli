# AGENTS.md

Guidelines for LLM/agent changes in this repository.

## Project basics

- Main application: `helpdesk.py` (single-file CLI/TUI, Python stdlib only).
- Tests: `tests/` (run with `python -m unittest discover -s tests`).
- Keep changes compatible with Python 3.9+ and avoid adding external dependencies.
- Update `README.md` and tests when user-visible behavior changes.

## TUI interaction rules

These rules apply to the interactive terminal UI and to CLI prompts that ask the
user to choose from a fixed list.

### List/choice selection

- New menus and list prompts **must** accept the shortest unique prefix,
  case-insensitively, starting from the first character.
- An exact value must win over a longer value that merely shares the same
  prefix (for example, `a` selects `a`, not `ab`).
- Pressing Enter on a blank entry may keep a documented default or skip an
  optional filter; this must be explicit in the prompt.
- Do not add new raw `input()` loops for fixed-choice selections. Reuse the
  existing helpers:
  - `_prompt_choice(...)` for simple value lists (status/priority/category/etc.).
  - `_prompt_select(...)` when you need annotations/context, empty selection,
    or custom defaults.
  - `_resolve_select(...)` / `_select_matches(...)` for matching logic.

### Live TTY behavior

- On a TTY, selection prompts should read keys live and redraw as the user
  types.
- The typed prefix must be highlighted in matching choices (reverse video when
  color is enabled) so users can see how the list is narrowing.
- Show only matching choices when a prefix is entered; show a clear “no
  matches” state when nothing matches.
- Enter should accept only when the input resolves to one choice (or an allowed
  default/empty value). Ambiguous or invalid input should not be accepted.
- Support Backspace to edit the prefix and Esc/EOF to cancel (preserve existing
  EOF handling in the caller).

### Non-TTY fallback

- Every interactive selection must still work when stdin is not a TTY (piped or
  scripted input).
- The fallback should accept the same prefix-matching rules as the live prompt.
- For ambiguous input, print a clear message listing matching options. For
  invalid input, print the allowed choices.

### IDs and annotated choices

- When prompting for a record ID (ticket ID, etc.), display helpful context such
  as the title/summary alongside the ID when available.
- The same shortest-unique-prefix and highlighting rules apply to IDs.

## Text editing prompts

- Description edits should be pre-populated with the current text so users can
  make small in-place fixes.
- Prefer launching the user's editor (`$VISUAL`/`$EDITOR`, with sensible
  fallbacks) when attached to a TTY; keep a line-oriented fallback for non-TTY
  use.
- Leaving the text unchanged or empty should keep the original value unless the
  prompt’s documented behavior says otherwise.

## Verification

- Run `python -m unittest discover -s tests` before finishing.
- Add or update tests for prompt/selection behavior, including prefix matching,
  ambiguity, defaults/empty selection, and non-TTY fallback. For live-key TUI
  behavior, mock `_tui_read_key()`/stdin as existing tests do.
