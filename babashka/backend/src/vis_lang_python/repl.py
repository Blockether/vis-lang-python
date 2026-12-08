"""The managed Python REPL this extension owns.

`py.repl_start`, `py.repl_status`, `py.repl_stop` and `py.repl_eval` reach this
module. It installs the project's dependencies (see `environment`), then
launches the project's own interpreter as a persistent child: the project's
environment, Poetry, a `.venv` or `python3`. The child runs a small line-framed
eval server.
One JSON request goes in per line, and one JSON answer comes out per line.
Globals live between evaluations. That is what makes it a REPL and not a series
of scripts.

There is one runtime per project directory. This extension owns it, and the
workspace jail confines it like everything else that a language tool starts.
The runtime holds its own channels open and runs under a shell id, so it
outlives a sandbox restart: the next Python process attaches to it, with its
globals. `stop`, the end of the session and 15 minutes with no request end it.
"""

from __future__ import annotations

import atexit
import hashlib
import itertools
import json
import os
import secrets
import shlex
import shutil
import threading
import time
from pathlib import Path

from vis_lang_interface import RuntimeGone, process, runtime
from vis_lang_interface.process import attach_shell

from vis_lang_python import environment
from vis_lang_python.environment import is_uv_marked as _is_uv_project
from vis_lang_python.environment import venv_python as _venv_python

