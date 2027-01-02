"""`toolframe run` called by another program, up to the moment opencode opens: the options that turn the call on, each
check in its order, where the result may be written and what a refusal leaves there, and the command line, the working
folder and the standard input opencode gets, and the working folder as the session's only root. Then what stands beside
the call: a model's own output limit, the ceilings setup writes and records, and a refusal about a clone that names the
clone's folder.

Every start is the real one, `main([...])` in this process or the command in a process of its own, with a scratch
environment. opencode is `standin_opencode.py` and the provider a loopback address; no key of the machine is in any
environment here. A case that only has to get past every check ends at the canary, which is replaced and refuses."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

from tests.launcher import standin_opencode
from tests.launcher.helpers import git, git_env, repo, write_policy
from tests.launcher.test_gitcheck import HTTPS, load
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_policy import ENV, make_test_policy
from tests.launcher.test_policy import roots as plugin_roots
from tests.launcher.test_setup import Owner
from toolframe.launcher import __main__ as command
from toolframe.launcher import canary, gitcheck, policy, programs, run, tree
from toolframe.launcher.policy import Refused

needs_git_bash = pytest.mark.skipif(not GIT_BASH.is_file(),
                                    reason='Git Bash is not installed where the launcher fixes it')
needs_windows = pytest.mark.skipif(os.name != 'nt', reason='a Windows form')

LIMIT_S = 90  # against a hang only; the stand-in gives up later
INSTALLATION = Path(__file__).resolve().parents[2]
# The interpreter itself: an environment's `python.exe` may be a small program that starts another.
PYTHON = getattr(sys, '_base_executable', None) or sys.executable
CLOSED = 'http://127.0.0.1:9'
SMALL, LARGE, PLAIN = 'maker/small', 'maker/large', 'maker/plain'
# No input price and 250 USD for a million output tokens: with 1,000 tokens at most, every request reserves 0.25 USD.
PRICE = {'input_usd_per_mtok': 0.0, 'output_usd_per_mtok': 250.0}
PRICES = {SMALL: {**PRICE, 'providers': ['Anthropic', 'Other Cloud'], 'efforts': ['low', 'high']},
          LARGE: {**PRICE, 'providers': ['Anthropic'], 'efforts': ['medium']},
          PLAIN: {**PRICE, 'providers': ['OpenAI']}}
NOTHING_SPENT = {'amount': 0, 'currency': 'USD', 'estimated': 0, 'complete': True}
PAST = 'the stand-in canary refuses: every check before it passed'


def until(check, what: object = 'what the test waits for'):
    """What `check` returns once it is true; the test fails when that takes longer than the limit."""
    deadline = time.monotonic() + LIMIT_S
    while not (found := check()):
        assert time.monotonic() < deadline, f'{what} did not happen'
        time.sleep(0.01)
    return found


def read_json(path: Path) -> dict | None:
    """The JSON object in `path`; None while it is absent, or another program is replacing it at this moment."""
    try:
        data = path.read_bytes()
    except (FileNotFoundError, PermissionError):
        return None
    return json.loads(data.decode('utf-8'))


class Call(Scratch):
    """A scratch layout in which a program calls `toolframe run`: each place the policy names is a folder of its own,
    `outbox` is none of them and takes the result, and `caller` is the folder the calls are made from."""

    def __init__(self, tmp_path: Path, upstream: str = CLOSED) -> None:
        super().__init__(tmp_path)
        self.upstream = upstream
        for name in ('outbox', 'caller', 'rules', 'ledger', 'keys', 'scene'):
            setattr(self, name, tmp_path / name)
            (tmp_path / name).mkdir()
        self.key = self.keys / 'provider-key.txt'
        self.key.write_text('scratch-provider-key-not-real\n', encoding='utf-8')
        self.task = self.outbox / 'task.md'
        self.task.write_bytes(b'Do one thing.\n')
        self.result = self.outbox / 'result.json'
        self.opencode = self.scene / 'opencode.cmd'
        self.opencode.write_text(f'@"{PYTHON}" -I "{standin_opencode.__file__}" "{self.scene / "scenario.py"}" %*\r\n',
                                 encoding='utf-8', newline='')
        self.scenario('')
        self.environ = {name: value for name, value in self.environ.items()
                        if not policy.SECRET_NAME.search(name) and not name.upper().startswith('TOOLFRAME_')}
        self.environ.update({'PYTHONPATH': str(INSTALLATION), 'PYTHONDONTWRITEBYTECODE': '1', programs.VARIABLE: '1',
                             'TOOLFRAME_PYTHON': PYTHON})
        self.children: list[subprocess.Popen] = []
        self.write_policy()

    # ---- the files

    def scenario(self, text: str) -> None:
        (self.scene / 'scenario.py').write_text(text, encoding='utf-8')

    def write_policy(self, name: str = 'policy.toml', fields: dict | None = None, **relay) -> Path:
        """A `test` policy of three models, in the folder `rules`."""
        self.policy = write_policy(self.rules / name, {
            'profile': 'test', 'test_roots': [str(self.probes)], 'plugin_roots': [str(r) for r in self.roots],
            'python': PYTHON, 'state_dir': str(self.ledger), 'opencode_bin': str(self.opencode), **(fields or {})},
            {'upstream': self.upstream, 'endpoint': None, 'key_file': str(self.key), 'model': SMALL, 'prices': PRICES,
             'max_output_tokens': 1000, 'run_usd': 2.0, 'day_usd': 20.0, 'month_usd': 20.0, **relay})
        return self.policy

    def write_real_policy(self, name: str = 'real.toml', fields: dict | None = None, **relay) -> Path:
        """A recorded `real` policy whose one root, `daily`, holds the working folder, a folder of its own."""
        self.daily = self.tmp / 'daily'
        self.work = self.daily / 'work'
        self.work.mkdir(parents=True, exist_ok=True)
        self.policy = write_policy(self.rules / name, {
            'profile': 'real', 'roots': [str(self.daily)], 'boundary': 'same-user', 'credential': 'none',
            'opencode_bin': str(self.opencode), 'plugin_roots': [str(r) for r in self.roots],
            'hosts': ['git.example.invalid'], 'python': PYTHON, 'state_dir': str(self.ledger), **(fields or {})},
            {'upstream': self.upstream, 'endpoint': None, 'key_file': str(self.key), 'model': SMALL, 'prices': PRICES,
             'max_output_tokens': 1000, 'run_usd': 2.0, 'day_usd': 20.0, 'month_usd': 20.0, **relay})
        policy.record(self.policy)
        return self.policy

    def files(self) -> dict[str, bytes | None]:
        """Every file and folder of the layout, with each file's bytes."""
        return {str(p): p.read_bytes() if p.is_file() else None for p in sorted(self.tmp.rglob('*'))}

    def read(self) -> dict | None:
        return read_json(self.result)

    def session(self) -> dict | None:
        """What the stand-in opencode was started with; None before it was."""
        return read_json(self.scene / 'started.json')

    # ---- the command

    def args(self, *more: str, **options: object) -> list[str]:
        """The command's words: an accepted call, with each option of `options` changed, or left out when None."""
        given = {'policy': self.policy, 'home': self.home, 'task': self.task, 'workdir': self.work,
                 'result': self.result, **{name.replace('_', '-'): value for name, value in options.items()}}
        return ['run', *(f'--{name}={value}' for name, value in given.items() if value is not None), *more]

    def launch(self, *more: str, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, **options) -> subprocess.Popen:
        """The command in a process of its own, started in `caller`."""
        child = subprocess.Popen([PYTHON, '-B', '-m', 'toolframe.launcher', *self.args(*more, **options)],
                                 cwd=str(self.caller), env=self.environ, stdin=stdin, stdout=stdout,
                                 stderr=subprocess.PIPE)
        self.children.append(child)
        return child

    def close(self) -> None:
        (self.scene / standin_opencode.OVER).touch()
        for child in self.children:
            if child.poll() is None:
                canary.kill_tree(child)
            child.communicate(timeout=LIMIT_S)


