# vis-lang-python

| crate | why | size cost |
| --- | --- | --- |
| `vis-extension` | worker protocol, tool declarations, jailed shell and the call context | linked from the pinned Vis SDK |
| `vis-lang` | contract result shapes, `run` over the session jail, `project_root` and `source_files` | linked from the pinned Vis SDK |
| `serde`, `serde_json` | tool arguments and the contract results | about 1 MB of the release binary |
| `quick-xml` | reads pytest's JUnit XML, which the counts and failures come from | small; no native code |

`ruff`, `pytest`, `coverage` and the interpreter are the project's own tools, not
dependencies of this crate.
