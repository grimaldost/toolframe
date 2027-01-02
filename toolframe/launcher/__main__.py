"""The launcher's command line: `setup`, `run`, `record-policy` and `status` (see the package docstring).

The same commands run as `toolframe <command>` (the console command, `toolframe.cli`) and as
`python -m toolframe.launcher <command>`. Bytecode writing is turned off before anything from `toolframe.bridge` can
be imported, so no command writes a `__pycache__` folder beside the bridge or the plugins. Every command first sets
`NoDefaultCurrentDirectoryInExePath` in its own environment, before it starts any process, so Windows never looks for
a program in the current folder (`programs`).

`run` and `status` default `--policy` and `--home` to what `setup` creates (`~/opencode-daily/policy/policy.toml` and
`~/opencode-daily/home`), so from a clone under `~/opencode-daily/daily` a start is `toolframe run`.

A refusal and a start's notices quote names from files the launcher did not write, so their control and format
characters are shown escaped, and so are those of the report `status` prints.

`status` first says what the policy's ripgrep is (the copy, or that a start would refuse it, by the start's own check
against the policy's roots and the home), or, when the policy names none, the same one line a start prints:
opencode's search will not work. Then it says which of the repository's rules files the last start in the home named
and left out, in the lines that start printed (`rules`).

`record-policy` records the policy only after the same typed confirmation a start asks for a changed policy: the
change is shown (the whole file when no trusted copy of the recorded policy is kept) and the person types the word at
a terminal. Only a `test` policy is recorded without a terminal.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402 - after bytecode writing is off
import hashlib
import os  # noqa: E402
from pathlib import Path  # noqa: E402

OPTIONS_FILE = Path('data') / 'bridge-options.json'
DEFAULT_BASE = 'opencode-daily'


def default_base(environ=None) -> Path:
    """The folder `setup` works in by default: `~/opencode-daily`, `~` the profile folder."""
    environ = os.environ if environ is None else environ
    profile = environ.get('USERPROFILE') or environ.get('HOME') or os.path.expanduser('~')
    return Path(profile) / DEFAULT_BASE


def parser(prog: str = 'python -m toolframe.launcher') -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(prog=prog, description='Start opencode with the typed bridge, and set it up.')
    commands = found.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('setup', help='make the folders, clone the plugins and write the policy')
    setup.add_argument('--base', help='the folder setup works in (default: ~/opencode-daily)')
    setup.add_argument('--source', help="the plugins' repository: a URL or a local path (default: the pinned one)")
    setup.add_argument('--python', help='the Python interpreter the policy names (default: found by setup)')
    setup.add_argument('--opencode-bin', help='the opencode binary the policy names (default: found on PATH)')
    base = default_base()
    policy_file, home = base / 'policy' / 'policy.toml', base / 'home'
    run = commands.add_parser('run', help='render the home and start opencode with the adapter')
    run.add_argument('--policy', default=str(policy_file),
                     help=f'the policy file, or the name of one in {policy_file.parent} (default: {policy_file})')
    run.add_argument('--home', default=str(home), help=f'the home folder (default: {home})')
    call = run.add_argument_group('a start another program asks for, with no person in front')
    call.add_argument('--task', metavar='FILE', help='run this task, UTF-8 text, and end; the options below go with it')
    call.add_argument('--model', help="one of the policy's models (default: relay.model)")
    call.add_argument('--effort', help="the reasoning effort, one of the model's efforts in the policy")
    call.add_argument('--run-usd', help="a lower run ceiling than the policy's, in USD")
    call.add_argument('--workdir', help='the folder to work in (default: the current one)')
    call.add_argument('--result', metavar='FILE', help='a new file for what happened and what it cost, as JSON')
    run.add_argument('opencode_args', nargs=argparse.REMAINDER)
    record = commands.add_parser('record-policy', help="show the policy and record its SHA-256 after a typed "
                                 'confirmation')
    record.add_argument('--policy', required=True, help='the policy file, or its name')
    confine = commands.add_parser('confine', help='run a command that sees only the folders given, and no network '
                                  '(Linux, with bubblewrap)')
    confine.add_argument('--write', metavar='FOLDER', action='append', default=[], help='a folder it may change')
    confine.add_argument('--read', metavar='FOLDER', action='append', default=[], help='a folder it may only read')
    confine.add_argument('confined', nargs=argparse.REMAINDER, metavar='-- COMMAND')
    status = commands.add_parser('status', help="show the adapter's entries, losses and last decisions")
    where = status.add_mutually_exclusive_group()
    where.add_argument('--home', default=str(home),
                       help=f'the home a start rendered (its data/bridge-options.json is read; default: {home})')
    where.add_argument('--options', help="the adapter's options file")
    status.add_argument('--policy', default=str(policy_file),
                        help=f"the policy whose ripgrep is shown (default: {policy_file})")
    return found


def search_status(path: Path, home: Path) -> str | None:
    """The line `status` prints about the policy's ripgrep, by the start's own check (`run.ripgrep_refusal`) against
    the policy's roots and the home `home`; None when there is no policy file."""
    import tomllib

    from toolframe.launcher import policy, programs, run

    if not (path.exists() or path.is_symlink()):
        return None
    try:
        raw = tomllib.loads(policy.read_bytes(path).decode('utf-8'))
        ripgrep, digest = policy.ripgrep_fields(raw, path.parent)
        roots = policy.start_roots_of(raw, path.parent)
    except (policy.Refused, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return f'launcher: the policy {path} cannot be read for its ripgrep: {error}'
    if ripgrep is None:
        return programs.ripgrep_notice(None, dict(os.environ))
    refusal = run.ripgrep_refusal(ripgrep, digest, roots, Path(os.path.abspath(home)))
    if refusal:
        return f'launcher: ripgrep: {refusal}; a start refuses'
    return f'launcher: ripgrep: {ripgrep} (its SHA-256 is the one the policy records)'


def spending_lines(path: Path) -> list[str]:
    """What `status` prints of the relay's spending under the policy `path`: each of the last seven days that have any,
    this month and today against the ceilings, in UTC. The ledger is only read. [] when there is no policy file."""
    from datetime import UTC, datetime

    from toolframe.launcher import policy, relay

    if not (path.exists() or path.is_symlink()):
        return []
    try:
        state, ceilings = policy.spending(path, policy.read_bytes(path))
        ledger = state / relay.LEDGER
        days = relay.spend_by_day(ledger)
        day, month = relay.totals(ledger, datetime.now(UTC))
    except policy.Refused as error:
        return [policy.shown(f'launcher: the spending cannot be shown: {error}')]
    if not days:
        return [policy.shown(f'launcher: no spending recorded yet ({ledger})')]
    lines = [policy.shown(f'launcher: spending by day, in UTC, from {ledger}:')]
    for stamp, (usd, unsettled) in list(days.items())[-7:]:
        left = ('' if not unsettled else ' (1 request not settled, counted at its reservation)' if unsettled == 1 else
                f' ({unsettled} requests not settled, counted at their reservations)')
        lines.append(f'  {policy.shown(stamp)}  {usd:.2f} USD{left}')
    return [*lines, f'launcher: this month: {month:.2f} of {ceilings["month"]:.2f} USD',
            f'launcher: today: {day:.2f} of {ceilings["day"]:.2f} USD']


# No value the adapter's report reads lies deeper; a session can write one that does in the log.
SHOWN_DEPTH = 20


def shown_data(value: object, depth: int = SHOWN_DEPTH) -> object:
    """`value` with every text in it as `policy.shown` writes it; what lies deeper than `depth` is left out."""
    from toolframe.launcher import policy

    if isinstance(value, str):
        return policy.shown(value)
    if isinstance(value, (dict, list)) and depth == 0:
        return None
    if isinstance(value, dict):
        return {shown_data(key): shown_data(item, depth - 1) for key, item in value.items()}
    if isinstance(value, list):
        return [shown_data(item, depth - 1) for item in value]
    return value


def status(args: argparse.Namespace) -> int:
    from toolframe.launcher import policy

    options = args.options or str(Path(args.home) / OPTIONS_FILE)
    try:
        policy_file = named_policy(args.policy)
    except policy.Refused as refusal:
        print(f'launcher: refused: {refusal}', file=sys.stderr, flush=True)
        return 3
    # The home a start rendered: the one named, or the one holding the options file (`<home>/data/...`).
    home = Path(args.home) if args.options is None else Path(os.path.abspath(args.options)).parent.parent
    line = search_status(policy_file, home)
    # Imported only now: bytecode writing is already off.
    from toolframe.launcher import render, rules

    for text in [*([line] if line else []), *spending_lines(policy_file),
                 *rules.rendered_lines(render.Home(home, ''))]:
        # A path may hold a character the terminal's code page lacks.
        coding = sys.stdout.encoding or 'utf-8'
        print(text.encode(coding, 'backslashreplace').decode(coding), flush=True)
    from toolframe.bridge import runner

    # The adapter's report writes the names a plugin or the list carries as they are. It is handed them escaped,
    # before it lays out its lines: a line break inside a name cannot be told from its own afterwards.
    report = runner.status.render
    runner.status.render = lambda plan, log, **more: report(shown_data(plan), shown_data(log), **shown_data(more))
    try:
        return runner.main(['status', '--options', options])
    finally:
        runner.status.render = report


def named_policy(value: str) -> Path:
    from toolframe.launcher import call

    return call.policy_path(value, default_base() / 'policy')


CALL_OPTIONS = ('model', 'effort', 'run_usd', 'workdir', 'result')


def run_call(args: argparse.Namespace) -> int:
    """A start another program asked for. The result's file is made before anything else is checked, and every refusal
    after that is written in it."""
    from toolframe.launcher import call, policy, result, run

    home, workdir = Path(args.home), Path(args.workdir or os.getcwd())
    pol, unread, policies = None, None, default_base() / 'policy'
    try:
        policy_file = named_policy(args.policy)
        policies = policy_file.parent
        pol = policy.load(policy_file, dict(os.environ))
    except policy.Refused as refusal:
        unread = refusal
    asked = call.Call(task=Path(os.path.abspath(args.task)), model=args.model, effort=args.effort, run_usd=args.run_usd)
    if args.result:
        place = call.check_result(Path(os.path.abspath(args.result)), pol, home, workdir, policies)
        try:
            asked.result = result.Result(place)
        except OSError as error:
            raise policy.Refused(f'the result {place} cannot be made: {type(error).__name__}') from None
    try:
        if unread is not None:
            raise unread
        if args.opencode_args:
            raise policy.Refused("--task writes opencode's arguments itself: nothing goes after it")
        return run.start(run.plan(policy_file, home, workdir, [], dict(os.environ), call=asked, confirm=call.no_person))
    except policy.Refused as refusal:
        if asked.result is not None:
            asked.result.refuse(policy.shown(str(refusal)))
        raise
    except BaseException as error:
        if asked.result is not None:
            asked.result.refuse(policy.shown(f'the launcher failed: {type(error).__name__}: {error}'))
        raise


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


def record_policy(path: Path) -> Path | None:
    """Record the policy after the typed confirmation (a `test` policy without it); the record written, or None when
    the policy is already recorded as it is."""
    from toolframe.launcher import confirm, policy

    path = Path(os.path.abspath(path))
    data = policy.read_bytes(path)
    profile = policy.read_profile(path, data)
    if policy.recorded_hash(path) == hashlib.sha256(data).hexdigest():
        return None
    if profile != 'test':
        confirm.at_terminal(policy.change(path, data), record=str(policy.hash_record(path)),
                            situation='record-policy shows the policy before it records it',
                            intro=f'launcher: the policy {path} as it would be recorded:\n',
                            question=f'launcher: type {confirm.WORD} to record this policy, anything else refuses: ')
    return policy.record_bytes(path, data)


def confine(args: argparse.Namespace) -> int:
    """The command's own exit code; 125 when it was not started, since it would not have been confined."""
    from toolframe.launcher import jail, policy

    command = args.confined[1:] if args.confined[:1] == ['--'] else args.confined
    try:
        return jail.run([Path(folder) for folder in args.write], [Path(folder) for folder in args.read], command)
    except (policy.Refused, OSError) as refusal:
        text = ' '.join(policy.shown(str(refusal)).split())
        print(f'confine: refused: {text}', file=sys.stderr, flush=True)
        return jail.REFUSED


def main(argv: list[str] | None = None, *, prog: str = 'python -m toolframe.launcher') -> int:
    from toolframe.launcher import programs

    programs.no_current_folder()
    args = parser(prog).parse_args(argv)
    if args.command == 'status':
        return status(args)
    if args.command == 'setup':
        return setup(args)
    if args.command == 'confine':
        return confine(args)
    from toolframe.launcher import policy, run

    try:
        if args.command == 'record-policy':
            written = record_policy(named_policy(args.policy))
            print(f'launcher: recorded {written}' if written else f'launcher: {args.policy} is recorded as it is')
            return 0
        if args.task is not None:
            return run_call(args)
        alone = [name for name in CALL_OPTIONS if getattr(args, name) is not None]
        if alone:
            raise policy.Refused(f'--{alone[0].replace("_", "-")} goes with --task')
        rest = list(args.opencode_args)
        if rest[:1] == ['--']:
            rest = rest[1:]
        found = run.plan(named_policy(args.policy), Path(args.home), Path(os.getcwd()), rest, dict(os.environ))
        return run.start(found)
    except policy.Refused as refusal:
        # Escaped before the spaces are folded, so a line break in a quoted name shows as one.
        text = ' '.join(policy.shown(str(refusal)).split())
        print(f'launcher: refused: {text}', file=sys.stderr, flush=True)
        return run.EXIT_REFUSED


if __name__ == '__main__':
    raise SystemExit(main())