@pytest.fixture
def call(tmp_path):
    made = Call(tmp_path)
    yield made
    made.close()


class Here:
    """The same command in this process, with the scratch environment in place of this process's and, unless a test
    takes it back, a canary that refuses."""

    def __init__(self, call: Call, monkeypatch, capsys) -> None:
        self.call, self.capsys = call, capsys
        for name in list(os.environ):
            if name not in call.environ and name != 'PYTEST_CURRENT_TEST':
                monkeypatch.delenv(name)
        for name, value in call.environ.items():
            monkeypatch.setenv(name, value)
        monkeypatch.chdir(call.caller)
        monkeypatch.setattr(run.canary, 'run', lambda **_: {'ok': False, 'reason': PAST})

    def __call__(self, *more: str, **options) -> tuple[int, str]:
        """The exit code, and the refusal printed."""
        return self.main(self.call.args(*more, **options))

    def main(self, argv: list[str]) -> tuple[int, str]:
        self.capsys.readouterr()
        code = command.main(argv)
        refused = [line for line in self.capsys.readouterr().err.splitlines()
                   if line.startswith('launcher: refused: ')]
        return code, refused[0].removeprefix('launcher: refused: ') if refused else ''

    def refusal(self, *more: str, **options) -> str:
        """The reason an accepted path of the result holds after a refusal; the file is then taken away."""
        code, printed = self(*more, **options)
        assert code == run.EXIT_REFUSED and printed, (code, printed)
        found = self.call.read()
        assert found is not None, f'no result was written: {printed}'
        assert ' '.join(found['reason'].split()) == printed
        assert found == {**found, 'version': 1, 'started': False, 'exit_code': None, 'cost': NOTHING_SPENT,
                         'confined': 'none'}
        assert not {'stopped_by', 'model_reported', 'provider', 'tokens', 'usage_limit', 'last_message'} & set(found)
        assert self.call.session() is None
        self.call.result.unlink()
        return found['reason']


