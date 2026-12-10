"""A confined run may execute the toolchain that the person installed at home."""

import os
from pathlib import Path

import pytest

from vis_lang_python import toolchain


def _program(directory, name):
    path = directory / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def no_system_toolchain(monkeypatch):
    monkeypatch.setattr(toolchain, "_extra_python_dirs", lambda: ())


def test_a_program_and_the_file_it_links_to_are_granted(tmp_path, monkeypatch):
    (tmp_path / "install").mkdir()
    real = _program(tmp_path / "install", "uv-0.9")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").symlink_to(real)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert toolchain.toolchain_paths() == (
        str(bin_dir / "uv"),
        os.path.realpath(real),
    )


def test_a_python_installed_off_path_is_granted(tmp_path, monkeypatch):
    real = _program(tmp_path, "python3.14")
    linked = tmp_path / "python3"
    linked.symlink_to(real)
    monkeypatch.setattr(toolchain, "_extra_python_dirs", lambda: (tmp_path,))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert toolchain.toolchain_paths() == (str(linked), os.path.realpath(real))


def test_no_program_on_path_gives_no_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert toolchain.toolchain_paths() == ()


def test_a_grant_the_host_would_refuse_is_left_out(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".vis").mkdir(parents=True)
    tool = _program(home, "uv")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("VIS_HOME", raising=False)
    assert toolchain.grantable(
        [
            "/",
            str(home),
            str(home / ".vis"),
            str(tmp_path),
            "relative",
            str(tool),
            str(tool),
        ]
    ) == (str(tool),)


def test_the_toolchain_is_read_only_and_the_caches_are_writable(
    tmp_path, monkeypatch, load_entry
):
    tool = _program(tmp_path, "uv")
    monkeypatch.setenv("PATH", str(tmp_path))
    for name, directory in (
        ("UV_CACHE_DIR", "uv-cache"),
        ("UV_PYTHON_INSTALL_DIR", "pythons"),
        ("POETRY_CACHE_DIR", "poetry"),
        ("PIP_CACHE_DIR", "pip"),
        ("VIS_LANG_PYTHON_CACHE", "stamps"),
    ):
        cache = tmp_path / directory
        cache.mkdir()
        monkeypatch.setenv(name, str(cache))
    grants = load_entry()["extension"]._bind_reply()["grants"]
    assert all(Path(grant["path"]).exists() for grant in grants)
    assert [(str(grant["path"]), grant["mode"]) for grant in grants] == [
        (str(tool), "read"),
        (str(tmp_path / "uv-cache"), "read_write"),
        (str(tmp_path / "pythons"), "read_write"),
        (str(tmp_path / "poetry"), "read_write"),
        (str(tmp_path / "pip"), "read_write"),
        (str(tmp_path / "stamps"), "read_write"),
    ]
    assert all(grant["reason"] for grant in grants)
