"""The spending `toolframe status` prints before the adapter's report: each of the last days with any, this month and
today against the policy's ceilings, all in UTC and read from the relay's ledger; what it says with no ledger, no
policy, or one that cannot be read; and that it writes nothing and takes no lock.

Each status runs in a child process, as the person's command does. Where today matters, the ledger is written for the
day the clock says and the status is run again when the day changed meanwhile (`on_one_day`), so a run across
midnight UTC compares one day with itself."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.launcher.helpers import plugin_root, write_policy
from tests.launcher.test_command import INSTALLATION, options_file, status_env
from tests.launcher.test_relay_cost import Provider, send
from tests.launcher.test_relay_errors import STRANGE
from toolframe.launcher import policy as policy_mod
from toolframe.launcher.relay import Relay

REPORT = 'toolframe bridge status'
HEAD = 'launcher: spending by day, in UTC, from '
NONE_YET = 'launcher: no spending recorded yet ('
CANNOT = 'launcher: the spending cannot be shown:'
SPENDING = ('launcher: spending', 'launcher: this month:', 'launcher: today:', NONE_YET, CANNOT)


def posix(path: Path) -> str:
    return str(path).replace('\\', '/')


class Place:
    """A scratch home with the adapter's options, and a policy with ceilings of 8, 10 and 25 USD."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.home = tmp / 'home'
        options_file(self.home)
        self.policy = tmp / 'policy' / 'daily.toml'
        self.state = tmp / 'policy' / 'daily.relay-state'
        self.key = tmp / 'provider-key.txt'
        self.plugin = plugin_root(tmp / 'install' / 'plugins')
        (tmp / 'probes').mkdir()
        self.env = status_env(tmp, PYTHONPATH=str(INSTALLATION), PYTHONDONTWRITEBYTECODE='1')

    @property
    def ledger(self) -> Path:
        return self.state / 'ledger.ndjson'

    def write_policy(self, **fields) -> Path:
        path = write_policy(self.policy, {
            'profile': 'test', 'test_roots': [str(self.tmp / 'probes')], 'plugin_roots': [str(self.plugin)],
            'opencode_bin': str(self.tmp / 'bin' / 'opencode.exe'), 'python': sys.executable, **fields},
            {'upstream': 'http://127.0.0.1:9', 'endpoint': None, 'key_file': str(self.key), 'run_usd': 8,
             'day_usd': 10, 'month_usd': 25})
        policy_mod.load(path, self.env)  # a valid policy, so what the status says is about the spending
        return path

    def write_ledger(self, *entries: dict) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(''.join(json.dumps(item) + '\n' for item in entries), encoding='utf-8')

    def status(self) -> list[str]:
        """The lines the command prints before the adapter's report, which follows them; its exit code is 0."""
        done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.launcher', 'status', '--policy',
                               str(self.policy), '--home', str(self.home)], cwd=str(self.tmp), env=self.env,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, check=False)
        assert done.returncode == 0, done.stderr
        before, report, after = done.stdout.partition(REPORT)
        assert report and 'launcher:' not in after, done.stdout
        return before.splitlines()

    def spending(self) -> list[str]:
        """Of those lines, the ones about the spending and the days' own, with forward slashes."""
        return [line.replace('\\', '/') for line in self.status() if line.startswith((*SPENDING, '  '))]

    def files(self) -> dict[str, tuple[int, int] | None]:
        """Every file and folder of the scratch folder, a file with its size and time of change; the home's data
        folder is left out, since the adapter's own report writes its log there."""
        data = self.home / 'data'
        return {posix(path): (path.stat().st_size, path.stat().st_mtime_ns) if path.is_file() else None
                for path in self.tmp.rglob('*') if not path.is_relative_to(data)}


@pytest.fixture
def place(tmp_path):
    return Place(tmp_path)


def paid(name: str, when: datetime, usd: float) -> list[dict]:
    """A request reserved at 1 USD and settled at `usd`, both at `when`."""
    return [{'kind': kind, 'request': name, 'time': when.isoformat(), 'usd': amount}
            for kind, amount in (('reserve', 1.0), ('settle', usd))]


def unsettled(name: str, when: datetime, usd: float) -> list[dict]:
    return [{'kind': 'reserve', 'request': name, 'time': when.isoformat(), 'usd': usd}]


def on_one_day(look: Callable[[datetime], list[str]]) -> tuple[datetime, list[str]]:
    """`look(now)`, where `now` is in the same UTC day when it starts and when it ends."""
    while True:
        now = datetime.now(UTC)
        found = look(now)
        if datetime.now(UTC).date() == now.date():
            return now, found


