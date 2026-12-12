# Project tools

The worker looks for a project environment in `.venv` or `venv`. Keep Ruff and
pytest there to match CI. Coverage uses the project’s `coverage` package.
The REPL executes code in a persistent project interpreter, not the Vis session
interpreter. It exits after 900 seconds of inactivity by default.

The global extension setting `sync_dependencies` defaults to `false`.
Enable it only for projects you trust. With it enabled, the worker can run
Poetry or uv when dependency files change. Poetry projects use `poetry install`;
uv projects use `uv sync`. Read the REPL start result’s `detail` for failures.

To update dependencies within the project’s constraints, first stop the REPL,
then call `py.repl_start(upgrade=True)`. This can update the lockfile. The worker
rejects upgrades while a REPL is live or while synchronization is off.
