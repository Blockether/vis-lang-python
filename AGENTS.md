# vis-lang-python guidance

Python formatting, lint, tests and REPL for Vis.

## Invariants

- Only `extension.py` mentions Vis. No JVM, local parser or tree-sitter.
- Keep one REPL per project across sandbox restarts (`test_repl.py`); never replace a live REPL. It ends on `stop`, at session end, or after `VIS_LANG_IDLE_S` seconds with no request (`test_repl.py`).

## Decide

- Change a result shape -> extend `vis-lang-interface`; do not add a local shape. Bump both versions.
- Run a tool -> use project ruff, pytest and Python; bundled ruff can be a fallback. Never silently test with extension Python (`test_pytest_tool.py`).
- Export a method -> set an explicit Activity presentation with a capitalized English label.

## Commands

- Format and lint -> ruff.
- Test -> `vis-agent python -m pytest tests -q`.
