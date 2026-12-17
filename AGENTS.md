# vis-lang-python guidance

- Keep tool and hook logic in Rust. `src/repl_driver.py` runs inside the project interpreter.
- Share result shapes and jailed tool execution through `vis-lang` in Vis.
- Keep one REPL per project. Never replace a live interpreter. Test via `tests/mcp_repl.py`.
- Use project Ruff, pytest and Python. A missing ruff, pytest or coverage goes into the
  project's interpreter (venv, uv, Poetry, else the user site). Project dependencies sync only
  with the `sync_dependencies` opt-in.
- Validate repair rules against `tests/fixtures/repair_corpus.json`. Do not change expected repairs to pass a test.
- Run `cargo fmt --all -- --check`, `cargo test --locked -j2` and `cargo clippy --locked -j2 --all-targets -- -D warnings`.
- After tool changes run `cargo run --locked -j2 -- manifest` and commit `vis-extension.json`.
