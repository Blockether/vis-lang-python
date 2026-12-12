//! The Python extension worker: seven tools and the two edit hooks.

use std::path::Path;

use serde_json::{Value, json};
use vis_extension::Extension;

use vis_lang_python::{
    hooks, prompt,
    tools::{
        FormatTool, LintTool, ReplEvalTool, ReplStartTool, ReplStatusTool, ReplStopTool,
        RunTestsTool,
    },
};

/// The package metadata of the release. Install reviews it, so it is the same
/// data the Python package declared, with the native worker as its implementation.
fn metadata() -> Value {
    json!({
        "contract_version": 2,
        "name": "vis-lang-python",
        "version": env!("CARGO_PKG_VERSION"),
        "description": "Python tools: ruff formatting and lint, pytest runs and a managed project REPL.",
        "category": "tools",
        "alias": "py",
        "settings": [],
        "permissions": {
            "files": [{
                "path": "${workspace}",
                "mode": "read_write",
                "reason": "Check and repair Python source files."
            }],
            "env": [
                "UV_CACHE_DIR",
                "UV_PYTHON_INSTALL_DIR",
                "POETRY_CACHE_DIR",
                "PIP_CACHE_DIR",
                "UV_OFFLINE"
            ]
        },
        "skills": [],
        "implementations": {
            "native": {"entry": "bin/vis-lang-python", "protocol": {"min": 1, "max": 1}}
        },
        "hooks": [
            {"id": "before_block", "handler": "before_block", "phase": "before", "ops": ["py3"]},
            {"id": "after_edit", "handler": "after_edit", "phase": "after", "ops": ["py3"]}
        ]
    })
}

fn extension() -> Extension {
    Extension::new()
        .prompt(prompt::PROMPT)
        .tool(FormatTool)
        .tool(LintTool)
        .tool(RunTestsTool)
        .tool(ReplStartTool)
        .tool(ReplStatusTool)
        .tool(ReplStopTool)
        .tool(ReplEvalTool)
        // A hook reads no arguments: its answer is the stored report, not a decision.
        .hook("before_block", |cx, _payload| {
            Box::pin(async move {
                hooks::before_block(cx).await?;
                Ok(json!(null))
            })
        })
        .hook("after_edit", |cx, _payload| {
            Box::pin(async move {
                hooks::after_edit(cx).await?;
                Ok(json!(null))
            })
        })
}

fn main() -> vis_extension::Result<()> {
    let extension = extension();
    if vis_extension::manifest::command(&extension, metadata(), Path::new("vis-extension.json"))? {
        return Ok(());
    }
    vis_extension::serve(extension)
}