@pytest.fixture
def here(call, monkeypatch, capsys):
    return Here(call, monkeypatch, capsys)


# ---- what turns the call on


@needs_git_bash
@pytest.mark.parametrize('option, value', [
    ('model', SMALL), ('effort', 'low'), ('run-usd', '1'), ('workdir', None), ('result', None)])
def test_an_option_of_the_call_without_a_task_is_refused(call, here, option, value):
    value = value or {'workdir': call.work, 'result': call.result}[option]
    code, printed = here.main(['run', f'--policy={call.policy}', f'--home={call.home}', f'--{option}={value}'])
    assert code == run.EXIT_REFUSED and printed and PAST not in printed
    assert call.session() is None


@needs_git_bash
def test_words_after_the_dashes_are_refused_with_a_task(call, here):
    for words in (['--', 'run', 'x'], ['--', '--help']):
        assert PAST not in here.refusal(*words)


@needs_git_bash
def test_with_a_task_every_other_option_of_the_call_may_be_left_out(call, here, monkeypatch):
    monkeypatch.chdir(call.work)
    assert here(workdir=None, result=None) == (run.EXIT_REFUSED, PAST)
    assert here.refusal() == PAST


@needs_git_bash
def test_an_unknown_option_is_a_usage_error(call, here):
    with pytest.raises(SystemExit) as raised:
        here('--no-such-option=1')
    assert raised.value.code == 2
    assert not call.result.exists()


# ---- what opencode gets


def session_of(call: Call, **options) -> dict:
    """What the stand-in opencode got from a call that ended well."""
    child = call.launch(**options)
    out, err = child.communicate(timeout=LIMIT_S)
    assert child.returncode == 0, err.decode(errors='replace')
    return call.session()


@needs_git_bash
def test_opencode_gets_the_fixed_command_line_the_task_and_the_working_folder(call):
    task = 'Uma linha.\r\nDuas, com ação e "aspas" \U0001f600\n'.encode() * 9000 + b'no line end'
    call.task.write_bytes(task)
    got = session_of(call, model=LARGE)
    title = got['argv'][6]
    assert got['argv'] == ['run', '--standalone', '--auto', '--format', 'json', '--title', title, '--model',
                           f'relay/{LARGE}']
    assert title.strip()
    assert got['stdin'] == {'sha256': hashlib.sha256(task).hexdigest(), 'bytes': len(task)}
    assert os.path.samefile(got['cwd'], call.work)


@needs_git_bash
def test_the_model_defaults_to_the_policy_s_and_the_folder_to_the_current_one(call):
    call.caller = call.probes / 'another'
    call.caller.mkdir()
    got = session_of(call, workdir=None)
    assert got['argv'][-1] == f'relay/{SMALL}'
    assert os.path.samefile(got['cwd'], call.caller)


@needs_git_bash
def test_the_launcher_s_own_standard_input_is_never_read(call):
    # The launcher reads through the same open file as this process, so a byte it took would move the position here.
    typed = call.outbox / 'typed.txt'
    typed.write_bytes(b'not for opencode\n' * 1000)
    with open(typed, 'rb', buffering=0) as given:
        got = session_of(call, stdin=given)
        assert given.tell() == 0
    assert got['stdin']['sha256'] == hashlib.sha256(call.task.read_bytes()).hexdigest()


# ---- the path of the result


@needs_git_bash
def test_a_refusal_after_the_path_is_written_in_it(call, here):
    # `refusal` reads every field. These come from different moments: the call's own checks, the start's, the canary.
    assert here.refusal(model='maker/unknown')
    outside = call.tmp / 'elsewhere'
    outside.mkdir()
    assert 'outside the test roots' in here.refusal(workdir=outside)
    (call.work / 'opencode.json').write_text('{}', encoding='utf-8')
    assert 'project configuration' in here.refusal()
    (call.work / 'opencode.json').unlink()
    assert here.refusal() == PAST


