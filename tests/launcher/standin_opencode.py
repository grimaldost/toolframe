"""A stand-in for opencode, for the tests that run the launcher as a process of its own: never collected as a test.

`test_call_checks.Call` writes a command file that runs this program with a scenario, a short Python text, and with what
the launcher gave opencode on its command line. Asked for the canary, it leaves the canary's proof and ends, or runs
`canary.py` when the test wrote one beside the scenario. Otherwise it writes down what it was started with, in
`started.json` beside the scenario, and runs the scenario, whose names are this module's functions: `ask` and `leave`
send requests to the relay as opencode does, with the address and the capability the launcher rendered, and `say` prints
the event lines of `opencode run --format json`.

Nothing here waits for a clock: `wait_for` waits for a file the test writes, and gives up when the test is over.
Standard library only, run with `python -I`."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

HANG_GUARD_S = 120
OVER = 'over'  # the file the test writes when it ends, however it ends
MAIN, OTHER = 'ses_d2b54666cffeF0MGyP5TA1FLGZ', 'ses_d2b382ad1ffe3ZQWUvSNMgwec5'
FOLDER = Path('.')


def canary(nonce: str) -> None:
    """What the canary looks for after a start whose adapter works: the refused marker and the allowed one."""
    for name in ('refused', 'allow'):
        Path(f'{name}-{nonce}.marker').write_text('probe\n', encoding='utf-8')


def note(name: str, value: object = None) -> None:
    """Leave `value` in the file `name`, whole as soon as it is there."""
    draft = FOLDER / f'{name}.draft'
    draft.write_text(json.dumps(value), encoding='utf-8')
    os.replace(draft, FOLDER / name)


def wait_for(name: str) -> None:
    """Wait until the test writes the file `name`; end when the test is over, or when it never comes."""
    deadline = time.monotonic() + HANG_GUARD_S
    while not (FOLDER / name).exists():
        if (FOLDER / OVER).exists() or time.monotonic() > deadline:
            os._exit(99)
        time.sleep(0.02)


def started(argv: list[str]) -> None:
    given = sys.stdin.buffer.read()
    out = os.fstat(1)
    note('started.json', {
        'argv': argv, 'cwd': os.getcwd(), 'pid': os.getpid(), 'env': sorted(os.environ),
        'stdin': {'sha256': hashlib.sha256(given).hexdigest(), 'bytes': len(given)},
        'stdout': {'file': stat.S_ISREG(out.st_mode), 'id': out.st_ino}})


# ---- the requests


def _send(model: str | None, more: dict) -> http.client.HTTPConnection:
    rendered = Path(os.environ['XDG_CONFIG_HOME']) / 'opencode' / 'opencode.json'
    config = json.loads(rendered.read_text(encoding='utf-8'))
    (provider,) = config['providers'].values()
    base = urlsplit(provider['settings']['baseURL'])
    if model is None:
        model = sys.argv[sys.argv.index('--model') + 1].partition('/')[2]
    body = {'model': model, 'messages': [{'role': 'user', 'content': 'go on'}], 'stream': True, **more}
    connection = http.client.HTTPConnection(base.hostname, base.port, timeout=HANG_GUARD_S)
    connection.request('POST', base.path + '/chat/completions', body=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ[provider['env'][0]]})
    return connection


def ask(model: str | None = None, **more) -> int:
    """Send one request, read its answer to the end and give its status; 0 when the connection broke."""
    try:
        connection = _send(model, more)
        answer = connection.getresponse()
        answer.read()
        connection.close()
        return answer.status
    except (OSError, http.client.HTTPException):
        return 0


def leave(model: str | None = None) -> None:
    """Send one request and close the connection once a first word of the answer came."""
    connection = _send(model, {})
    answer, heard = connection.getresponse(), b''
    while b'a word' not in heard:
        heard += answer.read1(65536)
    answer.close()
    connection.close()


# ---- the output


def raw(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def say(kind: str, session: str = MAIN, **fields) -> None:
    """One event line, with the fields every line of opencode 2.2.5 has."""
    raw(json.dumps({'type': kind, 'timestamp': 1798864372670, 'sessionID': session, **fields},
                   ensure_ascii=False, separators=(',', ':')).encode() + b'\n')


def part(kind: str, session: str, **fields) -> dict:
    return {'id': 'prt_2d4ac03be001sTGHkeSNHmcUfH', 'sessionID': session, 'messageID': 'msg_2d4abf0480015A1Uz8xev433Z2',
            'type': kind, **fields}


def step(session: str = MAIN) -> None:
    say('step_start', session, part=part('step-start', session, snapshot='7044f0cba2944cb14dba61641014a464ba10d537'))


def text(words: str, session: str = MAIN) -> None:
    say('text', session, part=part('text', session, text=words, time={'start': 1798888696904, 'end': 1798888697045}))


def failed_tool(tool: str, error: str, session: str = MAIN) -> None:
    state = {'status': 'error', 'input': {'path': 'C:/elsewhere/notes.txt'}, 'error': error,
             'metadata': {'providerCall': {'executed': False}, 'providerResult': {'executed': False}},
             'time': {'start': 1798864946163, 'end': 1798864946310}}
    say('tool_use', session, part=part('tool', session, tool=tool, state=state))


def left_running(name: str) -> None:
    """Start a program that outlives this one with the same standard output open; `name` holds its process id."""
    here = str(Path(__file__).resolve())
    child = subprocess.Popen([sys.executable, '-I', here, '--left', str(FOLDER)], stdin=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    note(name, child.pid)


def main(argv: list[str]) -> None:
    global FOLDER
    if argv[0] == '--left':
        FOLDER = Path(argv[1])
        return wait_for('never')
    nonce = os.environ.get('TOOLFRAME_CANARY_NONCE')
    scenario = Path(argv[0])
    FOLDER = scenario.parent
    if nonce and not scenario.with_name('canary.py').exists():
        return canary(nonce)
    if nonce:
        scenario = scenario.with_name('canary.py')
    else:
        started(argv[1:])
    exec(compile(scenario.read_text(encoding='utf-8'), str(scenario), 'exec'), globals())


if __name__ == '__main__':
    main(sys.argv[1:])
