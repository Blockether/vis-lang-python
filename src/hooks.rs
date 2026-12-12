//! The edit hooks: remember the workspace before a block, and check what it changed.
//!
//! `before_block` records the stamp of every Python file under the session root.
//! `after_edit` compares those stamps, asks the project interpreter which changed
//! files no longer parse, repairs the ones a missing closer broke, and stores both
//! the leftovers and the repairs for the next request.
//!
//! A hook never refuses an operation: a missing parser or a failed write is
//! reported in the stored notes, not to the person mid-block.

use std::path::{Path, PathBuf};

use serde_json::Value;
use vis_extension::{CallContext, Error};

use crate::{errors, syntax};

/// Where the stamps of the workspace are kept.
pub const STAMPS: &str = "python_syntax_stamps";
/// Where the files that do not parse are kept, as `path:line:column: message`.
pub const ERRORS: &str = "python_syntax_errors";
/// Where the repairs of the last check are kept, with their diff.
pub const REPAIRS: &str = "python_syntax_repairs";

/// The session root of one hook call.
async fn workspace(cx: &CallContext) -> Result<PathBuf, Error> {
    cx.session_root()
        .await?
        .ok_or_else(|| errors::failed("the session has no working directory"))
}

/// Record the stamp of every Python file, so the next hook sees what changed.
///
/// # Errors
/// The host refused the state, or a directory cannot be read.
pub async fn before_block(cx: &CallContext) -> Result<(), Error> {
    let root = workspace(cx).await?;
    let rows = syntax::stamps(&root)
        .map_err(|error| errors::failed(format!("the workspace cannot be read: {error}")))?;
    cx.state_set(STAMPS, syntax::stamps_value(&rows)).await?;
    Ok(())
}

/// Check the files that changed since `before_block`, and repair what it can.
///
/// # Errors
/// The host refused the state, or the parser could not run.
pub async fn after_edit(cx: &CallContext) -> Result<(), Error> {
    let root = workspace(cx).await?;
    let before: std::collections::HashMap<String, u64> = cx
        .state_get::<Value>(STAMPS)
        .await?
        .map(|value| syntax::stamps_of(&value).into_iter().collect())
        .unwrap_or_default();
    let now = syntax::stamps(&root)
        .map_err(|error| errors::failed(format!("the workspace cannot be read: {error}")))?;
    cx.state_set(STAMPS, syntax::stamps_value(&now)).await?;
    let changed: Vec<PathBuf> = now
        .iter()
        .filter(|(path, stamp)| before.get(path.to_string_lossy().as_ref()) != Some(stamp))
        .map(|(path, _)| path.clone())
        .collect();
    if changed.is_empty() {
        return Ok(());
    }
    let mut sources = Vec::new();
    for path in &changed {
        if let Ok(text) = std::fs::read_to_string(path) {
            sources.push((path.clone(), text));
        }
    }
    let named: Vec<(String, String)> = sources
        .iter()
        .map(|(path, text)| (syntax::shown(&root, path), text.clone()))
        .collect();
    let found = syntax::check(cx, &root, &named).await?;
    let (left, repairs) = repair(cx, &root, &sources, &found).await?;
    store(cx, &left, &repairs).await
}

/// The findings that stay after one repair pass, and the repairs that were written.
async fn repair(
    cx: &CallContext,
    root: &Path,
    sources: &[(PathBuf, String)],
    found: &[syntax::Finding],
) -> Result<(Vec<syntax::Finding>, Vec<String>), Error> {
    let files: std::collections::HashMap<_, _> = sources
        .iter()
        .map(|pair| (syntax::shown(root, &pair.0), pair))
        .collect();
    let candidates: Vec<_> = found
        .iter()
        .filter_map(|finding| {
            let (_, text) = files.get(&finding.path)?;
            Some((finding.path.clone(), syntax::closed(text)?))
        })
        .collect();
    // One interpreter invocation checks all proposals, even for a bulk edit.
    let rejected = syntax::check(cx, root, &candidates)
        .await?
        .into_iter()
        .map(|finding| finding.path)
        .collect::<std::collections::HashSet<_>>();
    let mut accepted = std::collections::HashSet::new();
    let mut repairs = Vec::new();
    for (name, fixed) in candidates {
        let Some((path, text)) = files.get(&name) else {
            continue;
        };
        if !rejected.contains(&name) && write_back(path, text, &fixed) {
            let note = appended(text, &fixed);
            repairs.push(format!("{name}: closed the block a line left open{note}"));
            accepted.insert(name);
        }
    }
    let left = found
        .iter()
        .filter(|finding| !accepted.contains(&finding.path))
        .cloned()
        .collect();
    Ok((left, repairs))
}

/// What `after` adds to `before`, as ` (added: ))`.
fn appended(before: &str, after: &str) -> String {
    let added = after
        .strip_prefix(before)
        .unwrap_or_default()
        .replace('\n', " ");
    let added = added.trim();
    if added.is_empty() {
        String::new()
    } else {
        format!(" (added: {added})")
    }
}