def refused_path(call: Call, here: Here, path: Path, **options) -> None:
    """The path is refused, and the call leaves every file and folder as it was."""
    before = call.files()
    code, printed = here(result=path, **options)
    assert code == run.EXIT_REFUSED and printed and PAST not in printed
    assert call.files() == before


@needs_git_bash
def test_a_result_that_exists_or_whose_folder_does_not_is_refused_and_nothing_is_written(call, here):
    there = call.outbox / 'there.json'
    there.write_bytes(b'kept')
    empty = call.outbox / 'empty.json'
    empty.touch()
    for path in (there, empty, call.caller, call.outbox / 'absent' / 'result.json', there / 'result.json'):
        refused_path(call, here, path)
    assert here.refusal() == PAST  # the control: a path of the same folder


@needs_git_bash
@needs_windows
def test_a_link_at_the_result_s_path_is_refused_also_when_it_leads_nowhere(call, here):
    target = call.tmp / 'target'
    target.mkdir()
    link = junction(call.outbox / 'link', target)
    refused_path(call, here, link)
    target.rmdir()
    refused_path(call, here, link)


PLACES = ['the root', 'the working folder', 'the home', 'the policy', 'the ledger', 'the key', 'a plugin root']


@needs_git_bash
@pytest.mark.parametrize('place', PLACES)
def test_a_result_inside_a_folder_the_session_or_the_launcher_uses_is_refused(call, here, place):
    outside = call.tmp / 'elsewhere'
    call.home.mkdir()
    folder, options = {
        'the root': (call.probes, {}), 'the working folder': (outside, {'workdir': outside}),
        'the home': (call.home, {}), 'the policy': (call.rules, {}), 'the ledger': (call.ledger, {}),
        'the key': (call.keys, {}), 'a plugin root': (call.roots[1], {})}[place]
    (folder / 'deeper').mkdir(parents=True)
    refused_path(call, here, folder / 'result.json', **options)
    refused_path(call, here, folder / 'deeper' / 'result.json', **options)
    beside = folder.with_name(folder.name + '-beside')
    beside.mkdir()
    code, _ = here(result=beside / 'result.json', **options)  # the control: a name that only begins like the folder's
    assert code == run.EXIT_REFUSED and read_json(beside / 'result.json')['started'] is False


@needs_git_bash
@needs_windows
def test_a_result_inside_a_root_is_refused_by_any_name_of_that_folder(call, here):
    refused_path(call, here, Path(str(call.probes).swapcase()) / 'RESULT.JSON')
    refused_path(call, here, call.outbox / '..' / 'probes' / 'result.json')
    junction(call.outbox / 'another-way', call.probes)
    refused_path(call, here, call.outbox / 'another-way' / 'result.json')


@needs_git_bash
def test_a_policy_that_cannot_be_read_is_written_in_a_path_that_passes_the_other_checks(call, here):
    call.home.mkdir()
    there = call.outbox / 'there.json'
    there.write_bytes(b'kept')
    missing = call.rules / 'missing.toml'
    broken = call.rules / 'broken.toml'
    broken.write_text('not toml = = =\n', encoding='utf-8')
    for path in (missing, broken):
        assert str(path) in here.refusal(policy=path)
        for bad in (there, call.outbox / 'absent' / 'r.json', call.work / 'r.json', call.home / 'r.json',
                    call.rules / 'r.json'):
            refused_path(call, here, bad, policy=path)


# ---- the order of the checks


@needs_git_bash
def test_the_checks_are_made_in_their_order(call, here):
    """Two things wrong at once give the refusal of the first."""
    wrong = [{'policy': call.rules / 'missing.toml'}, {'task': call.outbox / 'missing.md'}, {'model': 'maker/unknown'},
             {'effort': 'turbo'}, {'run_usd': '0'}]
    alone = [here.refusal(**options) for options in wrong]
    assert len(set(alone)) == len(wrong), alone
    for n, first in enumerate(wrong):
        for later in wrong[n + 1:]:
            assert here.refusal(**later, **first) == alone[n], (first, later)
    for options in wrong:
        refused_path(call, here, call.work / 'result.json', **options)


# ---- the policy by its name


@pytest.fixture
def daily(call, here):
    """The folder of the policies called by name, in the daily folder of the scratch profile."""
    folder = command.default_base(call.environ) / 'policy'
    assert folder.is_relative_to(call.tmp)
    folder.mkdir(parents=True)
    return folder