DRIVER = r"""import sys, os, json, io, ast, signal, threading, contextlib, pprint, traceback, time

_G = {'__name__': '__vis_repl__'}

# The protocol gets its own copies of the two channels. User code never reaches
# them: its stdin reads nothing, and its stdout goes to the log on stderr. A
# rebound or closed sys.stdout cannot swallow an answer (Blockether/vis#440).
_REQUESTS = os.fdopen(os.dup(0), 'r', encoding='utf-8')
_ANSWERS = os.fdopen(os.dup(1), 'w', encoding='utf-8')
_null = os.open(os.devnull, os.O_RDONLY)
os.dup2(_null, 0)
os.close(_null)
os.dup2(2, 1)
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

_busy = [False]
_gate = threading.Lock()
_EVAL_THREAD = threading.get_ident()


def _on_sigint(signum, frame):
    # Only an eval stops. A signal that arrives between requests is dropped.
    if _busy[0]:
        raise KeyboardInterrupt


try:
    # Only the main thread can take signals. There SIGINT also wakes a blocking
    # call such as time.sleep.
    signal.signal(signal.SIGINT, _on_sigint)
    _BY_SIGNAL = True
except ValueError:
    # `vis-agent python --shared` runs this file on another thread. There an
    # asynchronous exception stops Python code, but not a blocking C call.
    _BY_SIGNAL = False


def _stop_eval():
    with _gate:
        if not _busy[0]:
            return
        if _BY_SIGNAL:
            signal.pthread_kill(_EVAL_THREAD, signal.SIGINT)
        else:
            import ctypes
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(_EVAL_THREAD), ctypes.py_object(KeyboardInterrupt))


def _watch(path):
    # One byte on the interrupt FIFO asks to stop the running eval.
    fd = os.open(path, os.O_RDWR)
    while os.read(fd, 1):
        _stop_eval()


try:
    _STOP = os.path.join(os.path.dirname(__file__), 'interrupt')
    if not os.path.exists(_STOP):
        os.mkfifo(_STOP)
    threading.Thread(target=_watch, args=(_STOP,), name='vis-repl-interrupt',
                     daemon=True).start()
except OSError:
    # Without the FIFO a timeout cannot stop the code; the host reports it busy.
    pass


class _Capture(io.TextIOWrapper):
    # A real text stream, so code can call reconfigure() or write to .buffer.
    def __init__(self):
        super().__init__(io.BytesIO(), encoding='utf-8',
                         errors='backslashreplace', write_through=True)

    def getvalue(self):
        try:
            self.flush()
            return self.buffer.getvalue().decode('utf-8', 'replace')
        except ValueError:
            return ''


def _repr(value):
    try:
        s = repr(value)
        # A long container reads better laid out by pprint, one item per line;
        # text stays one literal and a huge value keeps its plain repr.
        if 88 < len(s) <= 8000 and not isinstance(value, (str, bytes, bytearray)):
            s = pprint.pformat(value, width=88, sort_dicts=False)
    except Exception as ex:
        s = '<unreprable ' + type(value).__name__ + ': ' + str(ex) + '>'
    return s[:8000]


def _safe(o, depth=0):
    # Make a REAL Python object representable as JSON-safe nested data so the
    # model can read its actual fields, not just an opaque repr. Handles
    # primitives, list/tuple/set, dict, namedtuples (_asdict), numpy/pandas
    # (tolist/to_dict), and plain objects (__dict__, tagged with __type__);
    # anything else degrades to repr. Bounded by depth + per-collection cap.
    if depth > 6:
        return repr(o)
    if o is None or isinstance(o, (bool, int, float, str)):
        return o
    if isinstance(o, (list, tuple)):
        return [_safe(x, depth + 1) for x in list(o)[:1000]]
    if isinstance(o, (set, frozenset)):
        return [_safe(x, depth + 1) for x in list(o)[:1000]]
    if isinstance(o, dict):
        return {str(k): _safe(v, depth + 1) for k, v in list(o.items())[:1000]}
    for attr in ('_asdict', 'tolist', 'to_dict'):
        f = getattr(o, attr, None)
        if callable(f):
            try:
                return _safe(f(), depth + 1)
            except Exception:
                pass
    dd = getattr(o, '__dict__', None)
    if isinstance(dd, dict) and dd:
        out = {'__type__': type(o).__name__}
        for k, v in list(dd.items())[:1000]:
            out[str(k)] = _safe(v, depth + 1)
        return out
    # OPAQUE object — can't be turned into data (file handle, generator, model,
    # connection, C-extension object). It is NOT lost: it stays LIVE in the
    # REPL's globals, so bind it to a name (`m = load_model()`) and keep calling
    # it in later evals. Here we just describe it — type, repr, and (top level)
    # its public attributes/methods — so the model knows what it can do with it.
    info = {'__type__': type(o).__name__, '__repr__': _repr(o), '__opaque__': True}
    if depth == 0:
        attrs = [n for n in dir(o) if not n.startswith('_')][:50]
        if attrs:
            info['__attrs__'] = attrs
    return info


def _compiled(code):
    block = ast.parse(code, '<repl>', 'exec')
    body = block.body
    if body and isinstance(body[-1], ast.Expr):
        pre = compile(ast.Module(body[:-1], []), '<repl>', 'exec')
        return pre, compile(ast.Expression(body[-1].value), '<repl>', 'eval')
    return compile(block, '<repl>', 'exec'), None


def _run(code):
    out = _Capture()
    err = _Capture()
    value = None
    ok = True
    exc = None
    syntax = None
    has_value = False
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            # Compile all of the code before any of it runs. Code that does not
            # parse runs nothing, and the answer says where it stops.
            try:
                pre, last = _compiled(code)
            except SyntaxError as e:
                syntax = {'line': e.lineno or 0, 'column': e.offset or 0,
                          'message': e.msg}
                raise
            _busy[0] = True
            try:
                exec(pre, _G)
                if last is not None:
                    has_value = True
                    value = eval(last, _G)
            finally:
                with _gate:
                    _busy[0] = False
    except BaseException as e:
        ok = False
        if syntax is None:
            exc = traceback.format_exc()
        else:
            exc = ''.join(traceback.format_exception_only(type(e), e))
    has_v = has_value and value is not None
    try:
        data = _safe(value) if has_v else None
    except Exception:
        data = None
    return {'ok': ok,
            'out': out.getvalue(),
            'err': err.getvalue(),
            'value': (_repr(value) if has_v else None),
            'data': data,
            'type': (type(value).__name__ if has_v else None),
            'exc': exc,
            'syntax': syntax}


def _answer(res):
    _ANSWERS.write(json.dumps(res) + '\n')
    _ANSWERS.flush()


def _serve(line):
    line = line.strip()
    if not line:
        return
    try:
        req = json.loads(line)
    except Exception:
        _answer({'ok': False, 'exc': 'bad request'})
        return
    res = {'ok': True, 'pong': True} if req.get('op') == 'ping' else _run(req.get('code', ''))
    if 'id' in req:
        res['id'] = req['id']
    _answer(res)


# The REPL ends itself after VIS_LANG_IDLE_S seconds (default 900, 0 = never)
# without a request, but never while a request runs. A kept REPL outlives the
# Python process that started it, so nobody else can end it.
_activity = {'serving': False, 'since': time.monotonic()}
_activity_gate = threading.Lock()


def _idle_limit():
    try:
        return max(0.0, float(os.environ.get('VIS_LANG_IDLE_S') or 900))
    except ValueError:
        return 900.0


def _mark(serving):
    with _activity_gate:
        _activity['serving'] = serving
        _activity['since'] = time.monotonic()


def _watch_idle(limit):
    while True:
        time.sleep(min(60.0, max(0.05, limit / 10)))
        with _activity_gate:
            if _activity['serving'] or time.monotonic() - _activity['since'] < limit:
                continue
            os.write(2, ('vis-lang-python: no request for %g s, so the REPL ends\n' % limit).encode())
            os._exit(0)


def _main():
    limit = _idle_limit()
    if limit > 0:
        threading.Thread(target=_watch_idle, args=(limit,), name='vis-repl-idle',
                         daemon=True).start()
    for line in _REQUESTS:
        _mark(True)
        try:
            _serve(line)
        except KeyboardInterrupt:
            # A late interrupt for an eval that already ended. The REPL lives on.
            pass
        finally:
            _mark(False)


_main()
"""

