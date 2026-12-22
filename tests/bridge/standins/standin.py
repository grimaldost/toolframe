"""A stand-in hook script for the runner's tests.

It reads the payload on stdin and does what its arguments say: record the payload, sleep, write to stdout and stderr,
and exit with a code (or with the code an environment variable it is named holds, when that variable is set). The
tests copy it into a temporary plugin root's `hooks/` folder under the names they need, so that each entry has its
own script stem.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def payload_of(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--sleep', type=float, default=0.0)
    parser.add_argument('--exit', type=int, default=0)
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
    parser.add_argument('--deny-path', default=None,
                        help='exit 2 when a path of the payload\'s file operations ends with this text')
    args = parser.parse_args()
    started = time.time()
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
            'started': started,
            'met': met,
            'env': {name: os.environ.get(name) for name in ('CLAUDE_PLUGIN_ROOT', 'CLAUDE_PLUGIN_DATA',
                                                            'NoDefaultCurrentDirectoryInExePath')},
        }
        with open(args.record, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    if args.sleep:
        time.sleep(args.sleep)
    sys.stdout.write(args.stdout)
    sys.stderr.write(args.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    if args.hold_stdout:
        code = (f'import time, pathlib; time.sleep({args.hold_stdout!r}); '
                f'pathlib.Path({args.hold_marker!r}).write_text("held")' if args.hold_marker
                else f'import time; time.sleep({args.hold_stdout!r})')
        subprocess.Popen([sys.executable, '-I', '-c', code], stdin=subprocess.DEVNULL, stdout=sys.stdout,
                         stderr=subprocess.DEVNULL)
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