def marked(path: Path, mark: str) -> Path:
    """A policy whose refusal says which file was read."""
    return write_policy(path, {'profile': mark})


@needs_git_bash
def test_a_plain_name_is_looked_for_in_the_policy_folder_and_never_in_the_current_one(call, here, daily):
    for name in ('small', 'small_2', 'small-2.b', '7'):
        marked(daily / f'{name}.toml', f'folder-{name}')
        for planted in (name, f'{name}.toml'):
            marked(call.caller / planted, 'current')
        assert f'folder-{name}' in here.refusal(policy=name)
        # Without a task as well.
        code, printed = here.main(['run', f'--policy={name}', f'--home={call.home}'])
        assert code == run.EXIT_REFUSED and f'folder-{name}' in printed


@needs_git_bash
def test_a_name_with_a_slash_or_the_ending_is_a_file(call, here, daily):
    marked(daily / 'small.toml', 'folder')
    marked(call.caller / 'small', 'current-plain')
    marked(call.caller / 'small.toml', 'current-toml')
    for given, mark in (('./small', 'current-plain'), ('small.toml', 'current-toml'),
                        (str(call.caller / 'small'), 'current-plain')):
        assert mark in here.refusal(policy=given)


@needs_windows
@needs_git_bash
def test_a_name_with_a_backslash_is_a_file(call, here, daily):
    marked(call.caller / 'small', 'current-plain')
    assert 'current-plain' in here.refusal(policy='.\\small')


@needs_git_bash
def test_a_name_absent_from_the_policy_folder_is_refused_and_a_file_of_that_name_is_pointed_at(call, here, daily):
    assert str(daily / 'small.toml') in here.refusal(policy='small')
    marked(call.caller / 'small', 'current')
    reason = here.refusal(policy='small')
    assert str(daily / 'small.toml') in reason and './small' in reason


@needs_git_bash
@pytest.mark.parametrize('name', ['.small', '..', 'sm all', 'small*', 'small:x', 'small$', '-small'])
def test_a_name_with_another_character_or_a_first_dot_is_refused(call, here, daily, name):
    accepted = name == '-small'
    if os.name != 'nt' or not set(name) & set('*:'):
        marked(daily / f'{name}.toml', 'folder')
    assert ('folder' in here.refusal(policy=name)) is accepted


def test_status_takes_a_policy_by_its_name(call, here, daily, capsys):
    (daily / 'small.toml').write_text('not toml = = =\n', encoding='utf-8')
    (call.caller / 'small').write_text('not toml either = = =\n', encoding='utf-8')
    argv = ['status', f'--home={call.home}', '--policy=small']
    capsys.readouterr()
    command.main(argv)
    printed = capsys.readouterr().out
    assert str(daily / 'small.toml') in printed and str(call.caller) not in printed
    (daily / 'small.toml').unlink()
    code, refused = here.main(argv)
    assert code == run.EXIT_REFUSED and str(daily / 'small.toml') in refused and './small' in refused


def test_record_policy_takes_a_policy_by_its_name(call, here, daily):
    text = call.policy.read_bytes()
    (daily / 'small.toml').write_bytes(text)
    (call.caller / 'small').write_bytes(text + b'# another\n')
    code, _ = here.main(['record-policy', '--policy=small'])
    assert code == 0
    assert policy.recorded_hash(daily / 'small.toml') == hashlib.sha256(text).hexdigest()
    assert [p.name for p in call.caller.iterdir()] == ['small']
    for path in daily.iterdir():
        path.unlink()
    code, refused = here.main(['record-policy', '--policy=small'])
    assert code == run.EXIT_REFUSED and str(daily / 'small.toml') in refused and './small' in refused
    assert [p.name for p in call.caller.iterdir()] == ['small'] and not list(daily.iterdir())


# ---- the task


@needs_git_bash
def test_a_task_that_is_not_a_readable_text_file_is_refused(call, here):
    empty, latin, wide = (call.outbox / name for name in ('empty.md', 'latin.md', 'wide.md'))
    empty.touch()
    latin.write_bytes('uma ação'.encode('latin-1'))
    wide.write_bytes('a task'.encode('utf-16'))
    for path in (call.outbox / 'missing.md', call.outbox, empty, latin, wide, os.devnull):
        assert here.refusal(task=path) != PAST, path
    call.task.write_bytes('uma ação \U0001f600, no line end'.encode())
    assert here.refusal() == PAST


