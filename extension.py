"""Vis entrypoint. The tools themselves live in vis_lang_python."""

from functools import wraps

from blockether import vis
from vis_lang_interface import presentation
from vis_lang_interface.syntax import SyntaxGuard

from vis_lang_python.caches import cache_paths, sync_stamps
from vis_lang_python.repair import repair_source
from vis_lang_python.toolchain import grantable, toolchain_paths
from vis_lang_python.tools import SYNTAX_SUFFIXES, PythonTools, _check_syntax

extension = vis.Extension()


class _Handlers(PythonTools):
    """Bindings for the extension worker."""


def _async_method(fn):
    """Wrap the worker entry point, not the library API."""

    @wraps(fn)
    async def handler(*args, **kwargs):
        return fn(*args, **kwargs)

    return handler


def _bind(
    name,
    label,
    build,
    *,
    show_start=True,
    describe=None,
):
    """Attach one Activity presentation to a method of PythonTools."""
    setattr(
        _Handlers,
        name,
        extension.method(
            activity=presentation.activity(
                label, build, show_start=show_start, describe=describe
            ),
        )(_async_method(getattr(PythonTools, name))),
    )


_bind(
    "format_code",
    "Format Python code",
    lambda result: presentation.format_presentation("Format Python code", result),
    show_start=False,
)
_bind(
    "lint_code",
    "Lint Python code",
    lambda result: presentation.lint_presentation("Lint Python code", result),
)
_bind(
    "run_tests",
    "Run Python tests",
    lambda result: presentation.test_presentation("Run Python tests", result),
)
_bind(
    "repl_start",
    "Start Python REPL",
    lambda result: presentation.session_presentation("Start Python REPL", result),
)
_bind(
    "repl_status",
    "Check Python REPL",
    lambda result: presentation.session_presentation("Check Python REPL", result),
    show_start=False,
)
_bind(
    "repl_stop",
    "Stop Python REPL",
    lambda result: presentation.session_presentation("Stop Python REPL", result),
    show_start=False,
)
_repl_eval_activity = presentation.activity(
    "Evaluate in Python REPL",
    lambda result: presentation.repl_presentation("Evaluate in Python REPL", result),
    describe=presentation.code_argument("python"),
)
setattr(
    _Handlers,
    "repl_eval",
    extension.method(activity=_repl_eval_activity)(
        _async_method(PythonTools.repl_eval)
    ),
)


PROMPT = """Python tools, not shell (signatures: doc(name)):
- Format -> py.format_code
- Lint -> py.lint_code
- Test without REPL -> py.run_tests (coverage=True: gaps per file)
- Start with project dependencies -> py.repl_start (install failures in detail)
- Find a live REPL -> py.repl_status (it persists between calls)
- Evaluate with project packages -> py.repl_eval after start (not sandbox Python)
- End REPL -> py.repl_stop"""

GUARD = SyntaxGuard(
    "python", SYNTAX_SUFFIXES, _check_syntax, repair=repair_source, background=True
)

# Vis gives these paths only to this extension's own processes.
# Bind can request access to existing caches, but cannot create them.
for path in toolchain_paths():
    extension.grant(path, reason="Run the Python toolchain for REPLs, tests and lint.")
for path in grantable(cache_paths()):
    extension.grant(
        path,
        "read_write",
        reason="Share the uv, Poetry and pip caches with the person's own tools.",
    )
for path in grantable([sync_stamps()]):
    extension.grant(
        path, "read_write", reason="Remember which project dependencies are installed."
    )

extension.expose(
    _Handlers(
        workspace_root=vis.context.workspace_root,
        python_environment=vis.python.environment,
        dependency_sync=vis.python.dependency_sync,
    ),
    name="py",
)
extension.prompt = PROMPT
extension.callback("context")(GUARD.ctx)
extension.hook(id="before_block")(GUARD.before_block)
extension.hook(id="after_edit")(GUARD.after_edit)