BUSY = "The REPL is busy: code from an earlier eval still runs in it."

STDERR_TAIL_LINES = 40
"""How many of the child's last stderr lines a failed start hands back."""

LOADER = (
    "import os, sys; "
    "p = os.path.join(os.environ['VIS_LANG_RENDEZVOUS'], 'driver.py'); "
    "sys.argv = [p]; "
    "exec(compile(open(p, encoding='utf-8').read(), p, 'exec'), "
    "{'__name__': '__main__', '__file__': p})"
)
"""Runs the driver from the runtime's rendezvous. The command line stays the same
for every start in one directory, so a later process finds the runtime by it."""

PING_TIMEOUT_S = 5.0
"""How long a started interpreter can stay quiet before its startup ping fails."""

LAUNCHER_QUIET_S = 60.0
"""How long a launcher can stay quiet before the startup fails.

`uv run` and `poetry run` install the project's packages before the interpreter
starts. `vis-agent python --shared` prepares the embedded runtime first, which
takes seconds. Their progress output keeps the wait open, so only silence counts."""

LAUNCHERS = ("uv", "poetry", "vis-agent")

STARTUP_POLL_S = 0.25
"""How often a start looks at the child while it waits for the ping answer."""
DEFAULT_EVAL_TIMEOUT_S = 30.0

INTERRUPT_GRACE_S = 2.0
"""How long interrupted code may take to stop before the REPL counts as busy."""

ANSWER_CHECK_S = 1.0
"""How long an idle driver may take to answer a ping."""

PROBE_TIMEOUT_S = 60
"""Seconds the check run after a silent failed start can take."""

_REPLS: dict[str, _Repl] = {}
_REPLS_LOCK = threading.RLock()


def _text(value) -> str:
    return "" if value is None else str(value)


def abbreviate_home(path: str) -> str:
    home = os.path.expanduser("~")
    if home and path.startswith(home):
        return "~" + path[len(home) :]
    return path


def _project_dir(options) -> str:
    """The real path of the directory that this call names. `tools.session_root`
    resolves a relative `cwd` against the session before it reaches here. A
    direct caller gets the process directory."""
    raw = options.get("cwd") if isinstance(options, dict) else None
    return os.path.realpath(os.path.expanduser(_text(raw) or os.getcwd()))