@needs_git_bash
@needs_windows
def test_a_task_another_program_keeps_for_itself_is_refused(call, here):
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(call.task), 0x80000000, 0, None, 3, 0, None)  # to read, shared with nobody
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    try:
        assert here.refusal() != PAST
    finally:
        kernel32.CloseHandle(handle)
    assert here.refusal() == PAST


# ---- the model and the effort


@needs_git_bash
def test_a_model_without_a_table_is_refused_with_the_models_the_policy_has(call, here):
    for name in ('maker/unknown', 'small', f'relay/{SMALL}', SMALL.upper()):
        reason = here.refusal(model=name)
        assert all(known in reason for known in PRICES), reason
    for name in PRICES:
        assert here.refusal(model=name) == PAST


def test_a_policy_s_model_may_list_the_efforts_it_takes(tmp_path):
    def with_efforts(efforts: object) -> policy.Policy:
        path = write_policy(tmp_path / 'policy.toml', {
            'profile': 'test', 'test_roots': [str(tmp_path)], 'plugin_roots': plugin_roots(tmp_path)},
            {'upstream': CLOSED, 'endpoint': None, 'key_file': str(tmp_path / 'key'), 'model': SMALL,
             'prices': {SMALL: {**PRICE, 'efforts': efforts}, PLAIN: PRICE}})
        return policy.load(path, ENV)

    assert with_efforts(['low', 'high']).relay.prices == {SMALL: (0.0, 250.0), PLAIN: (0.0, 250.0)}
    for bad in ('high', ['high', 3], True):
        with pytest.raises(Refused, match='efforts'):
            with_efforts(bad)
    assert policy.load(make_test_policy(tmp_path), ENV)


@needs_git_bash
def test_an_effort_outside_the_model_s_own_list_is_refused(call, here):
    for effort in ('low', 'high'):
        assert here.refusal(effort=effort) == PAST
    for effort in ('medium', 'High', 'hig', 'low high'):
        reason = here.refusal(effort=effort)
        assert 'low' in reason and 'high' in reason and reason != PAST
    assert here.refusal(effort='medium', model=LARGE) == PAST
    reason = here.refusal(effort='low', model=PLAIN)
    assert 'efforts' in reason and PLAIN in reason


@needs_git_bash
@pytest.mark.parametrize('upstream, taken', [
    ('https://openrouter.ai/api', True), ('https://provider.example.invalid/api', False), (CLOSED, False)])
def test_in_the_real_profile_an_effort_needs_the_router_as_the_provider(call, here, upstream, taken):
    call.write_real_policy(upstream=upstream)
    # An amount above the policy's is refused by the next check, so nothing goes past it here.
    after = here.refusal(run_usd='3')
    assert (here.refusal(effort='high', run_usd='3') == after) is taken


# ---- the amount


def amounts(reason: str) -> list[float]:
    return [float(found) for found in re.findall(r'\d+(?:\.\d+)?', reason)]


@needs_git_bash
def test_the_amount_is_a_positive_number_up_to_the_policy_s(call, here):
    for amount in ('0', '-1', '-0.0', 'nan', 'inf', '-inf', 'much', '1,5'):
        assert here.refusal(run_usd=amount) != PAST, amount
    for amount in ('2', '2.0', '0.25', '1.5'):
        assert here.refusal(run_usd=amount) == PAST, amount
    for amount in (2.01, 1000.0):
        said = amounts(here.refusal(run_usd=amount))
        assert amount in said and 2.0 in said, said


# Each of these is 20,000 bytes once escaped.
TASKS = {'plain': 'a' * 20_000, 'letters': 'ção' * 4_000, 'pictures': '\U0001f600' * 5_000, 'quotes': '"\\' * 5_000,
         'lines': 'a\n' * 6_000 + 'a' * 2_000, 'windows-lines': 'a\r\n' * 4_000}


@needs_git_bash
@pytest.mark.parametrize('name', TASKS)
def test_the_amount_covers_the_worst_cost_of_the_first_request(call, here, name):
    """100 USD for a million input tokens: 2 for the task, each byte of it a token once escaped, and 6 for the 60,000
    bytes beside it; 1 for the output. A cent is 100 bytes, more than any quotes around the text."""
    text = TASKS[name]
    assert len(json.dumps(text, ensure_ascii=False).encode()) == 20_000 + 2
    call.task.write_bytes(text.encode())
    dear = {SMALL: {'input_usd_per_mtok': 100.0, 'output_usd_per_mtok': 1000.0}, LARGE: PRICE}
    call.write_policy(run_usd=20.0, prices=dear)
    assert here.refusal(run_usd='9.01') == PAST
    said = amounts(here.refusal(run_usd='8.99'))
    assert 8.99 in said and any(math.isclose(amount, 9.0, abs_tol=0.005) for amount in said), said
    assert here.refusal(run_usd='0.25', model=LARGE) == PAST  # the model's own prices
    # Without the option, the policy's own amount.
    call.write_policy(run_usd=9.01, prices=dear)
    assert here.refusal() == PAST
    call.write_policy(run_usd=8.99, prices=dear)
    said = amounts(here.refusal())
    assert 8.99 in said and any(math.isclose(amount, 9.0, abs_tol=0.005) for amount in said), said


