# vis-lang-python

A native Rust extension for Python projects in Vis. It uses the project’s
interpreter and runs tools in the session jail. Supports macOS, Linux and
Windows on x64 and ARM64.

## Use

Install with `vis-agent extension install Blockether/vis-lang-python`.
Review the file permissions and reload extensions. Use Python 3.12 or newer.
Install Ruff, pytest and coverage in the project environment for the tools you use.

```python
print((await py.check(paths=["src"]))["text"])
print((await py.run_tests(paths=["tests"], coverage=True))["text"])
await py.repl_eval("answer = 6 * 7")
print((await py.repl_eval("answer"))["text"])
await py.repl_stop()
```

`py.format(paths=["src"])` formats files with Ruff. Add `dry=True` to preview
without writing, or pass `source` instead of `paths` to format text in memory.
`py.check` runs Ruff and one installed project type checker without applying fixes.
Results keep their fields and provide a printable `text` summary.

`py.affected()` reports the gateway's dirty paths relative to the session root,
including untracked files, deletions and both sides of renames. It returns a
revision, sequence and `complete` flag. `py.watch_changes(revision=revision,
timeout=1)` waits up to `timeout` seconds for changes since a snapshot. A timeout keeps the revision.

`py.run_tests(affected=True)` follows imports through simple local modules to
pytest files in the root or `tests/`. The summary lists selected files or says
why pytest used full discovery, for example dynamic imports, plugins, packages,
configuration changes, deleted files or no matching tests.
Do not combine `affected=True` with paths or a keyword filter. Empty discovery,
a nonzero pytest exit or changes detected during a run make `is_passed` false.
Without a complete snapshot, regular runs report pytest's result as unverified;
`affected=True` cannot pass. For the original JSON, call
`await py.read_coverage(report=result["coverage"]["report"])`. The handle is
private to the session and its worker. The worker keeps up to 16 reports,
32 MiB total. A larger report returns a summary without a handle.

The first Vis block that uses a Python work tool warms the REPL in a recognized
Python project. Elsewhere, call `py.repl_start()` first. `(await py.repl_status())["state"]`
reports `warming`, `ready`, `busy` or `stopped`.
Each project keeps its own globals between calls. Before evaluation the REPL
checks which loaded module paths changed. It reports matches in `output` and
leaves the modules and change history alone. `py.repl_refresh()` reloads
one loaded source module changed since the first eval or last successful
refresh, including edits committed or restored by Git. To refresh
several modules or paths not in the snapshot, pass loaded module names in
dependency order, such as `py.repl_refresh(modules=["pkg.model", "pkg.app"])`.
Existing `from` imports and instances can still point to old code. Refresh runs
module code with fresh names. A failed batch restores the requested modules’
bindings, not object mutations, new imports or external side effects. If you
need a clean interpreter, confirm the loss of globals before calling
`py.repl_stop()` and `py.repl_start()`; refresh never restarts it.

Edit hooks
check changed files, apply structural repairs only after a successful parse,
and report remaining syntax errors.

Dependency installation is **off by default**. See [tool selection](docs/toolchain.md)
for the global opt-in and upgrade behavior.

## Build and test

```sh
cargo test --locked -j2
cargo build --locked -j2 --release
target/release/vis-lang-python manifest --check
```

For an end-to-end run, install the build in an isolated `VIS_HOME` with a
session runtime, then run `python3 tests/mcp_repl.py` with Vis, uv and Ruff on PATH.
