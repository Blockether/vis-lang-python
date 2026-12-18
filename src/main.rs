//! The Python extension worker: its tools and the two edit hooks.

use std::path::Path;

use serde_json::{Value, json};
use vis_extension::Extension;

use vis_lang_python::{
    hooks, prompt,
    tools::{
        AffectedTool, CheckTool, FormatTool, ReadCoverageTool, ReplEvalTool, ReplRefreshTool,
        ReplStartTool, ReplStatusTool, ReplStopTool, RunTestsTool, WatchTool,
    },
};

/// Package metadata shown at install time.
fn metadata() -> Value {
    json!({
        "contract_version": 2,
        "name": "vis-lang-python",
        "version": env!("CARGO_PKG_VERSION"),
        "description": "Python tools: ruff formatting and lint, pytest runs and a managed project REPL.",
        "category": "tools",
        "alias": "py",
        "settings": [{
            "id": "sync_dependencies", "label": "Sync Python project dependencies",
            "type": "boolean", "default": false, "scopes": ["global"]
        }],
        "permissions": {
            "files": [{
                "path": "${workspace}",
                "mode": "read_write",
                "reason": "Check and repair Python source files."
            }, {
                "path": "~/.local",
                "mode": "read_write",
                "reason": "Install ruff, pytest or coverage into the user site of a system Python."
            }, {
                "path": "~/Library/Python",
                "mode": "read_write",
                "reason": "Install ruff, pytest or coverage into the macOS user site of a system Python."
            }, {
                "path": "~/AppData/Roaming/Python",
                "mode": "read_write",
                "reason": "Install ruff, pytest or coverage into the Windows user site of a system Python."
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
        .prompt_callback(|cx, facts| Box::pin(prompt::report(cx, facts)))
        .tool(FormatTool)
        .tool(CheckTool)
        .tool(RunTestsTool)
        .tool(ReadCoverageTool)
        .tool(AffectedTool)
        .tool(WatchTool)
        .tool(ReplRefreshTool)
        .tool(ReplStartTool)
        .tool(ReplStatusTool)
        .tool(ReplStopTool)
        .tool(ReplEvalTool)
        .hook("before_block", |cx, payload| {
            Box::pin(async move {
                hooks::before_block(cx, &payload).await?;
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