# ---- the working folder, the session's only root


def reached(call: Call) -> list[Path]:
    """The folders of the policy's root that the rendered session may reach."""
    config = read_json(call.home / 'xdg' / 'config' / 'opencode' / 'opencode.json')
    given = [item['resource'] for item in config['permissions']
             if item['action'] == 'external_directory' and item['effect'] == 'allow']
    given += config['plugins'][0]['options'].get('allowed_roots', [])
    folders = [Path(re.sub(r'[\\/]\*+$', '', text)) for text in given]
    return [folder for folder in folders if tree.within(folder, call.work.parent)]


@needs_git_bash
@pytest.mark.parametrize('profile', ['test', 'real'])
def test_the_session_reaches_the_working_folder_and_nothing_else_of_the_policy_s_root(call, here, profile):
    if profile == 'real':
        call.write_real_policy()
    (call.work.parent / 'beside').mkdir()
    assert here.refusal() == PAST
    found = reached(call)
    assert found and all(tree.within(folder, call.work) for folder in found), found


@needs_git_bash
def test_a_working_folder_outside_the_real_policy_s_root_is_refused(call, here):
    call.write_real_policy()
    outside = call.tmp / 'daily-beside'
    outside.mkdir()
    assert here.refusal(workdir=outside) != PAST
    assert here.refusal() == PAST
    refused_path(call, here, call.daily / 'result.json')


@needs_git_bash
def test_a_repository_beside_the_working_folder_refuses_nothing_and_one_in_it_does(call, here):
    call.write_real_policy()
    beside = repo(call.daily / 'beside', call.environ, remote='git@example.invalid:o/r.git')
    _config(beside, call.environ, 'core.fsmonitor', 'C:/x/monitor.exe')
    (call.daily / 'odd').mkdir()
    (call.daily / 'odd' / '.git').write_text('not a gitdir line\n', encoding='utf-8')
    if os.name == 'nt':
        junction(call.daily / 'linked', call.caller)
    assert here.refusal() == PAST
    repo(call.work, call.environ, remote='git@example.invalid:o/r.git')
    assert call.work.name in here.refusal()


# ---- a model's own output limit


def test_a_model_s_table_may_hold_its_own_output_limit(tmp_path):
    def with_limit(limit: object) -> policy.Policy:
        path = write_policy(tmp_path / 'policy.toml', {
            'profile': 'test', 'test_roots': [str(tmp_path)], 'plugin_roots': plugin_roots(tmp_path)},
            {'upstream': CLOSED, 'endpoint': None, 'key_file': str(tmp_path / 'key'), 'model': SMALL,
             'max_output_tokens': 1000, 'prices': {SMALL: {**PRICE, 'max_output_tokens': limit}, PLAIN: PRICE}})
        return policy.load(path, ENV)

    found = with_limit(3000).relay
    assert found.prices == {SMALL: (0.0, 250.0), PLAIN: (0.0, 250.0)} and found.max_output_tokens == 1000
    for bad in (0, -1, 2.5, '3000', True):
        with pytest.raises(Refused, match='max_output_tokens'):
            with_limit(bad)


@needs_git_bash
def test_the_least_amount_counts_the_model_s_own_output_limit(call, here):
    call.write_policy(prices={SMALL: PRICE, LARGE: {**PRICE, 'max_output_tokens': 3000},
                              PLAIN: {**PRICE, 'max_output_tokens': 400}})
    for model, least in ((SMALL, 0.25), (LARGE, 0.75), (PLAIN, 0.1)):
        assert here.refusal(model=model, run_usd=f'{least + 0.01:.2f}') == PAST
        said = amounts(here.refusal(model=model, run_usd=f'{least - 0.01:.2f}'))
        assert any(math.isclose(amount, least, abs_tol=0.005) for amount in said), said


# ---- beside the call


