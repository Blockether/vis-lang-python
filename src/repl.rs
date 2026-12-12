//! The managed Python REPL this extension owns.
//!
//! The project's interpreter runs as a persistent child with the eval server in
//! `repl_driver.py`: one JSON request per line in, one atomic reply file. Globals live between evaluations, which makes it a REPL and not a
//! series of scripts.
//!
//! There is one runtime per project directory, held in this worker between tool
//! calls. `stop`, the end of the session and `VIS_LANG_IDLE_S` seconds with no
//! request end it. A runtime outlives the tool call that started it, so it is
//! kept as a `ShellHandle` and bound to the next call when it is used.

use std::{
    cell::RefCell,
    collections::BTreeMap,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

use serde_json::{Value, json};
use vis_extension::{CallContext, Error, services::ShellHandle};
use vis_lang::{ReplResult, ReplSession};

use crate::{errors, interpreter};

/// The eval server the child runs.
const DRIVER: &str = include_str!("repl_driver.py");
/// Runs the driver from the runtime's rendezvous, so the command line stays the
/// same for every start in one directory.
const LOADER: &str = "import os, sys; p = os.path.join(os.environ['VIS_LANG_RENDEZVOUS'], 'driver.py'); sys.argv = [p]; exec(compile(open(p, encoding='utf-8').read(), p, 'exec'), {'__name__': '__main__', '__file__': p})";
/// What an eval that meets a running one is told.
pub const BUSY: &str = "The REPL is busy: code from an earlier eval still runs in it.";
/// Seconds without a request after which the REPL ends itself; 0 never ends it.
pub const DEFAULT_IDLE_S: u64 = 900;
/// Longest a start waits for the first ping.
const STARTUP_LIMIT: Duration = Duration::from_secs(120);
/// How long a launcher may stay quiet: it installs the project first.
const LAUNCHER_QUIET: Duration = Duration::from_secs(60);
/// How long the interpreter may stay quiet before the start fails.
const QUIET_LIMIT: Duration = Duration::from_secs(5);
/// How long an idle driver may take to answer one step.
const POLL: Duration = Duration::from_millis(100);
/// How long interrupted code may take to stop before the REPL counts as busy.
const INTERRUPT_GRACE: Duration = Duration::from_secs(2);
/// How long a ping may take when only the status is asked for.
const STATUS_LIMIT: Duration = Duration::from_secs(1);
/// How many of the child's last log lines a failed start hands back.
const STDERR_TAIL_LINES: usize = 40;
/// Launchers that install the project's packages before the interpreter starts.
const LAUNCHERS: [&str; 2] = ["uv", "poetry"];

/// One interpreter and the dialogue with it.
struct Session {
    answer: PathBuf,
    handle: Option<ShellHandle>,
    cwd: PathBuf,
    cmd: Vec<String>,
    /// Every answer id carries a prefix of this session, so an answer that an
    /// earlier worker's call left behind is never taken for ours.
    prefix: String,
    ids: u64,
    /// What the dependency installation did before this REPL started.
    sync: Option<crate::environment::Sync>,
    /// True while code that ignored an interrupt can still hold the driver.
    stuck: bool,
}

thread_local! {
    static SESSIONS: RefCell<BTreeMap<String, Session>> = const { RefCell::new(BTreeMap::new()) };
}

/// Resolve relative directories against the session, not the worker scratch.
async fn directory(cx: &CallContext, cwd: &str) -> Result<PathBuf, Error> {
    let root = cx
        .session_root()
        .await?
        .ok_or_else(|| errors::failed("the session has no working directory"))?;
    Ok(crate::project::absolute(cwd.trim(), &root).canonicalize()?)
}

/// The id of the REPL of `dir`, stable for the directory.
#[must_use]
pub fn id_of(dir: &Path) -> String {
    // FNV-1a over the path: short, stable, and no dependency for it.
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in dir.to_string_lossy().as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100_0000_01b3);
    }
    let digest: String = format!("{hash:016x}").chars().take(12).collect();
    format!("vis-lang-python-{digest}")
}

