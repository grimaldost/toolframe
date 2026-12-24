"""The launcher's command line: `setup`, `run`, `record-policy` and `status` (see the package docstring).

The same commands run as `toolframe <command>` (the console command, `toolframe.cli`) and as
`python -m toolframe.launcher <command>`. Bytecode writing is turned off before anything from `toolframe.bridge` can
be imported, so no command writes a `__pycache__` folder beside the bridge or the plugins.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402 - after bytecode writing is off
import os  # noqa: E402
from pathlib import Path  # noqa: E402

OPTIONS_FILE = Path('data') / 'bridge-options.json'


def parser(prog: str = 'python -m toolframe.launcher') -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(prog=prog, description='Start opencode with the typed bridge, and set it up.')
    commands = found.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('setup', help='make the folders, clone the plugins and write the policy')
    setup.add_argument('--base', help='the folder setup works in (default: ~/opencode-daily)')
    setup.add_argument('--source', help="the plugins' repository: a URL or a local path (default: the pinned one)")
    setup.add_argument('--python', help='the Python interpreter the policy names (default: found by setup)')
    setup.add_argument('--opencode-bin', help='the opencode binary the policy names (default: found on PATH)')
    run = commands.add_parser('run', help='render the home and start opencode with the adapter')
    run.add_argument('--policy', required=True)
    run.add_argument('--home', required=True)
    run.add_argument('opencode_args', nargs=argparse.REMAINDER)
    record = commands.add_parser('record-policy', help="record the policy's SHA-256 beside it")
    record.add_argument('--policy', required=True)
    status = commands.add_parser('status', help="show the adapter's entries, losses and last decisions")
    where = status.add_mutually_exclusive_group(required=True)
    where.add_argument('--home', help='the home a start rendered (its data/bridge-options.json is read)')
    where.add_argument('--options', help="the adapter's options file")
    return found


def status(args: argparse.Namespace) -> int:
    options = args.options or str(Path(args.home) / OPTIONS_FILE)
    # Imported only now: bytecode writing is already off.
    from toolframe.bridge import runner

    return runner.main(['status', '--options', options])


def setup(args: argparse.Namespace) -> int:
    from toolframe.launcher import setup as setup_mod

    try:
        setup_mod.run(Path(args.base) if args.base else None, source=args.source,
                      python=Path(args.python) if args.python else None,
                      opencode_bin=Path(args.opencode_bin) if args.opencode_bin else None)
    except setup_mod.SetupError as error:
        print(f'setup: failed: {error}', file=sys.stderr, flush=True)
        return 1
    return 0


def main(argv: list[str] | None = None, *, prog: str = 'python -m toolframe.launcher') -> int:
    args = parser(prog).parse_args(argv)
    if args.command == 'status':
        return status(args)
    if args.command == 'setup':
        return setup(args)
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
