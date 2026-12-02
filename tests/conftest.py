"""Tests of other behaviour install nothing: only `installs` tests reach an installer."""

import pytest
from blockether import vis
from vis_lang_interface import process, runtime

from vis_lang_python import environment, repl


@pytest.fixture(autouse=True)
def dependency_installation(request, tmp_path_factory, monkeypatch):
    # The stamps of a test never reach the person's own cache.
    monkeypatch.setenv("VIS_LANG_PYTHON_CACHE", str(tmp_path_factory.mktemp("stamps")))
    if "installs" not in request.keywords:
        monkeypatch.setattr(environment, "_plan", lambda root, shared: None)


@pytest.fixture(autouse=True)
def local_sdk(monkeypatch):
    """Bind the SDK explicitly and run trusted test commands without a jail."""

    def start(command, *, allow_read_write=(), **options):
        with backend.bind(session_id="tests"):
            return process.bash_entity()(command, **options)

    def attach(shell_id):
        with backend.bind(session_id="tests"):
            return process.bash_entity().attach(shell_id)

    monkeypatch.setattr(process, "shell_call", start)
    monkeypatch.setattr(process, "attach_shell", attach)
    for module in (runtime, repl):
        monkeypatch.setattr(module, "attach_shell", attach)
    with vis.testing.LocalBackend() as backend, backend.bind(session_id="tests"):
        yield backend
