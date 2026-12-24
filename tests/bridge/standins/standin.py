"""A stand-in hook script for the runner's tests.

It reads the payload on stdin and does what its arguments say: record the payload and its process id, sleep, mark
that it started and wait for another's mark, write to stdout and stderr, and exit with a code (or with the code an
environment variable it is named holds, when that variable is set). The tests copy it into a temporary plugin root's
`hooks/` folder under the names they need, so that each entry has its own script stem.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time
from pathlib import Path

WAIT_GUARD_S = 60.0  # a hang guard only: no test's verdict depends on how long a wait took
# A child that holds the stdout it inherited and never ends on its own: only a kill ends it.
HOLD_FOREVER = 'import time\nwhile True:\n    time.sleep(3600)'


def payload_of(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--sleep', type=float, default=0.0)
    parser.add_argument('--exit', type=int, default=0)
    parser.add_argument('--mark', default=None, help='write this file before --wait-for')
    parser.add_argument('--wait-for', default=None,
                        help=f'wait until this file exists; exit 1 after {WAIT_GUARD_S:g} s without it')
    parser.add_argument('--stdout', default='')
    parser.add_argument('--stderr', default='')
    parser.add_argument('--record', default=None)
    parser.add_argument('--exit-from-env', default=None)
    parser.add_argument('--no-stdin', action='store_true', help='never read stdin')
    parser.add_argument('--hold-stdout', type=float, default=0.0,
                        help='leave a child that keeps stdout open this many seconds, then writes --hold-marker')
    parser.add_argument('--hold-marker', default=None)
    parser.add_argument('--meet', default=None,
                        help='a folder: mark this entry started in it, then wait (at most 60 s, a hang guard) until '
                             '--meet-count entries have, and record whether they all met')
    parser.add_argument('--meet-count', type=int, default=2)
    parser.add_argument('--hold-pid', default=None, help='write the process id of the --hold-stdout child here')
    parser.add_argument('--hold-until-killed', action='store_true',
                        help='the --hold-stdout child keeps stdout open until it is killed, never ending on its own')
    parser.add_argument('--orphan-holder', default=None,
                        help='before anything else, start through a go-between process that exits at once a child '
                             'that keeps stdout open until it is killed, and write its process id to this file')
    parser.add_argument('--deny-path', default=None,
                        help='exit 2 when a path of the payload\'s file operations ends with this text')
    args = parser.parse_args()
    started = time.time()
    if args.orphan_holder:
        go_between = (f'import subprocess, sys, pathlib; '
                      f'child = subprocess.Popen([sys.executable, "-I", "-c", {HOLD_FOREVER!r}], '
                      f'stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=subprocess.DEVNULL); '
                      f'pathlib.Path({args.orphan_holder!r}).write_text(str(child.pid), encoding="utf-8")')
        subprocess.run([sys.executable, '-I', '-c', go_between], stdin=subprocess.DEVNULL, stdout=sys.stdout,
                       stderr=subprocess.DEVNULL, check=True)
    text = '' if args.no_stdin else sys.stdin.read()
    met = None
    if args.meet:
        folder = Path(args.meet)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{os.getpid()}.started').write_text('started', encoding='utf-8')
        guard = time.monotonic() + 60
        met = False
        while time.monotonic() < guard:
            if len(list(folder.glob('*.started'))) >= args.meet_count:
                met = True
                break
            time.sleep(0.05)
    if args.record:
        try:
            payload = json.loads(text)
        except ValueError:
            payload = text
        line = {
            'payload': payload,
            'argv': sys.argv[1:],
            'cwd': os.getcwd(),
            'pid': os.getpid(),
            'started': started,
            'met': met,
            'env': {name: os.environ.get(name) for name in ('CLAUDE_PLUGIN_ROOT', 'CLAUDE_PLUGIN_DATA',
                                                            'NoDefaultCurrentDirectoryInExePath')},
        }
        with open(args.record, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    if args.sleep:
        time.sleep(args.sleep)
    if args.mark:
        pathlib.Path(args.mark).write_text('started', encoding='utf-8')
    if args.wait_for:
        deadline = time.monotonic() + WAIT_GUARD_S
        while not os.path.exists(args.wait_for):
            if time.monotonic() > deadline:
                sys.stderr.write(f'stand-in never saw {args.wait_for}')
                return 1
            time.sleep(0.02)
    sys.stdout.write(args.stdout)
    sys.stderr.write(args.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    if args.hold_until_killed:
        child = subprocess.Popen([sys.executable, '-I', '-c', HOLD_FOREVER], stdin=subprocess.DEVNULL,
                                 stdout=sys.stdout, stderr=subprocess.DEVNULL)
        if args.hold_pid:
            pathlib.Path(args.hold_pid).write_text(str(child.pid), encoding='utf-8')
    elif args.hold_stdout:
        code = (f'import time, pathlib; time.sleep({args.hold_stdout!r}); '
                f'pathlib.Path({args.hold_marker!r}).write_text("held")' if args.hold_marker
                else f'import time; time.sleep({args.hold_stdout!r})')
        child = subprocess.Popen([sys.executable, '-I', '-c', code], stdin=subprocess.DEVNULL, stdout=sys.stdout,
                                 stderr=subprocess.DEVNULL)
        if args.hold_pid:
            pathlib.Path(args.hold_pid).write_text(str(child.pid), encoding='utf-8')
    if args.deny_path and isinstance(payload_of(text), dict):
        profile = payload_of(text).get('tool_profile') or {}
        operations = (profile.get('input') or {}).get('operations') or []
        named = [op.get(key) for op in operations for key in ('path', 'from', 'to') if isinstance(op.get(key), str)]
        if any(path.endswith(args.deny_path) for path in named):
            sys.stderr.write(f'stand-in denies {args.deny_path}')
            return 2
    if args.exit_from_env and os.environ.get(args.exit_from_env):
        return int(os.environ[args.exit_from_env])
    return args.exit


if __name__ == '__main__':
    sys.exit(main())