def test_the_days_the_month_and_today_are_printed_before_the_adapter_s_report(place):
    place.write_policy()

    def look(now: datetime) -> list[str]:
        yesterday, older = now - timedelta(days=1), now - timedelta(days=40)
        place.write_ledger(*paid('a-1', older, 2.5), *paid('b-1', yesterday, 0.3), *paid('b-2', yesterday, 0.111),
                           *paid('c-1', now, 0.25), *unsettled('c-2', now, 1.0))
        return place.spending()

    now, lines = on_one_day(look)
    yesterday = now - timedelta(days=1)
    month = 1.25 + (0.411 if yesterday.month == now.month else 0.0)
    assert lines == [
        f'{HEAD}{posix(place.ledger)}:',
        f'  {now - timedelta(days=40):%Y-%m-%d}  2.50 USD',
        f'  {yesterday:%Y-%m-%d}  0.41 USD',
        f'  {now:%Y-%m-%d}  1.25 USD (1 request not settled, counted at its reservation)',
        f'launcher: this month: {month:.2f} of 25.00 USD',
        'launcher: today: 1.25 of 10.00 USD']


def day(number: int) -> datetime:
    return datetime(2026, 1, number, 12, 0, tzinfo=UTC)


def test_the_last_seven_days_with_any_spending_are_listed_oldest_first(place):
    # Nine days with spending, apart from each other and all long past, so this month and today have none.
    place.write_policy()
    days = [1, 2, 5, 6, 9, 13, 14, 20, 28]
    place.write_ledger(*(item for number in days for item in paid(f'r-{number}', day(number), number / 10)))
    assert place.spending() == [
        f'{HEAD}{posix(place.ledger)}:',
        *(f'  2026-01-{number:02}  {number / 10:.2f} USD' for number in days[2:]),
        'launcher: this month: 0.00 of 25.00 USD', 'launcher: today: 0.00 of 10.00 USD']


def test_requests_without_a_settlement_are_counted_in_words(place):
    place.write_policy()
    place.write_ledger(*unsettled('a-1', day(3), 0.5), *paid('a-2', day(3), 0.25), *unsettled('b-1', day(4), 0.5),
                       *unsettled('b-2', day(4), 0.75), *paid('b-3', day(4), 0.25), *paid('c-1', day(5), 0.25))
    assert place.spending()[1:4] == [
        '  2026-01-03  0.75 USD (1 request not settled, counted at its reservation)',
        '  2026-01-04  1.50 USD (2 requests not settled, counted at their reservations)',
        '  2026-01-05  0.25 USD']


def test_a_request_settled_at_an_estimate_is_said_to_be_at_its_reservation(place):
    def estimated(name: str, when: datetime, usd: float) -> list[dict]:
        reserved, settled = unsettled(name, when, usd)[0], paid(name, when, usd)[1]
        return [reserved, {**settled, 'estimate': True}]

    place.write_policy()
    place.write_ledger(*estimated('a-1', day(3), 0.5), *paid('a-2', day(3), 0.25), *estimated('b-1', day(4), 0.5),
                       *unsettled('b-2', day(4), 0.75), *paid('b-3', day(4), 0.25))
    assert place.spending()[1:3] == [
        '  2026-01-03  0.75 USD (1 request not settled, counted at its reservation)',
        '  2026-01-04  1.50 USD (2 requests not settled, counted at their reservations)']


def test_a_request_settled_the_day_after_is_listed_on_that_day_only(place):
    place.write_policy()
    place.write_ledger(unsettled('a-1', datetime(2026, 1, 31, 23, 59, tzinfo=UTC), 0.9)[0],
                       paid('a-1', datetime(2026, 2, 1, 0, 1, tzinfo=UTC), 0.2)[1])
    assert [line for line in place.spending() if line.startswith('  ')] == ['  2026-02-01  0.20 USD']


def test_the_ledger_is_the_one_in_the_policy_s_state_folder(place):
    place.write_ledger(*paid('a-1', day(3), 0.5))
    place.state = place.tmp / 'elsewhere' / 'state'
    place.write_policy(state_dir=str(place.state))
    place.write_ledger(*paid('b-1', day(4), 0.75))
    assert place.spending()[:2] == [f'{HEAD}{posix(place.ledger)}:', '  2026-01-04  0.75 USD']


@pytest.mark.parametrize('ledger', ['absent', 'empty'])
def test_with_no_spending_one_line_says_so_and_nothing_is_created(place, ledger):
    place.write_policy()
    if ledger == 'empty':
        place.write_ledger()
    before = place.files()
    assert place.spending() == [f'{NONE_YET}{posix(place.ledger)})']
    assert place.files() == before and place.state.exists() == (ledger == 'empty')


def test_without_a_policy_file_nothing_is_said_of_the_spending(place):
    place.write_ledger(*paid('a-1', day(3), 0.5))
    assert not place.policy.exists()
    assert place.spending() == []