/// `path` with the home directory written as `~`.
#[must_use]
pub fn abbreviate_home(path: &Path) -> String {
    let text = path.to_string_lossy().into_owned();
    match std::env::var_os("HOME") {
        Some(home) => {
            let home = home.to_string_lossy().into_owned();
            text.strip_prefix(&home)
                .map_or(text.clone(), |rest| format!("~{rest}"))
        }
        None => text,
    }
}

/// The directory that holds the driver and its replies.
///
/// # Errors
/// The directory cannot be created or written.
async fn rendezvous(cx: &CallContext, dir: &Path) -> Result<PathBuf, Error> {
    let env: BTreeMap<String, String> = cx.host_call("hook-env", ()).await?;
    let scratch = env
        .get("VIS_SESSION_TMPDIR")
        .ok_or_else(|| errors::failed("Missing session scratch"))?;
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let place = Path::new(scratch).join(format!("{}-{}-{nonce}", id_of(dir), std::process::id()));
    std::fs::create_dir(&place)?;
    let driver = place.join("driver.py");
    if !std::fs::read_to_string(&driver).is_ok_and(|text| text == DRIVER) {
        std::fs::write(&driver, DRIVER)
            .map_err(|error| errors::failed(format!("the driver cannot be written: {error}")))?;
    }
    Ok(place)
}

/// The `ping` request body.
fn ping(id: &str) -> Value {
    json!({"op": "ping", "id": id})
}

/// Only accept the atomic reply for this request, not the last eval's.
fn answer(path: &Path, wanted: &str) -> Option<Value> {
    let value: Value = serde_json::from_slice(&std::fs::read(path).ok()?).ok()?;
    (value["id"] == wanted).then_some(value)
}

/// The last `count` non-empty lines of `text`.
#[must_use]
pub fn tail_lines(text: &str, count: usize) -> Vec<String> {
    let mut lines: Vec<String> = text
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(str::to_owned)
        .collect();
    let start = lines.len().saturating_sub(count);
    lines.split_off(start)
}

impl Session {
    fn next_id(&mut self) -> String {
        self.ids += 1;
        format!("{}-{}", self.prefix, self.ids)
    }

    /// Whether the child still runs, by the last status the host gave.
    fn is_alive(&mut self, cx: &CallContext) -> bool {
        let Some(handle) = self.handle.take() else {
            return false;
        };
        let task = handle.attach(cx);
        let is_running = task.is_running();
        self.handle = Some(task.detach());
        is_running
    }

    /// Send one request and wait for the answer that carries its id.
    ///
    /// Returns `None` when `limit` passes, and an error when the child is gone.
    async fn talk(
        &mut self,
        cx: &CallContext,
        request: Value,
        limit: Duration,
    ) -> Result<Option<Value>, Error> {
        let wanted = request
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned();
        let Some(handle) = self.handle.take() else {
            return Err(gone());
        };
        let mut task = handle.attach(cx);
        let line = serde_json::to_string(&request).unwrap_or_default();
        if let Err(error) = task.send(format!("{line}\n"), false).await {
            self.handle = Some(task.detach());
            return Err(error);
        }
        let started = Instant::now();
        loop {
            if let Some(reply) = answer(&self.answer, &wanted) {
                self.handle = Some(task.detach());
                return Ok(Some(reply));
            }
            let elapsed = started.elapsed();
            if elapsed >= limit {
                self.handle = Some(task.detach());
                return Ok(None);
            }
            let delay = if elapsed < Duration::from_millis(25) {
                Duration::from_millis(2)
            } else {
                POLL
            };
            let step = (limit - elapsed).min(delay);
            if let Err(error) = task.wait(Some(step)).await {
                self.handle = Some(task.detach());
                return Err(error);
            }
            if !task.is_running() {
                let text = task.logs().await.unwrap_or_default();
                self.handle = Some(task.detach());
                return Err(closed(&text));
            }
        }
    }

