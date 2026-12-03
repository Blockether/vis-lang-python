# vis-lang-python

Python tools for [Vis](https://github.com/Blockether/vis): Ruff formatting and lint, pytest runs
and a managed project REPL. Tests and the REPL use your project's interpreter.

## Install

```bash
vis-agent extension install blockether/vis-lang-python --global --trust
```

Use Vis 0.8.0 or later. Install pytest in each project you test. The extension supplies Ruff
when neither the project environment nor `PATH` has it.

## Runtimes

Use `vis-agent set runtime python` or `vis-agent set runtime babashka` before installation.
Vis installs the implementation for that runtime. In Babashka, call the same tools with
Clojure names, for example `(py/run-tests {:paths ["tests"] :coverage true})`.

The Babashka implementation needs `uv` on `PATH`. It uses a separate CPython for the
backend, not Vis Python. Tests and REPL code run inside the Vis jail. The Python
edit hooks are available only in the Python runtime.

## Use in `py3`

| Tool | Purpose |
| --- | --- |
| `py.format_code` | Format files with Ruff. Set `is_written=True` to write the changes. |
| `py.lint_code` | Run `ruff check` and report rule codes. |
| `py.run_tests` | Run pytest. Set `coverage=True` to report line and branch coverage and gaps. |
| `py.repl_start` | Install project dependencies and start a REPL. |
| `py.repl_status` | Check if the project's REPL is active. |
| `py.repl_eval` | Evaluate Python in the active REPL. Variables stay available between calls. |
| `py.repl_stop` | Stop the project's REPL. |

In a Vis session, run this in `py3`:

```python
await py.run_tests(["tests"], coverage=True)
```

Edit hooks check Python files and repair structural errors when safe. See the
[Python toolchain reference](docs/toolchain.md) for dependency installation, REPL behavior and
syntax checks. Results follow the [language contract](https://github.com/Blockether/vis-lang-interface).

## From your code

In a synchronous Vis extension callback, lint a Python snippet and use the diagnostics:

```python
from blockether import vis

result = vis.tools.py.lint_code(source="import os\n")
print(result.diagnostics)
```

## Configuration

To run tests and the REPL in a shared environment, set this in the project's `vis.yml`:

```yaml
python:
  environment: shared
```

In the Python runtime, this selects Vis shared Python packages. In Babashka, uv
creates a separate Python 3.12 environment in the extension state directory.
Projects that select `shared` reuse that environment and its packages. They do
not use Vis Python. Start the REPL to install the project's declared dependencies
before you run tests. Add pytest and, for coverage, coverage.py to those dependencies.

## Development

```bash
vis-agent python -m pytest tests -q
cd babashka && bb test
```

To check the schema, set `VIS_CONTRACT_DIR` to the Vis schema directory. Run
`uv run --with pytest --with jsonschema pytest tests/test_contract.py -q` from this package.

The repair port and its regression corpus come from `clj-parinferish` under the MIT License.
See [NOTICE](NOTICE).