def _repl_id(options, cwd: str) -> str:
    for key in ("id", "repl_id"):
        value = options.get(key) if isinstance(options, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "pyrepl:" + cwd


SHARED_MISSING = (
    "python.environment is shared, but vis-agent is not on PATH. Install vis-agent,"
    " or set python.environment to project in vis.yml."
)
BROKEN_ENVIRONMENT = (
    "The project's .venv is not a valid Python environment. Recreate it with"
    " `uv sync`, or set `python: {environment: shared}` in vis.yml to run with"
    " Vis shared packages."
)


def detect_command(
    cwd: str, *, shared: bool = False, can_sync: bool = True
) -> list[str]:
    """The argv PREFIX that launches a project-aware Python in `cwd`.

    With `shared`, the project's `python.environment` is `shared`: the prefix is
    `vis-agent python --shared` of the Vis that hosts this process. It imports
    Vis shared packages and never reads `.venv`. Otherwise the first match wins, in this order: uv, Poetry, a
    project virtualenv, the system interpreter, then the Python of Vis on a
    machine that has none. uv needs `uv.lock` or
    `[tool.uv]`, plus `uv` on PATH. Poetry needs `poetry.lock`, plus `poetry` on
    PATH. With `can_sync=False`, skip launchers that can create or change the
    project environment."""
    if shared:
        found = process.vis_python()
        if not found.is_available:
            raise RuntimeError(SHARED_MISSING)
        return found.python(shared=True)
    root = Path(cwd)
    if can_sync:
        if _is_uv_project(root) and shutil.which("uv"):
            return ["uv", "run", "python"]
        if (root / "poetry.lock").is_file() and shutil.which("poetry"):
            return ["poetry", "run", "python"]
    venv = _venv_python(root)
    if venv:
        return [venv]
    for name in ("python3", "python"):
        if shutil.which(name):
            return [name]
    found = process.vis_python()
    return found.python(shared=True) if found.is_available else ["python"]


def environment_hint(output: str) -> str:
    """The fix for a broken project environment that `output` reports, or ""."""
    return BROKEN_ENVIRONMENT if "not a valid Python environment" in output else ""


def exit_meaning(code) -> str:
    """What a shell exit status says about why a child stopped, or ""."""
    if not isinstance(code, int) or isinstance(code, bool):
        return ""
    if code == 126:
        return "the command was found but could not run (no permission, or a jail refused it)"
    if code == 127:
        return "the command was not found"
    if code > 128:
        return f"it was killed by signal {code - 128}"
    if code < 0:
        return f"it was killed by signal {-code}"
    return ""


def _probe(cmd: list[str], cwd: str, env: dict) -> dict:
    """Run the interpreter of a failed start once in the foreground.

    A kept REPL that exits at once can leave an empty log. This run uses the same
    interpreter, directory, environment and grants, and keeps its own output. So
    a launcher or jail error shows, and a working run shows that only the kept
    REPL failed."""
    argv = [*cmd[:-2], "-c", "import sys; print(sys.version)"]
    try:
        done = process.run(
            argv,
            cwd=cwd,
            timeout_s=PROBE_TIMEOUT_S,
            env=env,
        )
    except Exception as ex:
        return {"error": str(ex)}
    said = [line for line in f"{done.out}\n{done.err}".splitlines() if line.strip()]
    return {"exit": done.exit_code, "output": said[-STDERR_TAIL_LINES:]}


def _child_environment(values) -> dict:
    """One call's environment DELTA over what the runtime inherits — this
    worker's own environment, the project's `.env` and `environment:`
    declarations included. A name mapped to None is UNSET for the runtime."""
    delta = {}
    for name, value in (values or {}).items():
        delta[str(name)] = None if value is None else str(value)
    return delta


class ReplError(RuntimeError):
    """A REPL call that cannot be served — down, timed out, or dead."""


class _FilesUnavailable(ReplError):
    """The known shell is live, but its rendezvous cannot be opened."""

    def __init__(self, shell, cmd):
        super().__init__(
            "The live REPL files are unavailable. Call py.repl_stop() to end it."
        )
        self.shell, self.cmd = shell, cmd


class ReplTimeout(ReplError):
    """A request whose answer did not come within its budget."""


class _Repl:
    """One interpreter runtime and the framed conversation with it."""

    def __init__(
        self, live, cwd: str, cmd: list[str], env_fingerprint, place=None, inputs=None
    ):
        self.live = live
        self.cwd = cwd
        self.cmd = cmd
        self.env_fingerprint = dict(env_fingerprint or {})
        # The digest of the dependency files that this REPL's environment holds.
        # None for a REPL that an earlier version of this extension started.
        self.inputs = inputs
        # The rendezvous directory, which holds the driver's interrupt FIFO.
        self.place = place
        # True while code that ignored an interrupt can still hold the driver.
        self.stuck = False
        self.started_at = time.time()
        # A kept interpreter can still hold answers to an earlier Python
        # process's calls, so every id carries a prefix of this object's own.
        self.prefix = secrets.token_hex(4)
        self.ids = itertools.count(1)
        # The driver evaluates one request at a time: a call's timeout starts
        # when its turn comes.
        self.lock = threading.Lock()

    @property
    def pid(self) -> int:
        return self.live.pid

    def is_alive(self) -> bool:
        return self.live.is_running

    def exit_code(self):
        return self.live.exit_code

    def log_size(self):
        """How much the child has printed to its log so far. Progress output
        makes it grow, also when a spinner redraws the same line."""
        try:
            return self.live.shell.logs(lines=1).get("next_offset")
        except Exception:
            return None

    def stderr_tail(self) -> list[str]:
        # Whatever the interpreter says about itself stays on its own log, which
        # this reads back the moment the runtime is found dead. The pause is for
        # the loaded machine that has not written it yet: without it a dead
        # launch can answer with no tail at all, losing the one line that
        # explains it.
        deadline = time.time() + 0.5
        tail = self.live.log_tail(STDERR_TAIL_LINES)
        while not tail and time.time() < deadline:
            time.sleep(0.01)
            tail = self.live.log_tail(STDERR_TAIL_LINES)
        return tail

    def displayed_cmd(self) -> list[str]:
        # The loader the interpreter runs is elided: this argv rides into
        # `status`, the resource registry and the footer.
        return [*self.cmd[:-2], "<vis python driver>"]

    def request(
        self, payload: dict, timeout_s: float, *, is_stopped_when_gone: bool = True
    ) -> dict:
        try:
            with self.lock:
                wanted = f"{self.prefix}-{next(self.ids)}"
                return self.live.request(
                    dict(payload, id=wanted), timeout_s, wants=wanted
                )
        except RuntimeGone as ex:
            if is_stopped_when_gone:
                self.kill()
            raise ReplError(
                "Python REPL closed the connection; start it again with "
                f"py.repl_start(). ({ex})"
            ) from ex
        except TimeoutError:
            raise ReplTimeout(
                f"Python eval timed out after {int(timeout_s * 1000)}ms"
            ) from None

    def interrupt(self) -> bool:
        """Ask the driver to raise KeyboardInterrupt in its running eval."""
        if not self.place:
            return False
        try:
            fd = os.open(
                os.path.join(self.place, "interrupt"), os.O_WRONLY | os.O_NONBLOCK
            )
        except OSError:
            return False
        try:
            os.write(fd, b"!")
        except OSError:
            return False
        finally:
            os.close(fd)
        return True

    def answers(self, timeout_s: float) -> bool:
        """Whether the driver answers a ping within `timeout_s`, so no code holds it."""
        if not self.lock.acquire(timeout=timeout_s):
            # Another call of this process evaluates right now.
            return False
        try:
            wanted = f"{self.prefix}-{next(self.ids)}"
            pong = self.live.request(
                {"op": "ping", "id": wanted}, timeout_s, wants=wanted
            )
        except (RuntimeGone, TimeoutError):
            return False
        finally:
            self.lock.release()
        is_idle = pong.get("pong") is True
        if is_idle:
            self.stuck = False
        return is_idle

    def timed_out(self, timeout_s: float) -> str:
        """Interrupt the code of a timed-out eval, and say whether it stopped."""
        said = f"Python eval timed out after {int(timeout_s * 1000)}ms"
        if self.interrupt() and self.answers(INTERRUPT_GRACE_S):
            return (
                f"{said}. The code was interrupted with KeyboardInterrupt. The REPL "
                "answers again, and the changes the code made before it stopped stay."
            )
        self.stuck = True
        return (
            f"{said}, and the code did not stop on KeyboardInterrupt. It can wait in "
            "a C call or catch the interrupt. The REPL is busy until the code ends. "
            "Call py.repl_stop() to end it, and lose its globals."
        )

    def kill(self) -> None:
        self.live.stop()

    def detach(self) -> None:
        """Leave the interpreter and its globals running for the next process."""
        self.live.detach()


def shell_id(cwd: str) -> str:
    """The shell id of the REPL for `cwd`.

    The id keeps the REPL across a sandbox restart: the next process that loads
    this extension attaches to it, with its globals.
    """
    digest = hashlib.sha256(cwd.encode("utf-8")).hexdigest()[:12]
    return f"vis-lang-python-{digest}"


def _command(cwd: str, *, shared: bool = False) -> list[str]:
    return [*detect_command(cwd, shared=shared), "-c", LOADER]


def _kept_commands(cwd: str) -> list[list[str]]:
    """The commands that a kept REPL for `cwd` can run: project, then shared."""
    commands = [_command(cwd)]
    if process.vis_python().is_available:
        commands.append(_command(cwd, shared=True))
    return commands


def _is_launcher(command) -> bool:
    """Whether `command` starts a launcher, which can be quiet for seconds.

    The Vis that hosts this process can be a JVM or a binary with another name,
    so its own launcher counts whatever its first program is.
    """
    if Path(command[0]).name in LAUNCHERS:
        return True
    launcher = process.vis_python().launcher
    return bool(launcher) and tuple(command[: len(launcher)]) == launcher


def _await_startup(repl: _Repl) -> dict:
    """The child's answer to its startup ping.

    `uv run` and `poetry run` create the environment and install the project's
    packages before the interpreter starts. That can take minutes. So the wait
    has no fixed deadline: it continues while the child lives and its log grows.
    It fails at once when the child exits. It also fails after a quiet period
    with no output and no answer. A cancel stops the wait at any time.
    """
    quiet_s = LAUNCHER_QUIET_S if _is_launcher(repl.cmd) else PING_TIMEOUT_S
    outcome: dict = {}

    def ping():
        # The host refuses host calls on this thread (Blockether/vis#389). So
        # this thread never stops the child: the calling thread checks it and
        # cleans up.
        try:
            outcome["pong"] = repl.request(
                {"op": "ping"}, float("inf"), is_stopped_when_gone=False
            )
        except BaseException as ex:
            outcome["error"] = ex

    waiter = threading.Thread(target=ping, name="vis-lang-python-startup", daemon=True)
    waiter.start()
    seen = repl.log_size()
    quiet_since = time.monotonic()
    while True:
        waiter.join(STARTUP_POLL_S)
        if not waiter.is_alive():
            break
        if not repl.is_alive():
            raise ReplError("Python REPL exited before it answered its startup ping")
        size = repl.log_size()
        if size != seen:
            seen, quiet_since = size, time.monotonic()
        elif time.monotonic() - quiet_since >= quiet_s:
            raise ReplError(
                f"Python REPL gave no output and no answer for {quiet_s:g}s"
            )
    if "error" in outcome:
        raise outcome["error"]
    return outcome["pong"]


def _kept_directory(command) -> str | None:
    """The rendezvous directory in the shell line of a kept REPL, or None."""
    try:
        words = shlex.split(str(command or ""))
    except ValueError:
        return None
    for word in words:
        if word.startswith("3<>"):
            return os.path.dirname(word[3:])
    return None


def _placed(place, name: str) -> dict:
    """A JSON object that the start of a kept REPL placed in its rendezvous."""
    if place is None:
        return {}
    try:
        with open(os.path.join(place, name), encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _kept_fingerprint(command) -> dict:
    """The environment fingerprint that the start of a kept REPL placed."""
    return _placed(_kept_directory(command), "env.json")


def _kept_start(command) -> tuple[list[str] | None, str | None]:
    """The command and the dependency digest that the start of a kept REPL placed.

    The project's files can select another interpreter now than at the start:
    an installation made a `.venv`, or a `requirements.txt` is new. The placed
    command still finds the REPL, so that it is never replaced.
    """
    placed = _placed(_kept_directory(command), "start.json")
    cmd = placed.get("cmd")
    if not isinstance(cmd, list) or not all(isinstance(part, str) for part in cmd):
        cmd = None
    inputs = placed.get("inputs")
    return cmd, inputs if isinstance(inputs, str) else None


def _kept(cwd: str) -> _Repl | None:
    """The REPL that an earlier Python process left running for `cwd`, or None.

    It never starts an interpreter, and it never stops one that runs another
    command: the globals of a live REPL are the user's work.
    """
    sid = shell_id(cwd)
    try:
        shell = attach_shell(sid)
    except Exception:
        return None
    if shell.poll() is not None:
        return None
    command = str(shell.command or "")
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    cmd = words[1:-4]
    place = _kept_directory(command)
    requests = os.path.join(place or "", "requests")
    answers = os.path.join(place or "", "answers")
    if (
        words[:1] != ["exec"]
        or len(cmd) < 3
        or cmd[-2:] != ["-c", LOADER]
        or not os.path.isabs(place or "")
        or words[-4:]
        != [f"3<>{requests}", f"4<>{answers}", f"<{requests}", f">{answers}"]
        or not shell.cwd
        or os.path.realpath(cwd) != os.path.realpath(shell.cwd)
    ):
        raise ReplError("Cannot recognize the live REPL command. It was not stopped.")
    if not os.path.isfile(os.path.join(place, "driver.py")):
        raise _FilesUnavailable(shell, cmd)
    try:
        meeting = runtime.Rendezvous(path=place).open()
    except OSError as ex:
        raise _FilesUnavailable(shell, cmd) from ex
    _, inputs = _kept_start(command)
    live = runtime.Runtime(shell, meeting, cmd, cwd, kept=True)
    kept = _Repl(live, cwd, cmd, _kept_fingerprint(command), place, inputs)
    # An earlier process may have left code running in it.
    kept.stuck = True
    return kept


def _live(cwd: str) -> _Repl | None:
    with _REPLS_LOCK:
        repl = _REPLS.get(cwd)
        if repl is not None and not repl.is_alive():
            _REPLS.pop(cwd, None)
            return None
        if repl is None:
            repl = _kept(cwd)
            if repl is not None:
                _REPLS[cwd] = repl
        return repl


def _forget(cwd: str) -> _Repl | None:
    with _REPLS_LOCK:
        return _REPLS.pop(cwd, None)


def _status(cwd: str, repl: _Repl | None) -> dict:
    """The lifecycle view that every language answers. A key appears only where
    it MEANS something, so a REPL that is down has no pid and no command."""
    answer: dict[str, object] = {
        "result": "status",
        "cwd": cwd,
        "status": "up" if repl else "down",
    }
    if repl:
        answer["running"] = True
        answer["pid"] = repl.pid
        answer["cmd"] = repl.displayed_cmd()
        if repl.env_fingerprint:
            # By NAME and digest only — never a value: this rides into a result,
            # a log and the transcript.
            answer["env"] = dict(repl.env_fingerprint)
    return answer


def status(options=None) -> dict:
    options = options or {}
    cwd = _project_dir(options)
    try:
        repl = _live(cwd)
    except _FilesUnavailable as ex:
        return {
            "result": "status",
            "cwd": cwd,
            "id": _repl_id(options, cwd),
            "status": "up",
            "running": True,
            "pid": ex.shell.pid,
            "cmd": [*ex.cmd[:-2], "<vis python driver>"],
            "message": str(ex),
        }
    answer = _status(cwd, repl)
    if repl is not None and not repl.answers(ANSWER_CHECK_S):
        answer["busy"] = True
        answer["message"] = BUSY
    answer["id"] = _repl_id(options, cwd)
    return answer


def start(options=None) -> dict:
    """Start this worker's Python REPL for `cwd`, or reuse the live one.

    A live REPL is NEVER silently replaced: its globals ARE the session's work.
    So a second start answers `already-running`, and installs nothing under the
    running code; one that asks for an upgrade fails. A new REPL first gets the
    project's dependencies (see `environment.prepare`), with a time limit of its
    own. A start succeeds only after the child answers its protocol ping. A
    failed child is never reported as a usable REPL.
    """
    options = options or {}
    cwd = _project_dir(options)
    # A second start waits for the first one's installation, then finds its REPL.
    with environment.locked(cwd):
        return _start(options, cwd)


def _reachable(cwd):
    """The live REPL for `cwd`, after ending one whose files are gone.

    Such a REPL can no longer be reached, so its state is lost already, and a
    start replaces it instead of failing.
    """
    try:
        return _live(cwd)
    except _FilesUnavailable as ex:
        ex.shell.stop()
        _forget(cwd)
        return None


def _start(options: dict, cwd: str) -> dict:
    repl_id = _repl_id(options, cwd)
    shared = bool(options.get("shared"))
    can_sync = options.get("can_sync", True)
    if not can_sync and options.get("upgrade"):
        raise ValueError(
            "upgrade=True is not allowed when python.dependency_sync is never"
        )
    live = _reachable(cwd)
    if live:
        answer = _status(cwd, live)
        answer["id"] = repl_id
        if (
            can_sync
            and live.inputs is not None
            and live.inputs != environment.inputs(cwd, shared=shared)
        ):
            answer["stale"] = True
        # A REPL IS its environment: reusing one started with other variables would
        # report success for a process that never saw the ones this start asked for.
        wanted = dict(options.get("env_fingerprint") or {})
        differing = sorted(
            name
            for name in {*live.env_fingerprint, *wanted}
            if live.env_fingerprint.get(name) != wanted.get(name)
        )
        if differing:
            answer["result"] = "failed"
            answer["message"] = (
                f"repl_start for {repl_id} is already running with a different env"
                f" ({', '.join(differing)}). There is no restart: repl_stop that REPL,"
                " then start it with this env."
            )
            return answer
        if options.get("upgrade"):
            answer["result"] = "failed"
            answer["message"] = (
                f"repl_start for {repl_id} is already running, and its packages"
                " are not upgraded under the running code. There is no restart:"
                " repl_stop that REPL, then start it with upgrade=True."
            )
            return answer
        answer["result"] = "already-running"
        return answer

    child = _child_environment(options.get("env"))
    ready = (
        environment.prepare(
            cwd, shared=shared, upgrade=bool(options.get("upgrade")), env=child
        )
        if can_sync
        else environment.Environment((), environment.Sync("none"), inputs=None)
    )
    python = tuple(
        ready.python or detect_command(cwd, shared=shared, can_sync=can_sync)
    )
    # The interpreter of an environment runs without `uv run` around it, so the
    # environment's programs get on PATH here.
    child = {**child, **environment.activation(python, child.get("PATH"))}
    if ready.sync.state == "failed" and not ready.python:
        # No environment exists to run in. The installer's words are the answer.
        return {
            "result": "failed",
            "status": "failed",
            "id": repl_id,
            "cwd": cwd,
            "message": "Python REPL was not started: the project's dependencies"
            " could not be installed, and the project has no environment to run in.",
            "sync": ready.sync,
        }
    meeting = runtime.Rendezvous("python", persistent=True).open()
    try:
        # The driver is a file next to the runtime's channels, not 17k of source
        # on a command line the shell would have to carry through intact.
        meeting.place("driver.py", DRIVER)
        # A later process reads the fingerprint back when it attaches.
        meeting.place(
            "env.json", json.dumps(dict(options.get("env_fingerprint") or {}))
        )
        cmd = [*python, "-c", LOADER]
        meeting.place("start.json", json.dumps({"cmd": cmd, "inputs": ready.inputs}))
        live = runtime.start(
            cmd,
            cwd=cwd,
            env=child,
            meeting=meeting,
            shell_id=shell_id(cwd),
        )
    except BaseException:
        meeting.close()
        raise
    repl = _Repl(
        live, cwd, cmd, options.get("env_fingerprint"), meeting.path, ready.inputs
    )
    try:
        pong = _await_startup(repl)
        if pong.get("pong") is not True:
            raise ReplError("Python REPL did not acknowledge its startup ping")
    except BaseException as ex:
        if not isinstance(ex, Exception):
            # A cancelled start leaves no child behind.
            repl.kill()
            raise
        exit_code = repl.exit_code()
        alive = repl.is_alive()
        tail = repl.stderr_tail()
        repl.kill()
        answer = {
            "result": "failed",
            "status": "failed",
            "id": repl_id,
            "pid": repl.pid,
            "cmd": repl.displayed_cmd(),
            "cwd": cwd,
            "message": f"Python REPL failed its startup handshake: {ex}",
        }
        if exit_code is not None:
            answer["exit"] = exit_code
            meaning = exit_meaning(exit_code)
            answer["message"] += f". The interpreter exited with status {exit_code}" + (
                f": {meaning}" if meaning else ""
            )
        if tail:
            answer["log_tail"] = tail
        elif not alive:
            # Blockether/vis#389: the child left no output. Ask the same
            # interpreter again, where its output cannot get lost.
            answer["probe"] = _probe(cmd, cwd, child)
        hint = environment_hint("\n".join(tail or ()))
        if hint:
            answer["message"] += f". {hint}"
        if ready.sync.state == "failed":
            answer["sync"] = ready.sync
        return answer

    with _REPLS_LOCK:
        _REPLS[cwd] = repl
    answer = _status(cwd, repl)
    answer["result"] = "started"
    answer["id"] = repl_id
    answer["sync"] = ready.sync
    return answer


def stop(options=None) -> dict:
    """Stop this worker's interpreter for `cwd`. No-op-safe: with nothing
    managed the result says `not-managed`, not a stop that never happened."""
    options = options or {}
    cwd = _project_dir(options)
    try:
        repl = _live(cwd)
    except _FilesUnavailable as ex:
        ex.shell.stop()
        repl = ex
    else:
        if repl:
            repl.kill()
    _forget(cwd)
    return {
        "result": "stopped" if repl else "not-managed",
        "cwd": cwd,
        "status": "down",
        "id": _repl_id(options, cwd),
    }


def evaluate(options) -> dict:
    """Evaluate `code` in this worker's REPL for `cwd`, with globals persistent
    across calls. Answers `{ok, out, err, value, data, type, exc}` plus the
    `code` that ran, which the REPL op-card shows. `value` is the repr of the
    last expression, and `data` is its JSON-safe structured view. `type` is the
    class name."""
    options = {"code": options} if isinstance(options, str) else (options or {})
    code = options.get("code")
    if code is None:
        code = options.get("source")
    if code is None:
        raise ValueError('repl_eval(python) expects a code string or {"code": ...}')
    cwd = _project_dir(options)
    repl = _live(cwd)
    if repl is None:
        shown = abbreviate_home(cwd)
        raise ReplError(
            f"Python REPL is not up for {shown}; "
            f'call py.repl_start(cwd="{shown}") first'
        )
    timeout_ms = options.get("timeout_ms")
    timeout_s = (float(timeout_ms) / 1000.0) if timeout_ms else DEFAULT_EVAL_TIMEOUT_S
    if repl.stuck and not repl.answers(ANSWER_CHECK_S):
        # Code sent now would run late, after the old code ends.
        raise ReplError(BUSY + " The code was not sent. Call py.repl_stop() to end it.")
    try:
        answer = repl.request({"code": _text(code)}, timeout_s)
    except ReplTimeout:
        raise ReplError(repl.timed_out(timeout_s)) from None
    answer["code"] = _text(code)
    return answer


def detach_all() -> None:
    """Leave every REPL running, kept for the next Python process.

    A sandbox restart ends this Python process. The interpreters live on with
    their globals, and the next call attaches to them. `stop` and the end of
    the session stop them.
    """
    with _REPLS_LOCK:
        live = list(_REPLS.values())
        _REPLS.clear()
    for repl in live:
        repl.detach()


atexit.register(detach_all)
