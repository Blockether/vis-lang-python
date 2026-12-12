//! What the model reads about these tools.

/// The extension's prompt. Same words as the Python entrypoint.
pub const PROMPT: &str = "Python tools, not shell (signatures: doc(name)):
- Format -> py.format_code
- Lint -> py.lint_code
- Test without REPL -> py.run_tests (coverage=True: gaps per file)
- Start with project dependencies -> py.repl_start (install failures in detail)
- Find a live REPL -> py.repl_status (it persists between calls)
- Evaluate with project packages -> py.repl_eval after start (not sandbox Python)
- End REPL -> py.repl_stop";
