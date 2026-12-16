# Project tools

The worker looks for a project environment in `.venv` or `venv`. Keep Ruff and
pytest there to match CI. Coverage uses the project’s `coverage` package.
The REPL executes code in a persistent project interpreter, not the Vis session
interpreter. It exits after 900 seconds of inactivity by default. The first
block that uses `py.check`, `py.format`, `py.run_tests` or `py.repl_eval`
warms it when the workspace has a Python project marker. Status and stop do not
start it. Warm-up never installs packages and does not replace a live interpreter.

`py.check(paths=...)` runs Ruff, then one installed type checker: Pyright,
mypy or ty. A configured checker takes priority. Project binaries in `.venv`,
`venv` or `node_modules/.bin` are preferred; a configured checker may also come
from PATH. `py.check(source=...)` only runs Ruff. Ruff fixes are off even if the
project enables them. `chosen_by` names the checker or says why type checking
was skipped.

The global extension setting `sync_dependencies` defaults to `false`.
Enable it only for projects you trust. With it enabled, an explicit `py.repl_start()` can run
Poetry or uv when dependency files change. Poetry projects use `poetry install`;
uv projects use `uv sync`. Read the REPL start result’s `detail` for failures.

To update dependencies within the project’s constraints, first stop the REPL,
then call `py.repl_start(upgrade=True)`. This can update the lockfile. The worker
rejects upgrades while a REPL is live or while synchronization is off.
