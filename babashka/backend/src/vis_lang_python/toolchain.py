"""The programs a confined Python run starts, and the files they resolve to.

A jailed child reads only the system directories, its workspace and the
directories that it is granted. Launchers such as `uv` and Poetry are often
installed under the person's home, for example in `~/.local/bin`. The jail then
refuses to execute them. The extension declares these exact files as read-only
toolchain grants. The host checks each grant and gives it only to this
extension's own processes, not to the agent sandbox.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from vis_lang_interface import process

COMMANDS = ("uv", "poetry", "ruff")
"""Programs that a REPL, a test run or a lint run can start."""


def _covers(path: str, protected: str) -> bool:
    """Whether `path` is `protected` or one of its parent directories."""
    return protected == path or protected.startswith(path.rstrip(os.sep) + os.sep)


def grantable(paths, *, existing: bool = True) -> tuple[str, ...]:
    """The paths of `paths` that the host accepts as grants, in order, once each.

    The host refuses a grant whose resolved path is the filesystem root, or that
    contains the home directory or the Vis home. Such a grant would stop the
    extension from registering, so it is left out here. Relative paths are left
    out too.

    Args:
        paths: Candidate paths.
        existing: Leave out paths that do not exist. A cache that a tool creates
            later needs its grant before it exists.

    Returns:
        The kept paths, as declared.
    """
    home = os.path.realpath(os.path.expanduser("~"))
    vis_home = os.path.realpath(
        os.environ.get("VIS_HOME", "").strip() or os.path.join(home, ".vis")
    )
    kept: list[str] = []
    for path in paths:
        if not path or not os.path.isabs(path):
            continue
        if existing and not os.path.exists(path):
            continue
        declared = os.path.normpath(path)
        resolved = os.path.realpath(declared)
        if os.path.dirname(resolved) == resolved:
            continue
        if _covers(resolved, home) or _covers(resolved, vis_home):
            continue
        if declared not in kept:
            kept.append(declared)
    return tuple(kept)


def _extra_python_dirs() -> tuple[Path, ...]:
    """Installer locations that launchd does not put on PATH."""
    framework = Path("/Library/Frameworks/Python.framework/Versions")
    return (
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        *sorted(framework.glob("*/bin"), reverse=True),
    )


def _python_paths() -> tuple[Path, ...]:
    """Executable Python 3 candidates, not an activated or backend virtualenv."""
    found = []
    directories = [*(Path(path) for path in os.get_exec_path()), *_extra_python_dirs()]
    for directory in dict.fromkeys(directories):
        if not directory.is_absolute() or (directory.parent / "pyvenv.cfg").is_file():
            continue
        versioned = sorted(
            (
                p
                for p in directory.glob("python3.*")
                if re.fullmatch(r"python3\.\d+", p.name)
            ),
            key=lambda p: int(p.suffix[1:]),
            reverse=True,
        )
        for path in (directory / "python3", directory / "python3.exe", *versioned):
            if path.is_file() and os.access(path, os.X_OK):
                found.append(path)
    return tuple(found)


def system_python(cwd: str) -> str:
    """A real path to a Python 3.12+ that can run in the Vis jail."""
    candidates = dict.fromkeys(os.path.realpath(path) for path in _python_paths())
    for path in candidates:
        try:
            probe = process.run(
                [
                    path,
                    "-I",
                    "-S",
                    "-c",
                    "import sys; sys.exit(sys.version_info < (3, 12))",
                ],
                cwd=cwd,
                timeout_s=5,
            )
        except (OSError, process.ToolMissing, process.ToolTimeout):
            continue
        if probe.is_ok:
            return path
    raise process.ToolMissing(
        "Python 3.12 or newer is required. Install python3 or create a project .venv."
    )


def toolchain_paths() -> tuple[str, ...]:
    """Read grants for tools, their link targets and Python's runtime files."""
    found = []
    for name in COMMANDS:
        if path := shutil.which(name):
            found.extend((os.path.abspath(path), os.path.realpath(path)))
    for path in _python_paths():
        resolved = path.resolve()
        prefix = resolved.parent.parent
        found.extend((str(path), str(resolved)))
        if prefix.parent.name == "Versions":
            found.append(str(prefix))
        else:
            found.extend(str(p) for p in (prefix / "lib").glob("python*"))
    return grantable(found)
