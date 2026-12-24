"""The launcher's command line: `run` and `record-policy` (see the package docstring).

Bytecode writing is turned off before anything from `toolframe.bridge` can be imported, so no start writes a
`__pycache__` folder beside the bridge or the plugins.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402 - after bytecode writing is off
import os  # noqa: E402
from pathlib import Path  # noqa: E402


def parser() -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(prog='python -m toolframe.launcher', description=__doc__)
    commands = found.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', help='render the home and start opencode with the adapter')
    run.add_argument('--policy', required=True)
    run.add_argument('--home', required=True)
    run.add_argument('opencode_args', nargs=argparse.REMAINDER)
    record = commands.add_parser('record-policy', help="record the policy's SHA-256 beside it")
    record.add_argument('--policy', required=True)
    return found


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    from toolframe.launcher import policy, run

    try:
        if args.command == 'record-policy':
            written = policy.record(Path(args.policy))
            print(f'launcher: recorded {written}')
            return 0
        rest = list(args.opencode_args)
        if rest[:1] == ['--']:
            rest = rest[1:]
        found = run.plan(Path(args.policy), Path(args.home), Path(os.getcwd()), rest, dict(os.environ))
        return run.start(found)
    except policy.Refused as refusal:
        text = ' '.join(str(refusal).split())
        print(f'launcher: refused: {text}', file=sys.stderr, flush=True)
        return run.EXIT_REFUSED


if __name__ == '__main__':
    raise SystemExit(main())
