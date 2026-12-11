"""Check shared declarations and deterministic cross-runtime results."""

import dataclasses
import inspect
import json
import os
from pathlib import Path
from tomllib import loads as load_toml

import pytest

from vis_lang_python import PythonTools

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "vis-extension.json").read_text())
TOOLS = CONTRACT["groups"][0]["methods"]
CASES = json.loads((ROOT / "tests" / "fixtures" / "parity.json").read_text())


def test_contract_keeps_the_python_declaration(load_entry):
    extension = load_entry()["extension"]
    declaration, callbacks = extension._declaration()
    assert declaration == CONTRACT
    assert {f"tool:py.{tool['id']}" for tool in TOOLS} == {
        id for id in callbacks if id.startswith("tool:")
    }
    project = load_toml((ROOT / "pyproject.toml").read_text())["project"]
    assert (CONTRACT["name"], CONTRACT["version"]) == (
        project["name"],
        project["version"],
    )
    for tool in TOOLS:
        method = getattr(PythonTools, tool["id"])
        doc = (method.__doc__ or "").strip().splitlines()
        assert doc[0] == tool["doc"].splitlines()[0]
        parameters = list(inspect.signature(method).parameters.values())[1:]
        assert [p.name for p in parameters] == [p["name"] for p in tool["parameters"]]
        for declared, actual in zip(tool["parameters"], parameters, strict=True):
            is_required = actual.default is inspect.Parameter.empty
            assert declared["required"] is is_required
            if not declared["required"]:
                assert declared["default"] == json.loads(json.dumps(actual.default))


def test_bind_does_not_create_shared_caches(load_entry, tmp_path, monkeypatch):
    existing = tmp_path / "existing-cache"
    existing.mkdir()
    missing = tmp_path / "missing-cache"
    monkeypatch.setenv("UV_CACHE_DIR", str(existing))
    monkeypatch.setenv("PIP_CACHE_DIR", str(missing))
    mkdir = Path.mkdir

    def confined_mkdir(path, *args, **kwargs):
        if path in (existing, missing):
            raise PermissionError(f"Cannot write to {path} during bind")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", confined_mkdir)
    extension = load_entry()["extension"]
    contract, _ = extension._declaration()
    cache_grants = {
        row["path"]: row["mode"] for row in extension._bind_reply()["grants"]
    }
    assert cache_grants[str(existing)] == "read_write"
    assert str(missing) not in cache_grants
    assert any(
        row["path"] == "${workspace}" and row["mode"] == "read_write"
        for row in contract["permissions"]["files"]
    )
    assert not missing.exists()


def test_contract_schema():
    contract_dir = os.environ.get("VIS_CONTRACT_DIR")
    if not contract_dir:
        pytest.skip("Set VIS_CONTRACT_DIR to the Vis contract schema directory.")
    validator = pytest.importorskip("jsonschema").Draft202012Validator
    referencing = pytest.importorskip("referencing")
    registry = referencing.Registry().with_resources(
        (schema["$id"], referencing.Resource.from_contents(schema))
        for path in Path(contract_dir).glob("*.json")
        if "$id" in (schema := json.loads(path.read_text())) and "$schema" in schema
    )
    schema_id = "https://vis.blockether.com/schema/extension.json"
    validator({"$ref": schema_id}, registry=registry).validate(CONTRACT)
    results = {tool["id"]: tool["result"] for tool in TOOLS}
    for case in CASES:
        validator(results[case["tool"]], registry=registry).validate(case["result"])


@pytest.mark.parametrize("case", CASES, ids=[case["tool"] for case in CASES])
def test_python_result_matches_shared_fixture(case, tmp_path):
    result = getattr(PythonTools(workspace_root=lambda: tmp_path), case["tool"])(
        **case["options"]
    )
    assert json.loads(json.dumps(dataclasses.asdict(result))) == case["result"]
