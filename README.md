# vis-lang-python

A native Rust extension for Python projects in Vis. It uses the project’s
interpreter and runs tools in the session jail. Supports macOS, Linux and
Windows on x64 and ARM64.

## Use

Install with `vis-agent extension install Blockether/vis-lang-python`.
Review the file permissions and reload extensions. Use Python 3.12 or newer.
Install Ruff, pytest and coverage in the project environment for the tools you use.

```python
print(await py.lint_code(paths=["src"]))
print(await py.run_tests(paths=["tests"], coverage=True))
print(await py.repl_start())
print(await py.repl_eval("answer = 6 * 7"))
print(await py.repl_eval("answer"))
await py.repl_stop()
```

`py.format_code` formats code with Ruff. `py.repl_status` checks for a live
interpreter. Each project keeps its own globals between calls. Edit hooks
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