    /// Ask the driver to raise `KeyboardInterrupt` in its running eval.
    async fn interrupt(&mut self, cx: &CallContext) -> bool {
        let Some(handle) = self.handle.take() else {
            return false;
        };
        let task = handle.attach(cx);
        let sent = task.send("!\n", false).await.is_ok();
        self.handle = Some(task.detach());
        sent
    }
}

/// The error for a child that ended while a request was in flight.
fn closed(text: &str) -> Error {
    let said = tail_lines(text, STDERR_TAIL_LINES);
    errors::failed(format!(
        "Python REPL closed the connection; start it again with py.repl_start().{}",
        if said.is_empty() {
            String::new()
        } else {
            format!("\n{}", said.join("\n"))
        }
    ))
}

fn gone() -> Error {
    errors::failed("The Python REPL is not running; start it with py.repl_start().")
}

/// The session of `dir` when it still runs.
fn live(cx: &CallContext, dir: &Path) -> bool {
    let id = id_of(dir);
    let mut found = SESSIONS.with(|sessions| sessions.borrow_mut().remove(&id));
    let Some(session) = found.as_mut() else {
        return false;
    };
    let is_alive = session.is_alive(cx);
    if is_alive {
        SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, found.take().unwrap()));
    }
    is_alive
}

/// A `repl` answer as a session, its detail in plain words.
fn session_of(session: &Session, is_running: bool, happened: &str) -> ReplSession {
    let mut detail = vec![happened.to_owned()];
    if session.stuck {
        detail.push("busy".into());
    }
    if let Some(sync) = &session.sync {
        detail.push(crate::environment::describe(sync, is_running));
    }
    ReplSession {
        language: "python".into(),
        id: id_of(&session.cwd),
        directory: abbreviate_home(&session.cwd),
        command: session.cmd.clone(),
        is_running,
        detail: detail.join(" · "),
    }
}

/// Start a persistent interpreter for `dir`, or keep the live one.
///
/// # Errors
/// The interpreter is missing, or it failed to come up.
pub async fn start(cx: &CallContext, cwd: &str, upgrade: bool) -> Result<ReplSession, Error> {
    let dir = directory(cx, cwd).await?;
    if live(cx, &dir) {
        if upgrade {
            return Err(Error::fault(
                "repl-live",
                "this directory has a live REPL. Its globals are the work, so it is never replaced. Call py.repl_stop, then py.repl_start with upgrade.",
                None,
            ));
        }
        return status(cx, cwd).await;
    }
    let can_sync = crate::policy::can_sync(cx).await?;
    if upgrade && !can_sync {
        return Err(Error::fault(
            "dependency-sync-off",
            "upgrade needs dependency sync. It is off for this session, so no installer runs. Turn dependency sync on, then call py.repl_start with upgrade.",
            None,
        ));
    }
    let sync = crate::environment::sync(cx, &dir, can_sync, upgrade).await?;
    let place = rendezvous(cx, &dir).await?;
    let cmd = interpreter::command_with(cx, &dir, can_sync).await?;
    let quiet = if LAUNCHERS.contains(
        &Path::new(&cmd[0])
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .as_ref(),
    ) {
        LAUNCHER_QUIET
    } else {
        QUIET_LIMIT
    };
    let mut words = cmd.clone();
    words.extend(["-c".to_owned(), LOADER.to_owned()]);
    let limit = idle_limit();
    #[cfg(windows)]
    let shell = cx.powershell("&");
    #[cfg(not(windows))]
    let shell = cx.bash("exec");
    let started = shell
        .args(words)
        .cwd(dir.to_string_lossy())
        .env("VIS_LANG_RENDEZVOUS", place.to_string_lossy())
        .env("VIS_LANG_IDLE_S", limit.to_string())
        .stdin_open(true)
        .wait(Some(Duration::ZERO))
        .await?;
    let mut session = Session {
        answer: place.join("answer.json"),
        handle: Some(started.detach()),
        cwd: dir.clone(),
        cmd: displayed(&cmd),
        prefix: format!("{:x}", std::process::id()),
        ids: 0,
        sync: Some(sync),
        stuck: false,
    };
    await_startup(cx, &mut session, quiet).await?;
    let id = id_of(&dir);
    let answer = session_of(&session, true, "running");
    SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
    Ok(answer)
}

