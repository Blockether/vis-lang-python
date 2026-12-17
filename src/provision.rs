//! Make sure the project's interpreter has the Python tools it runs: ruff,
//! pytest and coverage. unittest ships with Python.
//!
//! A missing tool goes into the interpreter's own environment: the project
//! virtualenv, the uv or Poetry environment, or the user site of a system
//! Python. uv installs when it is on `PATH`, else pip.

use std::{path::Path, time::Duration};

use vis_extension::{CallContext, Error};

use crate::{errors, shell};

/// How long one install may take.
pub const INSTALL_TIMEOUT: Duration = Duration::from_secs(600);
/// How long one probe of the interpreter may take.
const PROBE_TIMEOUT: Duration = Duration::from_secs(20);
/// Prints the interpreter, whether it runs in a virtualenv, and whether it has pip.
const FACTS: &str = "import sys, importlib.util as u\nprint(sys.executable)\nprint(sys.prefix != sys.base_prefix)\nprint(u.find_spec('pip') is not None)";
/// Exits 0 when the module named in argv[1] can be imported.
const HAS: &str = "import sys, importlib.util as u\nsys.exit(u.find_spec(sys.argv[1]) is None)";

/// The environment one interpreter installs into.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Env {
    /// `sys.executable`, the real interpreter behind a launcher.
    pub executable: String,
    /// A virtualenv, so installs stay in the project.
    pub is_venv: bool,
    /// The interpreter has pip.
    pub has_pip: bool,
}

/// Read the facts of `FACTS` output.
#[must_use]
pub fn env_of(output: &str) -> Option<Env> {
    let mut lines = output
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty());
    let executable = lines.next()?.to_owned();
    let is_venv = lines.next()? == "True";
    let has_pip = lines.next()? == "True";
    Some(Env {
        executable,
        is_venv,
        has_pip,
    })
}

/// The programs that install `package` into `env`, in order.
///
/// A virtualenv takes uv, else pip, else pip from `ensurepip`. A system Python
/// takes pip into the user site; it may be marked as externally managed.
#[must_use]
pub fn install_steps(env: &Env, uv: Option<&str>, package: &str) -> Vec<Vec<String>> {
    let exe = env.executable.as_str();
    let row = |words: &[&str]| words.iter().map(|word| (*word).to_owned()).collect();
    if env.is_venv {
        if let Some(uv) = uv {
            return vec![row(&[
                uv, "pip", "install", "--quiet", "--python", exe, package,
            ])];
        }
        let pip = row(&[exe, "-m", "pip", "install", "--quiet", package]);
        if env.has_pip {
            return vec![pip];
        }
        return vec![row(&[exe, "-m", "ensurepip", "--upgrade"]), pip];
    }
    let user = &[
        exe,
        "-m",
        "pip",
        "install",
        "--quiet",
        "--user",
        "--break-system-packages",
    ];
    let mut words = user.to_vec();
    words.push(package);
    if env.has_pip {
        vec![row(&words)]
    } else {
        vec![row(&[exe, "-m", "ensurepip", "--user"]), row(&words)]
    }
}

/// Whether `module` imports under `python`.
///
/// # Errors
/// The host refused the probe.
pub async fn has(
    cx: &CallContext,
    root: &Path,
    python: &[String],
    module: &str,
) -> Result<bool, Error> {
    let argv = python
        .iter()
        .cloned()
        .chain(["-c".to_owned(), HAS.to_owned(), module.to_owned()]);
    let done = vis_lang::run(cx, argv)
        .cwd(root)
        .timeout(PROBE_TIMEOUT)
        .await?;
    Ok(done.is_ok())
}

/// Make `module` importable under `python`, installing `package` when it is not.
///
/// # Errors
/// The install failed, or the host refused a step.
pub async fn ensure(
    cx: &CallContext,
    root: &Path,
    python: &[String],
    module: &str,
    package: &str,
) -> Result<(), Error> {
    if has(cx, root, python, module).await? {
        return Ok(());
    }
    let argv = python
        .iter()
        .cloned()
        .chain(["-c".to_owned(), FACTS.to_owned()]);
    let done = vis_lang::run(cx, argv)
        .cwd(root)
        .timeout(PROBE_TIMEOUT)
        .await?;
    let env = env_of(&done.out).filter(|_| done.is_ok()).ok_or_else(|| {
        errors::failed(format!(
            "{package} is missing and the interpreter did not answer: {}",
            errors::tail(done.err.trim(), 500)
        ))
    })?;
    let uv = shell::which(cx, "uv").await?;
    for step in install_steps(&env, uv.as_deref(), package) {
        let done = vis_lang::run(cx, step)
            .cwd(root)
            .timeout(INSTALL_TIMEOUT)
            .await?;
        if !done.is_ok() {
            return Err(errors::failed(format!(
                "{package} is missing and could not be installed into {}: {}",
                env.executable,
                errors::tail(format!("{}{}", done.out, done.err).trim(), 1000)
            )));
        }
    }
    if has(cx, root, python, module).await? {
        Ok(())
    } else {
        Err(errors::failed(format!(
            "{package} was installed into {}, but {module} still does not import.",
            env.executable
        )))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(is_venv: bool, has_pip: bool) -> Env {
        Env {
            executable: "/p/.venv/bin/python".into(),
            is_venv,
            has_pip,
        }
    }

    #[test]
    fn facts_name_the_interpreter_and_its_kind() {
        let found = env_of("/p/.venv/bin/python\nTrue\nFalse\n").unwrap();
        assert_eq!(found, env(true, false));
        assert_eq!(env_of("/usr/bin/python3\n"), None);
    }

    // User report: py.run_tests said "pytest is not installed" instead of installing it.
    #[test]
    fn a_venv_installs_with_uv_then_pip_then_ensurepip() {
        let uv = install_steps(&env(true, false), Some("/bin/uv"), "pytest");
        assert_eq!(
            uv,
            [[
                "/bin/uv",
                "pip",
                "install",
                "--quiet",
                "--python",
                "/p/.venv/bin/python",
                "pytest"
            ]]
        );
        let pip = install_steps(&env(true, true), None, "ruff");
        assert_eq!(
            pip,
            [[
                "/p/.venv/bin/python",
                "-m",
                "pip",
                "install",
                "--quiet",
                "ruff"
            ]]
        );
        let bare = install_steps(&env(true, false), None, "ruff");
        assert_eq!(
            bare[0],
            ["/p/.venv/bin/python", "-m", "ensurepip", "--upgrade"]
        );
        assert_eq!(bare.len(), 2);
    }

    #[test]
    fn a_system_python_installs_into_the_user_site() {
        let steps = install_steps(&env(false, true), Some("/bin/uv"), "pytest");
        assert_eq!(steps.len(), 1);
        assert!(steps[0].contains(&"--user".to_owned()));
        assert!(steps[0].contains(&"--break-system-packages".to_owned()));
        assert_eq!(steps[0].last().unwrap(), "pytest");
    }
}
