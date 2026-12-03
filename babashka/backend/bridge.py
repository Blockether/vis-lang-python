"""Run the shared Python tool backend with the Babashka host as jail broker."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path

# The isolated interpreter never adds the workspace to its import path.
BACKEND = Path(__file__).resolve().parent
sys.path[:0] = [str(BACKEND / "src"), str(BACKEND)]

from shared import SharedPython  # noqa: E402
from vis_lang_interface import process, runtime  # noqa: E402

from vis_lang_python import PythonTools, repl, ruff_tool, toolchain  # noqa: E402
from vis_lang_python import tools as tools_module  # noqa: E402


class Broker:
    """Send host requests only from the tool thread, never the REPL reader."""

    def __init__(self, tool_cache, host_env):
        self.thread = threading.get_ident()
        tool_cache.mkdir(exist_ok=True)
        trusted_cache = (tool_cache.parent / "backend-uv").resolve()
        defaults = {
            "UV_CACHE_DIR": "uv-cache",
            "UV_PYTHON_INSTALL_DIR": "uv-python",
            "POETRY_CACHE_DIR": "poetry",
            "PIP_CACHE_DIR": "pip",
        }
        self.cache_env = {}
        self.cache_paths = [str(tool_cache)]
        for name, local_dir in defaults.items():
            value = host_env.get(name, "").strip()
            self.cache_env[name] = str(tool_cache / local_dir)
            if allowed := toolchain.grantable((value,), existing=False):
                resolved = Path(allowed[0]).resolve()
                if resolved.is_relative_to(
                    trusted_cache
                ) or trusted_cache.is_relative_to(resolved):
                    continue
                self.cache_env[name] = allowed[0]
                self.cache_paths.append(allowed[0])
        if offline := host_env.get("UV_OFFLINE"):
            self.cache_env["UV_OFFLINE"] = offline

        paths = []
        for name in ("uv", "poetry", "python3.12", "python3", "python", "ruff"):
            if command := shutil.which(name):
                resolved = Path(command).resolve()
                paths.extend((command, str(resolved)))
                if name.startswith("python"):
                    paths.extend(
                        str(p) for p in (resolved.parent.parent / "lib").glob("python*")
                    )
                    if resolved.parent.parent.parent.name == "Versions":
                        paths.append(str(resolved.parent.parent))
        self.toolchain = toolchain.grantable(paths)

    def call(self, operation, *arguments):
        if threading.get_ident() != self.thread:
            raise RuntimeError("The jail broker is not on the tool thread.")
        send({"host": operation, "args": arguments})
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError("The Babashka host closed the jail broker.")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["value"]

    def start(self, command, *, cwd=None, env=None, id=None, allow_read_write=()):
        # Do not let a jailed project populate the trusted uv backend's cache.
        row = self.call(
            "shell",
            command,
            cwd,
            {**self.cache_env, **(env or {})},
            id,
            [*allow_read_write, *self.cache_paths],
            self.toolchain,
        )
        return Shell(self, row)

    def attach(self, shell_id):
        row = self.call("attach", shell_id)
        if not row:
            raise LookupError(f"No live shell with ID {shell_id}.")
        return Shell(self, row)


class Shell:
    """A jailed shell handle backed by the Babashka host."""

    def __init__(self, broker, row):
        self.broker = broker
        self.id = row["id"]
        self.command = row.get("command")
        self.cwd = row.get("cwd")
        self.pid = row.get("pid")
        self.last = row

    def snapshot(self, seconds):
        self.last = self.broker.call("wait", self.id, seconds) or self.last
        return self.last

    def poll(self):
        row = self.snapshot(0)
        return None if row["status"] == "running" else row

    def wait(self, *, timeout=None):
        row = self.snapshot(timeout)
        if row["status"] == "running":
            raise process.vis.errors.VisTimeout("The jailed shell is still running.")
        return row

    def logs(self, *, lines):
        text = self.snapshot(0).get("out") or ""
        return {"out": "\n".join(text.splitlines()[-lines:]), "next_offset": len(text)}

    def stop(self):
        self.broker.call("cancel", self.id)


def send(message):
    print(json.dumps(message), flush=True)


def main():
    request = json.loads(sys.stdin.readline())
    root = Path(request["workspace"])
    scratch = Path(request["scratch"])
    state = Path(request["state"])
    profile = request["profile"]
    hook_env = profile["hook-env"] or {}
    broker = Broker(state / "project-tool-cache", profile["host-env"])
    os.environ["VIS_LANG_PYTHON_CACHE"] = str(state / "sync")
    # The backend uses only project Python, never an embedded Vis launcher.
    process.vis_python = lambda: process.VisPython((), state / "no-vis-packages")
    process.call_env = lambda: {**hook_env, "VIS_SESSION_TMPDIR": str(scratch)}
    # The per-call temporary directory must not change a kept REPL's fingerprint.
    tools_module.call_env = lambda: {
        key: value for key, value in hook_env.items() if key != "VIS_SESSION_TMPDIR"
    }
    process.shell_call = broker.start
    process.attach_shell = broker.attach
    runtime.attach_shell = broker.attach
    repl.attach_shell = broker.attach
    # The REPL survives per-call scratch cleanup; its owning shell ends at
    # session retirement. Preserve its rendezvous across tool calls.
    runtime.run_directory = lambda name: Path(
        tempfile.mkdtemp(prefix=f"vis-lang-{name}-", dir=state)
    )

    find_ruff = ruff_tool.ruff_path

    def ruff_path(project):
        path = find_ruff(project)
        # A pip-installed fallback lives in the backend's isolated uv cache.
        # Give the jailed child a private copy, not a grant to that environment.
        if Path(path).is_relative_to(Path(sys.prefix).resolve()):
            target = scratch / "ruff"
            if not target.exists():
                shutil.copy2(path, target)
            return str(target)
        return path

    ruff_tool.ruff_path = ruff_path
    tools = PythonTools(
        workspace_root=lambda: root,
        python_environment=lambda: profile["environment"],
        dependency_sync=lambda: profile["dependency-sync"],
    )
    methods = {
        "run_tests": tools.run_tests,
        "repl_start": tools.repl_start,
        "repl_status": tools.repl_status,
        "repl_stop": tools.repl_stop,
        "repl_eval": tools.repl_eval,
    }
    try:
        tool = request["tool"]
        use_shared = profile["environment"] == "shared" and tool in {
            "run_tests",
            "repl_start",
        }
        if use_shared:
            shared = SharedPython(state, scratch)
            with shared.locked():
                shared.provision(broker, root)
            shared.bind()
        # Starts in different projects can install into the same environment.
        guard = (
            shared.locked() if use_shared and tool == "repl_start" else nullcontext()
        )
        with guard:
            result = methods[tool](*request["args"], **request["options"])
        send({"result": dataclasses.asdict(result)})
    except Exception as exc:
        send({"error": str(exc)})
    finally:
        repl.detach_all()


if __name__ == "__main__":
    main()