/// The command as the transcript shows it: the loader is elided.
fn displayed(cmd: &[String]) -> Vec<String> {
    let mut shown: Vec<String> = cmd.to_vec();
    shown.push("<vis python driver>".into());
    shown
}

/// How long the REPL may stay idle.
fn idle_limit() -> u64 {
    std::env::var("VIS_LANG_IDLE_S")
        .ok()
        .and_then(|value| value.trim().parse::<f64>().ok())
        .map_or(DEFAULT_IDLE_S, |value| value.max(0.0) as u64)
}

/// Wait for the child's answer to its startup ping.
async fn await_startup(
    cx: &CallContext,
    session: &mut Session,
    quiet: Duration,
) -> Result<(), Error> {
    let deadline = Instant::now() + STARTUP_LIMIT;
    loop {
        let wanted = session.next_id();
        match session.talk(cx, ping(&wanted), quiet).await {
            Ok(Some(_)) => return Ok(()),
            Ok(None) => {}
            Err(error) => return Err(error),
        }
        if Instant::now() >= deadline {
            return Err(errors::failed(format!(
                "Python REPL gave no answer for {} s. {}",
                STARTUP_LIMIT.as_secs(),
                if session.is_alive(cx) {
                    "It still runs."
                } else {
                    "It has ended."
                }
            )));
        }
        if !session.is_alive(cx) {
            return Err(errors::failed(
                "Python REPL exited before it answered its startup ping",
            ));
        }
    }
}

/// Whether `cwd` has a live interpreter, and what launched it.
///
/// # Errors
/// The host refused a step.
pub async fn status(cx: &CallContext, cwd: &str) -> Result<ReplSession, Error> {
    let dir = directory(cx, cwd).await?;
    let id = id_of(&dir);
    let found = SESSIONS.with(|sessions| sessions.borrow_mut().remove(&id));
    let Some(mut session) = found else {
        return Ok(ReplSession {
            language: "python".into(),
            id,
            directory: abbreviate_home(&dir),
            command: Vec::new(),
            is_running: false,
            detail: "not running".into(),
        });
    };
    let wanted = session.next_id();
    let pong = session.talk(cx, ping(&wanted), STATUS_LIMIT).await;
    let detail = match pong {
        Ok(Some(_)) => {
            session.stuck = false;
            "running"
        }
        Ok(None) => {
            session.stuck = true;
            BUSY
        }
        Err(error) if session.is_alive(cx) => {
            SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
            return Err(error);
        }
        Err(_) => return Ok(session_of(&session, false, "not running")),
    };
    let answer = session_of(&session, true, detail);
    SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
    Ok(answer)
}

/// Stop this directory's interpreter. Safe when none is running.
///
/// # Errors
/// The host refused the stop.
pub async fn stop(cx: &CallContext, cwd: &str) -> Result<ReplSession, Error> {
    let dir = directory(cx, cwd).await?;
    let id = id_of(&dir);
    let found = SESSIONS.with(|sessions| sessions.borrow_mut().remove(&id));
    let Some(session) = found else {
        return Ok(ReplSession {
            language: "python".into(),
            id,
            directory: abbreviate_home(&dir),
            command: Vec::new(),
            is_running: false,
            detail: "not running".into(),
        });
    };
    let answer = session_of(&session, false, "stopped");
    if let Some(handle) = session.handle {
        let mut task = handle.attach(cx);
        task.cancel().await?;
    }
    Ok(answer)
}

