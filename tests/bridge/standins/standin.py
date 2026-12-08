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
    args = parser.parse_args()
    started = time.time()
    text = '' if args.no_stdin else sys.stdin.read()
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
    if args.exit_from_env and os.environ.get(args.exit_from_env):
        return int(os.environ[args.exit_from_env])
    return args.exit


if __name__ == '__main__':
    sys.exit(main())
