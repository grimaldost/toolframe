"""A call against what goes wrong around it: what an earlier task left, a session that writes in the launcher's own files, a
result that somebody holds, a caller that does not listen, and a launcher stopped halfway."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tests.launcher import test_relay_call as relay_call
from tests.launcher.test_call_checks import call, here, read_json  # noqa: F401 - two are fixtures
from tests.launcher.test_call_result import HEAD, HOLD, LIMIT_S, WORD, calls, good  # noqa: F401 - `calls` is a fixture
from tests.launcher.test_relay_stopped import whole
from tests.processes import process_gone
from toolframe.launcher import result as result_mod
from toolframe.launcher import run
from toolframe.launcher.relay import Notes
from toolframe.launcher.result import Result, denied_since

needs_windows = pytest.mark.skipif(os.name != 'nt', reason='another program holds a file open only on Windows')


# ---- what an earlier task left in another folder of the same root


@needs_windows
def test_a_program_an_earlier_task_left_on_path_is_refused_and_never_run(call, here, monkeypatch):  # noqa: F811
    call.write_real_policy()
    left, ran = call.daily / 'other' / 'bin', call.scene / 'ran.txt'
    left.mkdir(parents=True)
    (left / 'git.cmd').write_text(f'@echo ran >> "{ran}"\r\n@"{shutil.which("git")}" %*\r\n', newline='')
    path = next(name for name in os.environ if name.upper() == 'PATH')
    monkeypatch.setenv(path, str(left) + os.pathsep + os.environ[path])
    assert 'where a session can write it' in here.refusal()
    assert not ran.exists()


def test_a_home_in_another_folder_of_a_root_is_refused(call, here):  # noqa: F811
    call.write_real_policy()
    assert 'where the session could change it' in here.refusal(home=call.daily / 'other' / 'home')


# ---- a session that writes in the launcher's own files


@pytest.mark.parametrize('line', [{'entries': 5}, {'entries': 'x'}, {'refusals': 7}, {'entries': [3], 'refusals': {}}],
                         ids=['a-number', 'a-text', 'refusals', 'inside'])
def test_a_line_of_another_form_in_the_bridge_s_log_says_little_and_stops_nothing(tmp_path, line):
    log = tmp_path / 'log.jsonl'
    log.write_text(json.dumps({'command': 'pre', 'decision': 'deny', 'tool': 'shell', **line}) + '\n', encoding='utf-8')
    assert denied_since(log, 0) == ['shell: ']


def test_a_step_of_the_end_that_fails_is_said_and_keeps_no_other_from_running(tmp_path, capsys):
    def breaks() -> None:
        raise TypeError('of another form')

    found = Result(tmp_path / 'r.json')
    assert run._at_end(found, breaks) is None
    assert found.end(0) is True
    said = json.loads(found.path.read_text(encoding='utf-8'))
    assert said['stopped_by'] == 'finished' and 'breaks: TypeError' in said['losses'][0]
    assert 'breaks: TypeError' in capsys.readouterr().err


@needs_windows
def test_a_session_that_closes_the_launcher_s_own_record_was_still_a_session(calls):  # noqa: F811
    with calls(good()) as caller:
        done = caller.run(
            "import glob\nask(); text('done')\n"
            f"found = glob.glob({str(caller.call.home)!r} + '/runs/*/launch.json')[0]\nos.remove(found)\n"
            "subprocess.run(['cmd', '/c', 'mklink', '/J', found.replace('/', chr(92)), str(FOLDER)], check=True,"
            " stdout=subprocess.DEVNULL)")
    assert done.code == 0 and done.result['stopped_by'] == 'finished' and 'reason' not in done.result


# ---- a result somebody holds


@needs_windows
def test_a_result_held_past_the_end_is_written_once_it_is_let_go(calls):  # noqa: F811
    with calls(good()) as caller:
        child = caller.start("wait_for('go'); ask(); text('done'); note('ended', 1)")
        caller.until(caller.call.session, 'the start of the session')
        with open(caller.call.result, 'rb'):
            caller.go('go')
            caller.until(lambda: read_json(caller.call.scene / 'ended'), 'the end of the session')
            time.sleep(result_mod.REPLACE_S + 1)
        done = caller.end(child)
    assert done.code == 0 and done.result['started'] is True and done.result['stopped_by'] == 'finished'


@needs_windows
def test_a_result_nobody_lets_go_is_said_to_be_old(tmp_path, monkeypatch):
    monkeypatch.setattr(result_mod, 'LAST_S', 0.1)
    found = Result(tmp_path / 'r.json')
    with open(found.path, 'rb'):
        assert found.end(0) is False
    assert found.end(0) is True


@needs_windows
def test_the_file_beside_the_result_held_by_another_program_costs_no_request(tmp_path, monkeypatch):
    monkeypatch.setattr(result_mod, 'REPLACE_S', 0.1)
    found = Result(tmp_path / 'r.json')
    found.wanted = relay_call.ASKED
    beside = tmp_path / f'r.json.{os.getpid()}.tmp'
    beside.write_text('x', encoding='utf-8')
    with relay_call.session(tmp_path, only=relay_call.ASKED, notes=found) as (relay, _), open(beside, 'rb'):
        assert relay_call.send(relay, relay_call.REQUEST)[0] == 200
        assert found.write(0.1) is False


# ---- what is known before it is spent


class Order(Notes):
    """How many requests the provider had when the relay first said that something changed."""

    provider, seen = None, None

    def changed(self) -> None:
        if self.seen is None:
            self.seen = len(self.provider.bodies)


def test_a_reservation_is_told_before_the_request_is_sent(tmp_path):
    notes = Order()
    with relay_call.session(tmp_path, only=relay_call.ASKED, notes=notes) as (relay, provider):
        notes.provider = provider
        assert relay_call.send(relay, relay_call.REQUEST)[0] == 200
    assert notes.seen == 0


@pytest.mark.parametrize('raw', [b'{}', b'<html>login</html>'])
def test_an_answer_with_nothing_of_a_model_in_it_started_nothing(tmp_path, raw):
    found = Result(tmp_path / 'r.json')
    found.wanted = relay_call.ASKED
    with relay_call.session(tmp_path, whole(raw), only=relay_call.ASKED, notes=found) as (relay, _):
        relay_call.send(relay, relay_call.REQUEST)
    assert json.loads(found.path.read_text(encoding='utf-8'))['started'] is False


# ---- a caller that was started from a terminal, one that names a path in another form, one that does not read


def test_a_changed_policy_is_refused_and_nobody_is_asked_even_at_a_terminal(call, here, monkeypatch):  # noqa: F811
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            raise OSError

    call.write_real_policy()
    changed = call.policy.read_text(encoding='utf-8') + '\n# changed\n'
    call.policy.write_text(changed, encoding='utf-8')
    given = Terminal('record\nrest')
    monkeypatch.setattr(sys, 'stdin', given)
    assert 'toolframe record-policy' in here.refusal()
    assert given.tell() == 0
    assert 'toolframe record-policy' in here.refusal()  # and it was not recorded


@needs_windows
def test_a_result_named_in_another_form_of_a_path_is_refused(call, here):  # noqa: F811
    code, printed = here(result='\\\\?\\' + str(call.work / 'result.json'))
    assert code == run.EXIT_REFUSED and 'drive letter' in printed
    assert not (call.work / 'result.json').exists()


def test_a_caller_that_never_reads_still_gets_the_code_and_the_result(calls):  # noqa: F811
    with calls(good()) as caller:
        child = caller.start("raw(b'x' * 200_000 + b'\\n')")
        assert child.wait(LIMIT_S) == 0
        assert caller.call.read()['stopped_by'] == 'finished'
        child.stdout.read()
        assert b'Fatal' not in child.stderr.read()


# ---- a launcher that fails or is stopped halfway


def test_a_task_gone_before_opencode_opens_is_a_refusal_with_its_reason(calls):  # noqa: F811
    with calls(good()) as caller:
        (caller.call.scene / 'canary.py').write_text(
            f"canary(os.environ['TOOLFRAME_CANARY_NONCE']); os.remove({str(caller.call.task)!r})", encoding='utf-8')
        done = caller.end(caller.start('ask()'))
    assert done.code == run.EXIT_REFUSED and 'cannot be read any more' in done.result['reason']


def test_a_launcher_stopped_halfway_says_nothing_held(tmp_path):
    class Interrupted:
        looks = 0

        def is_set(self) -> bool:
            self.looks += 1
            if self.looks == 1:
                raise KeyboardInterrupt
            return False

    found, task = Result(tmp_path / 'r.json'), tmp_path / 'task.md'
    task.write_text('x', encoding='utf-8')
    watch = SimpleNamespace(changed=Interrupted(), change=None, stop=lambda: None, check=lambda: None)
    plan = SimpleNamespace(
        argv=[sys.executable, '-c', 'import time; time.sleep(30)'], workdir=tmp_path, env=dict(os.environ), relay=None,
        home=SimpleNamespace(data=tmp_path), policy=SimpleNamespace(real=True, mcp_servers={}), call=None)
    with pytest.raises(KeyboardInterrupt):
        run._run_call(plan, SimpleNamespace(result=found, task=task), watch, tmp_path / 'no.log', 0)
    said = json.loads(found.path.read_text(encoding='utf-8'))
    assert said['confined'] == 'none' and said['exit_code'] is None and 'stopped_by' not in said


@needs_windows
def test_nothing_outlives_a_launcher_killed_from_outside(calls):  # noqa: F811
    with calls([HEAD, WORD, HOLD]) as caller:
        child = caller.start("left_running('left'); note('me', os.getpid()); ask()")
        caller.reads(lambda found: found['cost']['amount'], 'the request')
        child.kill()
        child.wait(LIMIT_S)
        assert all(process_gone(read_json(caller.call.scene / name)) for name in ('left', 'me'))
