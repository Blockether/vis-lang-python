"""Vis entrypoint. The tools themselves live in vis_lang_python."""

from blockether import vis
from vis_lang_interface import presentation, prompt
from vis_lang_interface.syntax import SyntaxGuard

from vis_lang_python.caches import cache_paths, sync_stamps
from vis_lang_python.repair import repair_source
from vis_lang_python.toolchain import grantable, toolchain_paths
from vis_lang_python.tools import SYNTAX_SUFFIXES, PythonTools, _check_syntax

extension = vis.Extension(
    name="vis-lang-python",
    description="Python tools: ruff formatting and lint, pytest runs and a managed project REPL.",
    version="2.0.0",
    alias="py",
)


def _bind(
    name,
    label,
    build,
    *,
    tag: vis.types.ToolTag = "observation",
    show_start=True,
    describe=None,
):
    """Attach one Activity presentation to a method of PythonTools."""
    setattr(
        PythonTools,
        name,
        extension.method(
            tag=tag,
            activity=presentation.activity(
                label, build, show_start=show_start, describe=describe
            ),
        )(getattr(PythonTools, name)),
    )


_bind(
    "format_code",
    "Format Python code",
    lambda result: presentation.format_presentation("Format Python code", result),
    tag="mutation",
    show_start=False,
)
_bind(
    "lint_code",
    "Lint Python code",
    lambda result: presentation.lint_presentation("Lint Python code", result),
    tag="verification",
)
_bind(
    "run_tests",
    "Run Python tests",
    lambda result: presentation.test_presentation("Run Python tests", result),
    tag="verification",
)
_bind(
    "repl_start",
    "Start Python REPL",
    lambda result: presentation.session_presentation("Start Python REPL", result),
    tag="mutation",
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
    tag="mutation",
    show_start=False,
)
_repl_eval_activity = presentation.activity(
    "Evaluate in Python REPL",
    lambda result: presentation.repl_presentation("Evaluate in Python REPL", result),
    describe=presentation.code_argument("python"),
)
extension.method(tag="mutation", activity=_repl_eval_activity)(PythonTools.repl_eval)


PROMPT = prompt.routing(
    "Python",
    "py",
    (
        "format_code",
        "lint_code",
        "run_tests",
        "repl_start",
        "repl_status",
        "repl_eval",
        "repl_stop",
    ),
    notes=(
        "`py.repl_start` first installs the project's dependencies, so the REPL sees the"
        " project's packages; the sandbox block does not. Its `detail` reports a failed"
        " installation. `py.repl_eval` needs the REPL started first.",
        "`py.run_tests` runs pytest with the same interpreter and needs no REPL;"
        " `coverage=True` adds each file's gaps. `py.format_code` and `py.lint_code` run ruff.",
    ),
    tools=PythonTools,
)

GUARD = SyntaxGuard(
    "python", SYNTAX_SUFFIXES, _check_syntax, repair=repair_source, background=True
)

# Vis gives these paths only to this extension's own processes.
for path in toolchain_paths():
    extension.grant(path, reason="Run the Python toolchain for REPLs, tests and lint.")
for path in grantable(cache_paths(), existing=False):
    extension.grant(
        path,
        "read_write",
        reason="Share the uv, Poetry and pip caches with the person's own tools.",
    )
for path in grantable([sync_stamps()], existing=False):
    extension.grant(
        path, "read_write", reason="Remember which project dependencies are installed."
    )

extension.expose(
    PythonTools(
        workspace_root=vis.context.workspace_root,
        python_environment=vis.python.environment,
        dependency_sync=vis.python.dependency_sync,
    ),
    name="py",
)
extension.prompt = PROMPT
extension.ctx = GUARD.ctx
GUARD.register_hooks(extension)
