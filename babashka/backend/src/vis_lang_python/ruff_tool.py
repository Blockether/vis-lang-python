"""Formatting and lint through ruff.

The project's own ruff wins: a checkout that pins a ruff version formats the
same way here as it does in its CI. When the project has none, the copy this
extension installs is used, so the tools still work in a bare directory.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from vis_lang_interface import (
    Diagnostic,
    FormatResult,
    LintResult,
    line_changes,
    process,
)

from vis_lang_python.caches import uv_cache, uv_interpreters

SUFFIXES = (".py", ".pyi")
INSTALL_HINT = "install it with `pip install ruff`, or add it to the project."
# Ruff reports no severity. These families are real defects rather than style:
# E9 is a syntax error, F6/F7/F8 are broken or undefined code.
ERROR_PREFIXES = ("E9", "F6", "F7", "F8")
# Ruff names a syntax error this way instead of giving it a rule code.
SYNTAX_ERROR = "invalid-syntax"
# Ruff calls text read on stdin `-`; findings for it are reported under this name.
STDIN = "<stdin>"
# The ruff that uv fetches when no other is installed, as pyproject.toml requires.
UV_RUFF = "ruff>=0.14"
_FIND_RUFF = "from ruff.__main__ import find_ruff_bin; print(find_ruff_bin())"
_uv_ruff = []


def ruff_path(root):
    """The ruff to run for `root`: the project's first, then this extension's.

    Raises:
        ToolMissing: No ruff is installed anywhere this extension can see.
    """
    for candidate in (".venv/bin/ruff", "venv/bin/ruff"):
        local = Path(root) / candidate
        if local.is_file():
            return str(local)
    found = shutil.which("ruff")
    if found:
        return found
    try:
        from ruff.__main__ import find_ruff_bin

        return str(find_ruff_bin())
    except (ImportError, FileNotFoundError):
        pass
    return uv_ruff(root) or process.tool_path("ruff", INSTALL_HINT)


def uv_ruff(root):
    """The ruff binary in uv's cache, or None without uv.

    A package worker installs no programs, so its own ruff is not there. uv,
    which the extension may run, fetches ruff into its cache once, and this
    process keeps the path.
    """
    if _uv_ruff and Path(_uv_ruff[0]).is_file():
        return _uv_ruff[0]
    uv = shutil.which("uv")
    if not uv:
        # Packaged Python ships uv next to its interpreter. The jailed worker
        # can have an empty PATH even when the runtime includes this program.
        prefix = Path(sys.executable).parent
        bundled = prefix / ("Scripts/uv.exe" if os.name == "nt" else "uv")
        if not bundled.is_file():
            return None
        uv = str(bundled)
    done = process.run(
        [
            uv,
            "run",
            "--no-project",
            "--quiet",
            "--with",
            UV_RUFF,
            "python",
            "-I",
            "-c",
            _FIND_RUFF,
        ],
        cwd=root,
        read_write=(uv_cache(), uv_interpreters()),
    )
    found = done.out.strip().splitlines()[-1:] if done.exit_code == 0 else []
    # The shell runs both uv and ruff. Its cache can be invisible from the
    # extension worker, even when the shell confirmed the binary exists.
    if not found or not Path(found[0]).is_absolute():
        return None
    _uv_ruff[:] = found
    return found[0]


def format_files(paths, root, *, is_written=False):
    """Report, and optionally apply, ruff's formatting.

    Each file is compared with the text ruff formats it into, so the answer does
    not depend on how ruff words its own report.

    Args:
        paths: Files to format.
        root: Project directory ruff runs in, so it reads the project's config.
        is_written: Whether to rewrite the files that differ.

    Returns:
        A `FormatResult`. `changed` lists the files ruff would rewrite.

    Raises:
        ToolMissing: ruff is not installed.
        RuntimeError: ruff failed for a reason other than unformatted files.
    """
    names = [str(path) for path in paths]
    done = process.run(
        [ruff_path(root), "format", "--check", "--quiet", *names], cwd=root
    )
    if done.exit_code not in (0, 1):
        raise RuntimeError(f"ruff format failed: {(done.err or done.out).strip()}")
    if done.exit_code == 0:
        return FormatResult("python", (), tuple(names))
    changed, unchanged = [], []
    added = removed = 0
    for name in names:
        before = Path(name).read_text(encoding="utf-8")
        formatted = format_source(before, root, name)
        if formatted.source == before:
            unchanged.append(name)
            continue
        changed.append(name)
        added += formatted.lines_added
        removed += formatted.lines_removed
        if is_written:
            Path(name).write_text(formatted.source, encoding="utf-8")
    return FormatResult(
        "python",
        tuple(changed),
        tuple(unchanged),
        is_written=is_written and bool(changed),
        lines_added=added,
        lines_removed=removed,
    )


def format_source(source, root, name=""):
    """`source` as ruff would format it.

    Args:
        source: Text to format.
        root: Project directory ruff runs in.
        name: File the text comes from, so ruff reads that file's settings.

    Raises:
        ToolMissing: ruff is not installed.
        ValueError: The source does not parse.
    """
    command = [ruff_path(root), "format", "--quiet"]
    if name:
        command += ["--stdin-filename", name]
    done = process.run([*command, "-"], cwd=root, stdin=source)
    if done.exit_code != 0:
        raise ValueError(f"ruff could not format the source: {done.err.strip()}")
    added, removed = line_changes(source, done.out)
    return FormatResult(
        "python", (), (), source=done.out, lines_added=added, lines_removed=removed
    )


def check_files(paths, root, *, is_fixed=False):
    """Every ruff finding for `paths`.

    Args:
        paths: Files to lint.
        root: Project directory ruff runs in.
        is_fixed: Whether to apply ruff's safe fixes first.

    Returns:
        A `LintResult` whose diagnostics carry ruff's own rule codes.

    Raises:
        ToolMissing: ruff is not installed.
        RuntimeError: ruff could not run.
    """
    names = [str(path) for path in paths]
    ruff = ruff_path(root)
    if is_fixed:
        process.run([ruff, "check", "--fix-only", "--quiet", *names], cwd=root)
    done = process.run(
        [ruff, "check", "--output-format", "json", "--quiet", *names], cwd=root
    )
    if done.exit_code not in (0, 1):
        raise RuntimeError(f"ruff check failed: {(done.err or done.out).strip()}")
    return LintResult.of("python", diagnostics_of(done.out, root), len(names))


def check_source(source, root, name=""):
    """Every ruff finding for `source`, which is read on stdin and never written.

    Args:
        source: Text to lint.
        root: Project directory ruff runs in, so it reads the project's config.
        name: File the text comes from, so ruff reads that file's settings.

    Returns:
        A `LintResult` for one file. Without `name`, its findings are reported
        against `<stdin>`.

    Raises:
        ToolMissing: ruff is not installed.
        RuntimeError: ruff could not run.
    """
    command = [ruff_path(root), "check", "--output-format", "json", "--quiet"]
    if name:
        command += ["--stdin-filename", name]
    done = process.run([*command, "-"], cwd=root, stdin=source)
    if done.exit_code not in (0, 1):
        raise RuntimeError(f"ruff check failed: {(done.err or done.out).strip()}")
    return LintResult.of("python", diagnostics_of(done.out, root), 1)


def diagnostics_of(report, root="") -> tuple[Diagnostic, ...]:
    """Ruff's JSON report as contract diagnostics.

    Raises:
        ValueError: The report is not the JSON ruff documents.
    """
    if not report.strip():
        return ()
    try:
        rows = json.loads(report)
    except ValueError as exc:
        raise ValueError(f"ruff did not answer with JSON: {report[:200]}") from exc
    findings = []
    for row in rows:
        code = row.get("code") or ""
        location = row.get("location") or {}
        path = row.get("filename") or ""
        if path == "-":
            path = STDIN
        elif root and path.startswith(str(root)):
            path = str(Path(path).relative_to(root))
        is_error = not code or code == SYNTAX_ERROR or code.startswith(ERROR_PREFIXES)
        level = "error" if is_error else "warning"
        findings.append(
            Diagnostic(
                path,
                int(location.get("row") or 0),
                int(location.get("column") or 0),
                level,
                str(row.get("message") or ""),
                code,
            )
        )
    return tuple(findings)
