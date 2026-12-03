"""Check shared declarations and deterministic cross-runtime results."""

import ast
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
CASES = json.loads((ROOT / "tests" / "fixtures" / "parity.json").read_text())


def test_contract_keeps_the_python_declaration():
    tree = ast.parse((ROOT / "extension.py").read_text())
    registered = {
        ast.literal_eval(call.args[0])
        for statement in tree.body
        if isinstance(statement, ast.Expr)
        and isinstance((call := statement.value), ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "_bind"
    } | {"repl_eval"}
    assert {tool["id"] for tool in CONTRACT["tools"]} == registered
    project = load_toml((ROOT / "pyproject.toml").read_text())["project"]
    assert (CONTRACT["name"], CONTRACT["version"]) == (
        project["name"],
        project["version"],
    )
    for tool in CONTRACT["tools"]:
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
    results = {tool["id"]: tool["result"] for tool in CONTRACT["tools"]}
    for case in CASES:
        validator(results[case["tool"]], registry=registry).validate(case["result"])


@pytest.mark.parametrize("case", CASES, ids=[case["tool"] for case in CASES])
def test_python_result_matches_shared_fixture(case, tmp_path):
    result = getattr(PythonTools(workspace_root=lambda: tmp_path), case["tool"])(
        **case["options"]
    )
    assert json.loads(json.dumps(dataclasses.asdict(result))) == case["result"]