/// Evaluate `code` in the live interpreter, keeping globals between calls.
///
/// # Errors
/// No interpreter runs in that directory, the eval passed `timeout_ms`, or the
/// host refused a step.
pub async fn eval(
    cx: &CallContext,
    cwd: &str,
    code: &str,
    timeout_ms: u64,
) -> Result<ReplResult, Error> {
    let dir = directory(cx, cwd).await?;
    let id = id_of(&dir);
    let mut session = SESSIONS
        .with(|sessions| sessions.borrow_mut().remove(&id))
        .ok_or_else(gone)?;
    if !session.is_alive(cx) {
        return Err(gone());
    }
    if session.stuck {
        SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
        return Err(errors::failed(BUSY));
    }
    let wanted = session.next_id();
    let request = json!({"code": code, "id": wanted.clone()});
    let began = Instant::now();
    let limit = Duration::from_millis(timeout_ms.max(1));
    let mut answer = session.talk(cx, request, limit).await;
    // Only the compile step sets syntax. A runtime SyntaxError must never replay code.
    let mut accepted = None;
    if let Ok(Some(original)) = &answer
        && original.get("syntax").is_some_and(Value::is_object)
    {
        let proposal = crate::repair::repair(code);
        if proposal.changed && proposal.clean && !proposal.fixes.is_empty() {
            let retry = json!({"code": proposal.source, "id": session.next_id()});
            if let Some(left) = limit.checked_sub(began.elapsed()) {
                match session.talk(cx, retry, left).await {
                    Ok(Some(reply)) if reply.get("syntax").is_some_and(Value::is_object) => (),
                    result => {
                        accepted = Some(proposal);
                        answer = result;
                    }
                }
            }
        }
    }
    let answer = match answer {
        Ok(Some(answer)) => answer,
        Ok(None) => {
            let said = format!("Python eval timed out after {timeout_ms}ms");
            let stopped = session.interrupt(cx).await;
            let pong = if stopped {
                let id = session.next_id();
                session
                    .talk(cx, ping(&id), INTERRUPT_GRACE)
                    .await
                    .ok()
                    .flatten()
            } else {
                None
            };
            if pong.is_some() {
                session.stuck = false;
                let answer = result_of(
                    &session,
                    &json!({"exc": format!("{said}. The code was interrupted with KeyboardInterrupt. The REPL answers again, and the changes the code made before it stopped stay.")}),
                    code,
                    began,
                );
                SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
                return Ok(answer);
            }
            session.stuck = true;
            let answer = result_of(
                &session,
                &json!({"exc": format!("{said}, and the code did not stop on KeyboardInterrupt. It can wait in a C call or catch the interrupt. The REPL is busy until the code ends. Call py.repl_stop() to end it, and lose its globals.")}),
                code,
                began,
            );
            SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
            return Ok(answer);
        }
        Err(error) => return Err(error),
    };
    let mut answer = result_of(&session, &answer, code, began);
    if let Some(proposal) = accepted {
        answer.repairs = proposal.notes();
        answer.code = proposal.source;
    }
    SESSIONS.with(|sessions| sessions.borrow_mut().insert(id, session));
    Ok(answer)
}

