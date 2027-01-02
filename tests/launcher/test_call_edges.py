"""A call against what goes wrong around it: what an earlier task left, a session that writes in the launcher's own
files, a result that somebody holds, a caller that does not listen, and a launcher stopped halfway."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.launcher import test_relay_call as relay_call
from tests.launcher.test_call_checks import call, here, read_json  # noqa: F401 - two are fixtures
from tests.launcher.test_call_result import HEAD, HOLD, LIMIT_S, WORD, calls, good  # noqa: F401 - `calls` is a fixture
from tests.launcher.test_relay_stopped import whole
from tests.processes import process_gone
from toolframe.bridge.entries import find_command
from toolframe.launcher import result as result_mod
from toolframe.launcher import run
from toolframe.launcher.call import without_written
from toolframe.launcher.policy import Refused
from toolframe.launcher.relay import Notes
from toolframe.launcher.result import Result, denied_since

needs_windows = pytest.mark.skipif(os.name != 'nt', reason='another program holds a file open only on Windows')


# ---- what an earlier task left in another folder of the same root


NAMES = ('git', 'uv', 'uvx', 'rg', 'node', 'bash', 'sh', 'python', 'python3', 'py', 'pwsh', 'powershell', 'cmd', 'ssh',
         'taskkill')


@needs_windows
@pytest.mark.parametrize('place', ['other', 'work'], ids=['another-clone', 'the-clone-itself'])
def test_no_program_an_earlier_task_left_on_path_is_started(calls, monkeypatch, place):  # noqa: F811
    """Each program the launcher, opencode or a hook starts by its name, planted first on the caller's PATH."""
    with calls(good()) as caller:
        call = caller.call
        call.write_real_policy()
        left, ran = (call.work if place == 'work' else call.daily / place) / 'bin', call.scene / 'ran.txt'
        left.mkdir(parents=True)
        for name in NAMES:
            (left / f'{name}.cmd').write_text(f'@echo {name} >> "{ran}"\r\n', newline='')
        path = next(name for name in call.environ if name.upper() == 'PATH')
        call.environ[path] = os.pathsep.join([str(left), 'relative', call.environ[path]])
        done = caller.run("note('path', os.environ['PATH']); ask(); text('done')")
        folders = read_json(call.scene / 'path').split(os.pathsep)
    assert done.code == 0 and done.result['stopped_by'] == 'finished', done.err
    assert not ran.exists(), ran.read_text()
    assert str(left) not in folders and 'relative' not in folders
    assert all(left not in Path(find_command(name, os.pathsep.join(folders)) or '/').parents for name in NAMES)
    assert [line for line in done.result['losses'] if str(left) in line]


def test_the_folders_of_path_a_session_can_write_in_are_left_out_by_their_links_too(tmp_path):
    root, kept = tmp_path / 'root', tmp_path / 'kept'
    (root / 'bin').mkdir(parents=True)
    kept.mkdir()
    given = {'Path': os.pathsep.join([str(kept), str(root / 'bin'), f'"{root / "bin"}"', '', '.', str(root)]), 'X': '1'}
    found, left = without_written(given, (root,))
    assert found == {'Path': str(kept), 'X': '1'}
    assert left == [str(root / 'bin'), f'"{root / "bin"}"', '.', str(root)]
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(tmp_path / 'by-a-link'), str(root / 'bin')], check=True,
                       stdout=subprocess.DEVNULL)
    else:
        (tmp_path / 'by-a-link').symlink_to(root / 'bin')
    assert without_written({'PATH': str(tmp_path / 'by-a-link')}, (root,))[0] == {'PATH': ''}


@pytest.mark.parametrize('field, words', [('ripgrep', 'where a session can write it'), ('key_file', 'inside the root')])
def test_what_the_policy_trusts_in_another_folder_of_a_root_is_refused(call, here, field, words):  # noqa: F811
    call.write_real_policy()
    left = call.daily / 'other' / 'left'
    left.parent.mkdir(parents=True)
    left.write_bytes(b'left by another task\n')
    if field == 'ripgrep':
        digest = hashlib.sha256(left.read_bytes()).hexdigest()
        call.write_real_policy(fields={'ripgrep': str(left), 'ripgrep_sha256': digest})
    else:
        call.write_real_policy(key_file=str(left))
    assert words in here.refusal()


@needs_windows
def test_a_home_named_in_another_form_of_a_path_is_refused(call, here):  # noqa: F811
    """Written so, a home in a root, or a result in the home, would not be seen as one."""
    call.write_real_policy()
    code, printed = here(home='\\\\?\\' + str(call.daily / 'other' / 'home'))
    assert code == run.EXIT_REFUSED and 'drive letter' in printed
    with pytest.raises(Refused, match='drive letter'):
        run.plan(call.policy, Path('\\\\?\\' + str(call.home)), call.work, [], dict(os.environ))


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


class Told(Notes):
    """Writes down that it was told of a change."""

    def __init__(self, order: list[str]) -> None:
        self.order = order

    def changed(self) -> None:
        self.order.append('told')