@pytest.mark.parametrize('spoil', ['not-toml', 'no-ceiling', 'a-folder'])
def test_a_policy_that_cannot_be_read_is_said_in_one_line(place, spoil):
    path = place.write_policy()
    place.write_ledger(*paid('a-1', day(3), 0.5))
    data = path.read_bytes()
    if spoil == 'a-folder':
        path.unlink()
        path.mkdir()
    else:
        path.write_bytes({'not-toml': b'profile = "test\n' + data,
                          'no-ceiling': data.replace(b'day_usd = 10', b'day_usd = "ten"')}[spoil])
    (line,) = place.spending()
    assert line.startswith(CANNOT) and len(line) > len(CANNOT) + 1


def test_a_name_in_the_policy_prints_no_line_of_its_own(place):
    # TOML takes a line break inside a quoted key, and the refusal of an unknown relay field names the field.
    path = place.write_policy()
    path.write_bytes(path.read_bytes() + b'"a\\nlauncher: today: 9.99 of 10.00 USD" = 1\n')
    with pytest.raises(policy_mod.Refused, match='is not a relay field'):
        policy_mod.load(path, place.env)
    lines = place.spending()
    assert lines and 'launcher: today: 9.99 of 10.00 USD' not in lines, lines


@pytest.mark.parametrize('spoil', ['a-bad-line', 'a-folder', 'not-utf-8'])
def test_a_ledger_that_cannot_be_read_is_said_in_one_line(place, spoil):
    place.write_policy()
    place.write_ledger(*paid('a-1', day(3), 0.5))
    if spoil == 'a-folder':
        place.ledger.unlink()
        place.ledger.mkdir()
    else:
        place.ledger.write_bytes(place.ledger.read_bytes() + {'a-bad-line': b'{"kind": \n',
                                                              'not-utf-8': b'\xff\xfe\n'}[spoil])
    (line,) = place.spending()
    assert line.startswith(CANNOT) and 'ledger' in line


@pytest.mark.parametrize('line', STRANGE.values(), ids=STRANGE)
def test_a_ledger_line_no_relay_writes_is_said_in_one_line(place, line):
    place.write_policy()
    place.write_ledger(*paid('a-1', day(3), 0.5))
    place.ledger.write_bytes(place.ledger.read_bytes() + line + b'\n')
    (said,) = place.spending()
    assert said.startswith(CANNOT) and 'not a ledger entry' in said


@pytest.mark.parametrize('stamp', ['\nlauncher: today', '2026-01\n  9', '\r  2026-01-', '\x1b[2J\x1b[31m',
                                   '\x85  2026-01', '\x0b  2026-01'],
                         ids=['a-launcher-line', 'a-second-day', 'return', 'escape', 'next-line', 'vertical-tab'])
def test_a_control_character_in_a_day_s_stamp_prints_no_line_of_its_own(place, stamp):
    place.write_policy()
    settled = paid('a-1', day(3), 0.5)[1]
    place.write_ledger(settled)
    plain = place.status()
    place.write_ledger({**settled, 'time': stamp})
    found = place.status()
    assert len(found) == len(plain), found
    (line,) = [new for old, new in zip(plain, found, strict=True) if old != new]
    assert line.startswith('  ') and line.endswith('  0.50 USD') and line.isprintable(), line


def test_the_status_reads_the_ledger_of_a_running_session_and_writes_nothing(place):
    # A relay holds the lock on the state folder while the status runs, and serves on afterwards.
    path = place.write_policy()
    place.write_ledger(*paid('a-1', day(3), 0.5))
    pol = policy_mod.load(path, place.env)
    answer = json.dumps({'choices': [], 'usage': {'cost': 0.25}}).encode()

    def look(now: datetime) -> list[str]:
        place.write_ledger(*paid('a-1', day(3), 0.5))
        with Provider(answer) as provider:
            found = Relay(upstream=provider.url, key='scratch-provider-key-not-real',
                          ceilings={'run': 8.0, 'day': 10.0, 'month': 25.0}, prices={'stub-model': (0.0, 250.0)},
                          max_output_tokens=1000, state=pol.state_dir, run=place.tmp / 'run', run_id='r1').start()
            try:
                assert send(found, {'model': 'stub-model', 'messages': []})[0] == 200
                before = place.files()
                lines = place.spending()
                assert place.files() == before
                assert send(found, {'model': 'stub-model', 'messages': []})[0] == 200
            finally:
                found.stop()
        return lines

    now, lines = on_one_day(look)
    assert lines == [f'{HEAD}{posix(place.ledger)}:', '  2026-01-03  0.50 USD', f'  {now:%Y-%m-%d}  0.25 USD',
                     'launcher: this month: 0.25 of 25.00 USD', 'launcher: today: 0.25 of 10.00 USD']


def test_without_a_session_the_status_takes_no_lock_and_writes_nothing(place):
    place.write_policy()
    place.write_ledger(*paid('a-1', day(3), 0.5))
    before = place.files()
    assert len(place.spending()) == 4
    assert place.files() == before and not (place.state / 'relay.lock').exists()