/// Replace `path` with `fixed` when its text still reads `before`.
fn write_back(path: &Path, before: &str, fixed: &str) -> bool {
    if !std::fs::read_to_string(path).is_ok_and(|text| text == before) {
        return false;
    }
    let temporary = path.with_extension(format!(
        "{}.vis-tmp",
        path.extension()
            .and_then(|name| name.to_str())
            .unwrap_or("py")
    ));
    use std::io::Write;
    let Ok(meta) = path.symlink_metadata() else {
        return false;
    };
    if !meta.is_file() || meta.permissions().readonly() {
        return false;
    }
    let Ok(mut file) = std::fs::File::create_new(&temporary) else {
        return false;
    };
    let ready = file.set_permissions(meta.permissions()).is_ok()
        && file.write_all(fixed.as_bytes()).is_ok();
    drop(file);
    let written = ready
        && std::fs::read_to_string(path).is_ok_and(|text| text == before)
        && std::fs::rename(&temporary, path).is_ok();
    if !written {
        let _ = std::fs::remove_file(&temporary);
    }
    written
}

/// Keep the leftovers and the repairs for the next request.
async fn store(
    cx: &CallContext,
    left: &[syntax::Finding],
    repairs: &[String],
) -> Result<(), Error> {
    let rows: Vec<String> = left
        .iter()
        .map(|finding| format!("{}: {}", finding.location(), finding.message))
        .collect();
    if rows.is_empty() {
        cx.state_delete(ERRORS).await?;
    } else {
        cx.state_set(ERRORS, rows).await?;
    }
    if repairs.is_empty() {
        cx.state_delete(REPAIRS).await?;
    } else {
        cx.state_set(REPAIRS, repairs.to_vec()).await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Scratch(PathBuf);

    impl Drop for Scratch {
        fn drop(&mut self) {
            std::fs::remove_dir_all(&self.0).ok();
        }
    }

    fn scratch(name: &str) -> Scratch {
        let dir = std::env::temp_dir().join(format!("vis-py-hooks-{name}-{}", std::process::id()));
        std::fs::remove_dir_all(&dir).ok();
        std::fs::create_dir_all(&dir).unwrap();
        Scratch(dir)
    }

    #[test]
    fn a_stamp_list_sees_only_the_files_that_changed() {
        let dir = scratch("stamps");
        std::fs::write(dir.0.join("a.py"), "x = 1\n").unwrap();
        std::fs::write(dir.0.join("b.txt"), "not python\n").unwrap();
        // Two writes can share one timestamp on Windows. Set the baseline explicitly.
        std::fs::File::options()
            .write(true)
            .open(dir.0.join("a.py"))
            .unwrap()
            .set_modified(std::time::UNIX_EPOCH + std::time::Duration::from_secs(1_600_000_000))
            .unwrap();
        let first = syntax::stamps(&dir.0).unwrap();
        assert_eq!(first.len(), 1);
        std::fs::write(dir.0.join("a.py"), "x = 2\n").unwrap();
        std::fs::write(dir.0.join("c.py"), "y = 3\n").unwrap();
        let second = syntax::stamps(&dir.0).unwrap();
        assert_eq!(second.len(), 2);
        let known: Vec<(String, u64)> = first
            .iter()
            .map(|(path, stamp)| (path.to_string_lossy().into_owned(), *stamp))
            .collect();
        let changed: Vec<_> = second
            .iter()
            .filter(|(path, stamp)| !known.contains(&(path.to_string_lossy().into_owned(), *stamp)))
            .collect();
        assert_eq!(changed.len(), 2);
    }

    #[test]
    fn a_repair_note_names_what_it_added() {
        assert_eq!(appended("f(1\n", "f(1\n)\n"), " (added: ))");
        assert_eq!(appended("x\n", "x\n"), "");
    }

    #[test]
    fn a_repair_leaves_an_existing_scratch_file_alone() {
        let dir = scratch("collision");
        let file = dir.0.join("a.py");
        let other = dir.0.join("a.py.vis-tmp");
        std::fs::write(&file, "f(1").unwrap();
        std::fs::write(&other, "not ours").unwrap();
        assert!(!write_back(&file, "f(1", "f(1)"));
        assert_eq!(std::fs::read_to_string(other).unwrap(), "not ours");
        assert_eq!(std::fs::read_to_string(file).unwrap(), "f(1");
    }

    #[test]
    fn a_write_back_needs_the_text_it_checked() {
        let dir = scratch("write");
        let path = dir.0.join("a.py");
        std::fs::write(&path, "x = 1\n").unwrap();
        assert!(!write_back(&path, "other\n", "x = 2\n"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "x = 1\n");
        assert!(write_back(&path, "x = 1\n", "x = 2\n"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "x = 2\n");
        assert!(!dir.0.join("a.py.vis-tmp").exists());
    }
}