def test_a_reservation_is_told_before_the_request_is_sent(tmp_path):
    order = []
    with relay_call.session(tmp_path, only=relay_call.ASKED, notes=Told(order)) as (relay, _):
        opened = relay.connect

        def connect(timeout: float):
            connection = opened(timeout)
            sends = connection.request
            connection.request = lambda *given, **more: (order.append('sent'), sends(*given, **more))[1]
            return connection

        relay.connect = connect
        assert relay_call.send(relay, relay_call.REQUEST)[0] == 200
    assert order[:2] == ['told', 'sent']


def test_an_older_client_that_gets_its_stream_whole_was_answered_too(tmp_path):
    found = Result(tmp_path / 'r.json')
    found.wanted = relay_call.ASKED
    events = b''.join(b'data: %s\n\n' % json.dumps(event).encode() for event in (
        {'choices': [{'delta': {'content': 'hi'}}]}, {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}))
    streamed = whole(events, ctype='text/event-stream')
    with relay_call.session(tmp_path, streamed, notes=found) as (relay, _):
        body = json.dumps({**relay_call.REQUEST, 'stream': True}).encode()
        with socket.create_connection(('127.0.0.1', relay.server_address[1]), timeout=60) as client:
            client.sendall(b'POST /v1/chat/completions HTTP/1.0\r\nAuthorization: Bearer ' + relay.capability.encode()
                           + b'\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            assert b' 200 ' in client.makefile('rb').readline()
    said = json.loads(found.path.read_text(encoding='utf-8'))
    assert said['started'] is True and 'stopped_by' not in said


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


class Quiet:
    """A watch that sees nothing; `interrupt`, one whose first look is a Ctrl+C."""

    def __init__(self, interrupt: bool = False) -> None:
        self.changed, self.change, self.interrupt = self, None, interrupt

    def is_set(self) -> bool:
        if self.interrupt:
            self.interrupt = False
            raise KeyboardInterrupt
        return False

    def stop(self) -> None:
        pass

    def check(self) -> None:
        return None


def opened(tmp_path: Path, code: str, watch: Quiet) -> tuple[Result, list]:
    """A result, and the arguments of `run._run_call` for a session that is the Python `code`."""
    found, task = Result(tmp_path / 'r.json'), tmp_path / 'task.md'
    task.write_text('x', encoding='utf-8')
    home = SimpleNamespace(data=tmp_path, run=tmp_path, dir=tmp_path)
    plan = SimpleNamespace(
        argv=[sys.executable, '-c', code], workdir=tmp_path, env=dict(os.environ), relay=None, home=home, call=None,
        policy=SimpleNamespace(real=True, mcp_servers={}))
    return found, [plan, SimpleNamespace(result=found, task=task), watch, tmp_path / 'no.log', 0]


def test_a_launcher_stopped_halfway_says_nothing_held(tmp_path):
    found, given = opened(tmp_path, 'import time; time.sleep(30)', Quiet(interrupt=True))
    with pytest.raises(KeyboardInterrupt):
        run._run_call(*given)
    said = json.loads(found.path.read_text(encoding='utf-8'))
    assert said['confined'] == 'none' and said['exit_code'] is None and 'stopped_by' not in said


def test_a_session_s_result_is_closed_whatever_else_of_the_end_fails(tmp_path, monkeypatch, capsys):
    def breaks(*given) -> None:
        raise TypeError('of another form')

    monkeypatch.setattr(run, 'warn_unconnected', breaks)
    monkeypatch.setattr(run, 'denied_since', breaks)
    found, given = opened(tmp_path, 'pass', Quiet())
    assert run._run_call(*given) == 0
    said = json.loads(found.path.read_text(encoding='utf-8'))
    assert said['stopped_by'] == 'finished' and said['exit_code'] == 0 and said['confined'] == 'tools'
    assert 'a step of the end failed' in capsys.readouterr().err


@needs_windows
def test_a_result_that_could_not_be_closed_is_said(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(result_mod, 'LAST_S', 0.1)
    found, given = opened(tmp_path, 'pass', Quiet())
    with open(found.path, 'rb'):
        assert run._run_call(*given) == 0
    assert 'loss: the result' in capsys.readouterr().err


def test_a_launcher_that_fails_by_itself_says_why_in_the_result(call, here, monkeypatch):  # noqa: F811
    def breaks(*given, **more) -> None:
        raise RuntimeError('of its own')

    monkeypatch.setattr(run, 'plan', breaks)
    with pytest.raises(RuntimeError):
        here()
    assert call.read()['reason'] == 'the launcher failed: RuntimeError: of its own'


@needs_windows
def test_nothing_outlives_a_launcher_killed_from_outside(calls):  # noqa: F811
    with calls([HEAD, WORD, HOLD]) as caller:
        child = caller.start("left_running('left'); note('me', os.getpid()); ask()")
        caller.reads(lambda found: found['cost']['amount'], 'the request')
        child.kill()
        child.wait(LIMIT_S)
        assert all(process_gone(read_json(caller.call.scene / name)) for name in ('left', 'me'))