/// One driver answer as a `ReplResult`. Keep the code that actually ran.
fn result_of(session: &Session, answer: &Value, code: &str, began: Instant) -> ReplResult {
    let text = |key: &str| {
        answer
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned()
    };
    let out = text("out");
    let err = text("err");
    let exc = text("exc");
    let syntax = answer.get("syntax").cloned().unwrap_or(Value::Null);
    let message = if syntax.is_null() {
        exc.clone()
    } else {
        format!(
            "Line {}, column {}: {}. The code was not evaluated.\nNo safe repair exists. Fix the syntax, then evaluate again.\n{}",
            syntax.get("line").and_then(Value::as_u64).unwrap_or(0),
            syntax.get("column").and_then(Value::as_u64).unwrap_or(0),
            syntax
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or_default(),
            exc
        )
    };
    ReplResult {
        language: "python".into(),
        id: id_of(&session.cwd),
        value: text("value"),
        output: format!("{out}{err}"),
        error: message,
        duration_ms: u64::try_from(began.elapsed().as_millis()).unwrap_or(u64::MAX),
        is_running: true,
        code: code.to_owned(),
        repairs: Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::process::{Command, Stdio};

    #[test]
    fn the_id_of_a_directory_is_stable_and_differs_between_directories() {
        let one = Path::new("/p/app");
        assert_eq!(id_of(one), id_of(Path::new("/p/app")));
        assert_ne!(id_of(one), id_of(Path::new("/p/other")));
        assert!(id_of(one).starts_with("vis-lang-python-"));
    }

    #[test]
    fn empty_lines_come_off_a_tail() {
        assert_eq!(tail_lines("a\n\n b \n", 1), [" b "]);
    }

    #[test]
    fn the_loader_runs_the_driver_from_the_rendezvous() {
        assert!(LOADER.contains("VIS_LANG_RENDEZVOUS"));
        assert!(LOADER.contains("driver.py"));
    }

    fn python() -> Option<String> {
        let name = if cfg!(windows) { "python" } else { "python3" };
        Command::new(name)
            .arg("--version")
            .output()
            .ok()?
            .status
            .success()
            .then(|| name.to_owned())
    }

    #[test]
    fn the_driver_keeps_globals_and_answers_one_json_line_per_request() {
        let Some(python) = python() else {
            return;
        };
        let place = std::env::temp_dir().join(format!("vis-repl-driver-{}", std::process::id()));
        std::fs::create_dir_all(&place).unwrap();
        let driver = place.join("driver.py");
        std::fs::write(&driver, DRIVER).unwrap();
        let mut child = Command::new(python)
            .args(["-c", LOADER])
            .env("VIS_LANG_RENDEZVOUS", &place)
            .env("VIS_LANG_IDLE_S", "60")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let mut input = child.stdin.take().unwrap();
        let path = place.join("answer.json");
        let mut ask = |request: Value| {
            writeln!(input, "{request}").unwrap();
            input.flush().unwrap();
            let began = Instant::now();
            loop {
                if let Some(reply) = answer(&path, request["id"].as_str().unwrap()) {
                    break reply;
                }
                assert!(began.elapsed() < Duration::from_secs(5));
                std::thread::sleep(Duration::from_millis(2));
            }
        };
        assert_eq!(
            ask(json!({"op": "ping", "id": "a"})),
            json!({"ok": true, "pong": true, "id": "a"})
        );
        let set = ask(json!({"code": "x = 41\nprint('hi')", "id": "b"}));
        assert_eq!(set["ok"], true);
        assert_eq!(set["out"], "hi\n");
        let kept = ask(json!({"code": "x + 1", "id": "c"}));
        assert_eq!(kept["value"], "42");
        let multi = ask(json!({"code":"a = 40\na + 2", "id":"multi"}));
        assert_eq!(multi["value"], "42");
        let raised = ask(json!({"code":"a += 1\nraise SyntaxError('runtime')", "id":"runtime"}));
        assert!(raised["syntax"].is_null());
        let invalid = ask(json!({"code":"a += 1\nreturn 1", "id":"bad"}));
        assert_eq!(invalid["syntax"]["line"], 2);
        assert_eq!(ask(json!({"code":"a", "id":"once"}))["value"], "41");
        let large = ask(json!({"code": "print('a' * 200000)", "id": "big"}));
        assert_eq!(large["out"].as_str().unwrap().len(), 200001);
        assert!(answer(&path, "c").is_none());
        let broken = ask(json!({"code": "def f(:\n  pass", "id": "d"}));
        assert_eq!(broken["ok"], false);
        assert_eq!(broken["syntax"]["line"], 1);
        let raised = ask(json!({"code": "1/0", "id": "e"}));
        assert!(
            raised["exc"]
                .as_str()
                .unwrap()
                .contains("ZeroDivisionError")
        );
        drop(input);
        child.wait().unwrap();
        std::fs::remove_dir_all(&place).ok();
    }
}
