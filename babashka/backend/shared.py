"""Provision the shared environment for Babashka tools inside the jail."""

from __future__ import annotations

import shutil
from contextlib import contextmanager
from pathlib import Path

from vis_lang_interface import process

from vis_lang_python import environment


class SharedPython:
    """The extension's shared interpreter, separate from the backend interpreter."""

    is_available = True

    def __init__(self, state: Path, scratch: Path):
        uv = shutil.which("uv")
        if not uv:
            raise process.ToolMissing("Install uv on PATH to set up shared Python.")
        self.uv_path = uv
        self.state = state
        self.home = state / "shared-python"
        self.launcher = (str(self.home / "bin" / "python"),)
        self.scratch = scratch

    @property
    def shared_packages(self) -> Path:
        return self.home / "lib" / "python3.12" / "site-packages"

    def python(self, *args, shared=False):
        return [*self.launcher, *args]

    def uv(self, *args, shared=False):
        return [self.uv_path, *args]

    @contextmanager
    def locked(self):
        """Keep provisioning and dependency installation separate from project locks."""
        with (self.state / "shared-python.lock").open("a") as lock:
            if environment.fcntl is not None:
                environment.fcntl.flock(lock, environment.fcntl.LOCK_EX)
            yield

    def provision(self, broker, workspace):
        if self.home.is_symlink():
            raise RuntimeError("The shared Python environment must not be a link.")
        self.home.mkdir(mode=0o700, exist_ok=True)
        broker.cache_paths.append(str(self.home))
        if (self.home / "pyvenv.cfg").is_file() and environment._is_usable(
            self.launcher
        ):
            return
        done = process.run(
            [
                *self.uv(
                    "--no-config", "venv", "--clear", "--seed", "--python", "3.12"
                ),
                str(self.home),
            ],
            cwd=str(workspace),
            timeout_s=environment.SYNC_TIMEOUT_S,
        )
        if not done.is_ok or not environment._is_usable(self.launcher):
            detail = (done.err or done.out).strip()[-2000:]
            raise RuntimeError(
                f"uv could not create the shared Python environment. {detail}"
            )

    def steps(self, root, plan, upgrade):
        """Install into the shared venv without letting uv replace it with a project venv."""
        uv = plan.uv
        newest = ("--upgrade",) if upgrade else ()
        before = []
        locked = (root / "uv.lock").is_file()
        if plan.kind == "requirements":
            sources = ("-r", "requirements.txt")
        elif plan.sources and not locked:
            sources = plan.sources
        else:
            report = str(self.scratch / "shared-requirements.txt")
            if upgrade and locked:
                before.append((*uv, "lock", "--upgrade"))
            before.append(
                (
                    *uv,
                    "export",
                    "--no-emit-project",
                    "--no-hashes",
                    "--output-file",
                    report,
                )
            )
            sources = ("-r", report)
            newest = ()
        install = (*uv, "pip", "install", "--python", *self.launcher, *newest, *sources)
        return [*before, install], self.launcher, False

    def bind(self):
        """Use the shared package and dependency status logic of the Python tools."""
        process.vis_python = lambda: self
        old_steps = environment._steps
        old_existing = environment._existing
        old_installer = environment.installer
        environment._steps = lambda root, plan, shared, upgrade=False: (
            self.steps(root, plan, upgrade)
            if shared
            else old_steps(root, plan, shared, upgrade)
        )
        environment._existing = lambda root, stamp, shared, launcher: (
            self.launcher if shared else old_existing(root, stamp, shared, launcher)
        )
        environment.installer = lambda shared=False: (
            ((self.uv_path,), "uv from PATH") if shared else old_installer(shared)
        )
