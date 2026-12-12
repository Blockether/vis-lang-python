"""Run with VIS_HOME pointing to a test install of Vis and vis-lang-python."""

import itertools
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path


def probe(client, project):
    ids = itertools.count(1)

    def send(**fields):
        print(json.dumps({"jsonrpc": "2.0", **fields}), file=client.stdin, flush=True)

    def call(method, **params):
        key = next(ids)
        send(id=key, method=method, params=params)
        for line in client.stdout:
            reply = json.loads(line)
            if reply.get("id") == key:
                assert "error" not in reply, reply
                return reply["result"]
        raise RuntimeError("MCP closed before replying")

    def run(code):
        result = call("tools/call", name="py3", arguments={"code": code})
        assert not result.get("isError"), result
        print(result["content"][0]["text"])

    call(
        "initialize",
        protocolVersion="2025-06-18",
        capabilities={},
        clientInfo={"name": "python-worker-test", "version": "1"},
    )
    send(method="notifications/initialized")
    assert any(t["name"] == "py3" for t in call("tools/list")["tools"])
    run(f"""s = await py.repl_start()
assert s['is_running'] and s['directory'].endswith({project.name!r}), s
await py.repl_eval('kept = 40')
print(s['directory'])""")
    run("""import statistics, time
assert (await py.repl_start(cwd='.'))['is_running']
times = []
for i in range(20):
    start = time.perf_counter()
    r = await py.repl_eval('kept + 2')
    times.append((time.perf_counter() - start) * 1000)
    assert r['value'] == '42', r
print('warm median ms', statistics.median(times))""")
    run("""r = await py.repl_eval('sum([kept, 2]')
assert r['repairs'] and r['value'] == '42' and r['code'].endswith(')'), r
r = await py.repl_eval('kept = 99; if')
assert r['error'] and not r['repairs'], r
r = await py.repl_eval('raise SyntaxError("boom")')
assert 'boom' in r['error'] and not r['repairs'], r
print('repair and parse refusal')""")
    run("""r = await py.repl_eval('while True: pass', timeout_ms=300)
assert 'timed out' in r['error'], r
assert (await py.repl_eval('kept'))['value'] == '40'
assert not (await py.repl_stop())['is_running']
print('interrupted, kept state, stopped')""")


if __name__ == "__main__":
    db = Path(os.environ["VIS_HOME"]).resolve() / "probe.db"
    with tempfile.TemporaryDirectory(prefix="python worker ") as directory:
        with subprocess.Popen(
            ["vis-agent", "mcp", "serve", "--db", str(db)],
            cwd=directory,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as process:
            timeout = threading.Timer(120, process.kill)
            timeout.start()
            try:
                probe(process, Path(directory))
            finally:
                if process.stdin is not None:
                    process.stdin.close()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                timeout.cancel()