def test_a_setup_without_pinned_relay_values_writes_ceilings_that_leave_room_for_a_session(tmp_path):
    owner = Owner(tmp_path)
    owner.pins.pop('relay', None)
    assert owner.setup().policy_written
    written = owner.policy()['relay']
    assert [written[name] for name in ('run_usd', 'day_usd', 'month_usd')] == [8, 10, 25]


def test_the_first_start_after_a_setup_shows_each_pinned_ceiling_as_an_added_line(tmp_path):
    owner = Owner(tmp_path)
    owner.pins['relay'] = {'upstream': 'https://provider.example.invalid/api', 'max_output_tokens': 32000, 'run_usd': 8,
                           'day_usd': 10, 'month_usd': 25}
    assert owner.setup().policy_written
    path = owner.base / 'policy' / 'policy.toml'
    written = owner.policy()['relay']
    assert [written[name] for name in ('run_usd', 'day_usd', 'month_usd')] == [8, 10, 25]
    kept = tomllib.loads(policy.recorded_copy(path).read_text(encoding='utf-8'))['relay']
    assert [kept[name] for name in ('run_usd', 'day_usd', 'month_usd')] == ['FILL-IN'] * 3
    shown = policy.change(path, path.read_bytes()).splitlines()
    for line in ('+run_usd = 8', '+day_usd = 10', '+month_usd = 25'):
        assert line in shown


def _config(clone: Path, env: dict, *args: str) -> None:
    git(['config', *args], clone, env)


def _apart(clone: Path, env: dict) -> Path:
    """The clone's git folder moved away from it, as a linked work tree's is."""
    away = clone.parent.parent / 'apart' / 'away.git'
    away.parent.mkdir()
    git(['init', '-q', f'--separate-git-dir={away}'], clone, env)
    return away


def _apart_and_broken(clone: Path, env: dict) -> None:
    (_apart(clone, env) / 'config').write_text('[core\n', encoding='utf-8')


def _linked(clone: Path, env: dict) -> None:
    (clone / 'src').mkdir()
    (clone.parent.parent / 'target').mkdir()
    junction(clone / 'src' / 'linked', clone.parent.parent / 'target')


PROBLEMS = {
    'a-remote-over-ssh': lambda clone, env: git(
        ['remote', 'set-url', 'origin', 'git@example.invalid:o/r.git'], clone, env),
    'a-remote-with-a-user': lambda clone, env: git(
        ['remote', 'set-url', 'origin', 'https://someone@example.invalid/o/r.git'], clone, env),
    'a-local-program': lambda clone, env: _config(clone, env, 'core.fsmonitor', 'C:/x/monitor.exe'),
    'a-hooks-folder': lambda clone, env: _config(clone, env, 'core.hooksPath', 'C:/x/hooks'),
    'a-local-program-in-a-git-folder-apart': lambda clone, env: _config(_apart(clone, env), env, '--file', 'config',
                                                                        'core.fsmonitor', 'C:/x/monitor.exe'),
    'a-broken-configuration': lambda clone, env: (clone / '.git' / 'config').write_text('[core\n', encoding='utf-8'),
    'a-broken-configuration-in-a-git-folder-apart': _apart_and_broken,
    'a-junction': _linked,
}


@pytest.mark.parametrize('problem', PROBLEMS)
def test_a_refusal_about_a_clone_under_a_root_names_the_clone_s_folder(tmp_path, problem):
    if problem == 'a-junction' and os.name != 'nt':
        pytest.skip('junctions are a Windows form')
    env = git_env(tmp_path)
    start = repo(tmp_path / 'daily' / 'start', env, remote=HTTPS)
    clone = repo(tmp_path / 'daily' / 'the-clone', env, remote=HTTPS)
    gitcheck.check(load(tmp_path), start, env)
    PROBLEMS[problem](clone, env)
    with pytest.raises(Refused) as raised:
        gitcheck.check(load(tmp_path), start, env)
    assert str(clone).casefold() in str(raised.value).replace('/', '\\' if os.name == 'nt' else '/').casefold()


def test_a_git_file_that_leads_nowhere_names_its_clone(tmp_path):
    env = git_env(tmp_path)
    start = repo(tmp_path / 'daily' / 'start', env, remote=HTTPS)
    clone = tmp_path / 'daily' / 'the-clone'
    clone.mkdir()
    for text in (b'not a gitdir line\n', b'gitdir: \xff\xfe\n', b'gitdir: C:/x/absent.git\n'):
        (clone / '.git').write_bytes(text)
        with pytest.raises(Refused) as raised:
            gitcheck.check(load(tmp_path), start, env)
        assert str(clone).casefold() in str(raised.value).replace('/', '\\' if os.name == 'nt' else '/').casefold()
