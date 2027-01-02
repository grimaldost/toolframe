"""How the runner reads each entry's ending, runs the listed entries at once, and decides a `pre` call."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess

import pytest

from tests.bridge.helpers import (
    Bridge,
    envelope,
    make_plugin,
    python,
    recording,
    rows_for,
    shell_event,
    standin,
)
from tests.processes import HANG_GUARD_S, process_gone
from toolframe.bridge.entries import script_of

TAG = '[toolframe bridge]'


def one_entry_bridge(tmp_path, entry: dict, event: str = 'PreToolUse', **options) -> Bridge:
    root = make_plugin(tmp_path / 'roots', 'demo', {event: [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]})
    return Bridge(tmp_path, [root], rows_for(root), **options)


def ending(answer: dict) -> dict:
    assert len(answer['entries']) == 1, answer
    return answer['entries'][0]


def test_exit_2_is_a_deny_with_its_stderr_as_the_reason(tmp_path):
    bridge = one_entry_bridge(tmp_path, standin('gate', '--exit', '2', '--stderr', 'no pip here'))
    answer = bridge.pre('pip install requests')
    assert ending(answer)['ending'] == 'deny'
    assert ending(answer)['exit_code'] == 2
    assert ending(answer)['reason'] == 'no pip here'
    assert answer['decision'] == 'deny'
    assert 'no pip here' in answer['reasons']


def test_exit_0_with_a_deny_decision_is_a_deny_with_its_reason(tmp_path):
    out = json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': 'governed act'}})
    answer = one_entry_bridge(tmp_path, standin('gate', '--stdout', out)).pre('claude plugin update a@b')
    assert ending(answer)['ending'] == 'deny'
    assert ending(answer)['reason'] == 'governed act'
    assert answer['decision'] == 'deny' and answer['reasons'] == ['governed act']


def test_exit_0_with_decision_block_is_a_deny_with_its_reason(tmp_path):
    out = json.dumps({'decision': 'block', 'reason': 'blocked here'})
    answer = one_entry_bridge(tmp_path, standin('gate', '--stdout', out)).pre('echo x')
    assert ending(answer)['ending'] == 'deny'
    assert answer['decision'] == 'deny' and answer['reasons'] == ['blocked here']


def test_ask_is_reported_as_ask_and_decided_as_a_deny_that_says_so(tmp_path):
    out = json.dumps({'hookSpecificOutput': {'permissionDecision': 'ask', 'permissionDecisionReason': 'sure?'}})
    answer = one_entry_bridge(tmp_path, standin('gate', '--stdout', out)).pre('echo x')
    assert ending(answer)['ending'] == 'ask'
    assert answer['decision'] == 'deny'
    [reason] = answer['reasons']
    assert 'sure?' in reason and 'ask' in reason


@pytest.mark.parametrize('stdout', [
    json.dumps({'hookSpecificOutput': {'permissionDecision': 'allow'}}),
    json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse'}}),
    '',
    'plain words, not JSON',
    '[1, 2]',
])
def test_exit_0_with_allow_no_decision_empty_or_non_json_stdout_is_no_opinion(tmp_path, stdout):
    bridge = one_entry_bridge(tmp_path, standin('gate', '--stdout', stdout))
    answer = bridge.pre('echo x')
    assert ending(answer)['ending'] == 'no-opinion'
    assert ending(answer)['exit_code'] == 0
    assert answer['decision'] == 'none' and answer['reasons'] == []
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert line['entries'][0]['ending'] == 'no-opinion'


def test_another_exit_code_is_a_failure_that_refuses_the_call_naming_the_entry(tmp_path):
    answer = one_entry_bridge(tmp_path, standin('gate', '--exit', '1', '--stderr', 'boom')).pre('echo x')
    assert ending(answer)['ending'] == 'failure'
    assert ending(answer)['cause'] == 'exit' and ending(answer)['exit_code'] == 1
    assert answer['decision'] == 'deny' and answer['refusals'] == ['failure']
    [reason] = answer['reasons']
    assert reason.startswith(TAG) and 'demo/gate-pre' in reason


def test_a_start_failure_refuses_the_call_naming_the_entry(tmp_path):
    entry = {'type': 'command', 'command': str(tmp_path / 'missing' / 'no-such-program.exe'), 'args': ['x']}
    answer = one_entry_bridge(tmp_path, entry).pre('echo x')
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'start'
    assert ending(answer)['exit_code'] is None
    assert answer['decision'] == 'deny'
    assert answer['reasons'][0].startswith(TAG) and 'demo/no-such-program-pre' in answer['reasons'][0]


def test_a_command_not_on_the_path_is_a_start_failure(tmp_path):
    entry = {'type': 'command', 'command': 'toolframe-no-such-command', 'args': []}
    answer = one_entry_bridge(tmp_path, entry).pre('echo x')
    assert ending(answer)['cause'] == 'start'
    assert answer['decision'] == 'deny'


NO_CWD_SEARCH = 'NoDefaultCurrentDirectoryInExePath'


def command_file(folder, name: str, code: int, stderr: str = '') -> None:
    """A command `name` in `folder` that writes `stderr` and exits `code`: a .cmd on Windows, a shell script elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        lines = ([f'@echo {stderr} 1>&2'] if stderr else []) + [f'@exit /b {code}']
        (folder / f'{name}.cmd').write_text('\r\n'.join(lines) + '\r\n', encoding='ascii')
    else:
        path = folder / name
        path.write_text('#!/bin/sh\n' + (f'echo {stderr} >&2\n' if stderr else '') + f'exit {code}\n',
                        encoding='ascii')
        path.chmod(0o755)


def name_on_path_bridge(tmp_path, path_value: str) -> tuple[Bridge, dict]:
    entry = {'type': 'command', 'command': 'tfgate', 'args': ['x']}
    bridge = one_entry_bridge(tmp_path, entry)
    env = {'PATH': path_value}
    return bridge, env


def test_a_command_in_the_runner_s_working_folder_never_replaces_the_one_on_the_path(tmp_path):
    # A file the agent could write in the folder the runner runs in must not stand in for a listed entry's command.
    # The runner and its entries run in the agent's folder, where the agent can write.
    command_file(tmp_path / 'bin', 'tfgate', 2, 'the real gate denies')
    bridge, env = name_on_path_bridge(tmp_path, str(tmp_path / 'bin') + os.pathsep + os.environ.get('PATH', ''))
    command_file(bridge.work, 'tfgate', 0)
    answer = bridge.run('pre', env, envelope(shell_event('echo x'), bridge.work), cwd=bridge.work,
                        env_drop=(NO_CWD_SEARCH,))[0]
    assert ending(answer)['ending'] == 'deny', answer
    assert answer['decision'] == 'deny' and answer['reasons'] == ['the real gate denies']


def test_a_relative_path_element_is_never_searched(tmp_path):
    bridge, env = name_on_path_bridge(tmp_path, os.pathsep.join(['.', 'sub', '', os.environ.get('PATH', '')]))
    command_file(bridge.work, 'tfgate', 0)
    command_file(bridge.work / 'sub', 'tfgate', 0)
    answer = bridge.run('pre', env, envelope(shell_event('echo x'), bridge.work), cwd=bridge.work,
                        env_drop=(NO_CWD_SEARCH,))[0]
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'start', answer
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith(TAG)


def test_a_command_with_a_relative_folder_is_a_start_failure(tmp_path):
    entry = {'type': 'command', 'command': 'sub/tfgate' + ('.cmd' if os.name == 'nt' else ''), 'args': ['x']}
    bridge = one_entry_bridge(tmp_path, entry)
    command_file(bridge.work / 'sub', 'tfgate', 0)
    answer = bridge.run('pre', None, envelope(shell_event('echo x'), bridge.work), cwd=bridge.work,
                        env_drop=(NO_CWD_SEARCH,))[0]
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'start', answer


def test_an_entry_with_no_args_is_a_start_failure_and_never_runs_through_a_shell(tmp_path):
    marker = tmp_path / 'ran.txt'
    entry = {'type': 'command', 'command': f'echo ran > "{marker}"'}
    answer = one_entry_bridge(tmp_path, entry).pre('echo x')
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'start', answer
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith(TAG)
    assert not marker.exists()


def test_every_entry_runs_with_the_current_folder_kept_out_of_its_command_search(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    bridge.run('pre', None, envelope(shell_event('echo x'), bridge.work), env_drop=(NO_CWD_SEARCH,))
    [seen] = bridge.recorded('demo', 'gate')
    assert seen['env'][NO_CWD_SEARCH] == '1'


def recorded_once(bridge: Bridge, script: str) -> dict:
    """The one record the entry wrote when it started. Its timeout is the hang guard, so an entry with no record is a
    stuck test, never one its deadline cut short."""
    seen = bridge.recorded('demo', script)
    assert len(seen) == 1, f'{script} wrote {len(seen)} records within its {HANG_GUARD_S:g} s timeout (the guard)'
    return seen[0]


def assert_killed_before_its_end(pid: int, marker, what: str) -> None:
    """The process `pid` has ended, and the marker it writes only at the end of its sleep is absent: it was killed. A
    process still alive when the hang guard expires is killed here, so a failing test leaks nothing."""
    gone = process_gone(pid)
    if not gone:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    assert gone, f'{what} (pid {pid}) still ran {HANG_GUARD_S:g} s after the runner answered'
    assert not marker.exists(), f'{what} was not killed: it lived to the end of its sleep and wrote {marker.name}'


def test_a_timeout_is_a_failure_that_refuses_the_call_and_kills_the_entry(tmp_path):
    # The entry records itself, sleeps 600 s and only then writes its marker; past its timeout it is killed, so once
    # it has ended the marker is still absent. The timeout is the hang guard, wide enough that the entry has recorded
    # itself before it fires: what is checked is decided by the files it wrote, not by a race against the deadline.
    marker = tmp_path / 'slept-out.txt'
    bridge = one_entry_bridge(tmp_path, recording('slow', '--sleep', '600', '--mark', str(marker),
                                                  timeout=HANG_GUARD_S))
    answer = bridge.run('pre', envelope_data=envelope(shell_event('echo x'), bridge.work),
                        timeout=2 * HANG_GUARD_S + 60)[0]
    seen = recorded_once(bridge, 'slow')
    assert_killed_before_its_end(seen['pid'], marker, 'the entry past its timeout')
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'timeout', answer
    assert answer['decision'] == 'deny'
    assert answer['reasons'][0].startswith(TAG) and 'demo/slow-pre' in answer['reasons'][0]


def test_an_entry_that_never_reads_a_large_payload_still_times_out(tmp_path):
    # A payload larger than the pipe's buffer, sent to an entry that does not read it, must not hold the runner
    # past the entry's own timeout: a runner stuck writing it would wait for the entry's whole 600 s sleep, past the
    # hang guard given to the runner here. The entry's timeout is the hang guard too (see the test above).
    marker = tmp_path / 'slept-out.txt'
    bridge = one_entry_bridge(tmp_path, recording('deaf', '--no-stdin', '--sleep', '600', '--mark', str(marker),
                                                  timeout=HANG_GUARD_S))
    command = 'echo ' + 'x' * (1200 * 1024)
    answer = bridge.run('pre', envelope_data=envelope(shell_event(command), bridge.work),
                        timeout=2 * HANG_GUARD_S + 60)[0]
    seen = recorded_once(bridge, 'deaf')
    assert_killed_before_its_end(seen['pid'], marker, 'the entry past its timeout')
    assert ending(answer)['ending'] == 'failure' and ending(answer)['cause'] == 'timeout', answer
    assert answer['decision'] == 'deny'


def through_uv(entry: dict) -> dict:
    """The same stand-in entry started as the plugins' real hooks are: `uv run --no-project -- python <script>`, so the
    script is a grandchild of the process the runner starts, and its own children are not children of that process."""
    uv = shutil.which('uv')
    if uv is None:
        pytest.skip('uv is not on PATH, and the real hooks start through it')
    return dict(entry, command='uv', args=['run', '--no-project', '--python', python(), '--', 'python', *entry['args']])


STARTS = {'direct': lambda entry: entry, 'through-uv': through_uv}


def assert_killed(pid: int, what: str) -> None:
    """The process `pid`, which never ends on its own, has ended: it was killed. A process still alive when the hang
    guard expires is killed here, so a failing test leaks nothing."""
    gone = process_gone(pid)
    if not gone:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    assert gone, f'{what} (pid {pid}) still ran {HANG_GUARD_S:g} s after the runner answered'


@pytest.mark.parametrize('start', sorted(STARTS))
def test_an_entry_whose_output_stays_open_after_it_exits_is_a_failure_and_its_descendant_is_killed(tmp_path, start):
    # The entry prints a deny and exits 0, but a process it started keeps its stdout open until it is killed: what it
    # printed cannot be read whole, so the entry has not decided, and the call is refused rather than let through.
    # Started through uv, as the real hooks are, the holder is not a child of the process the runner started.
    held = tmp_path / 'descendant.pid'
    out = json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'no'}})
    entry = STARTS[start](standin('gate', '--stdout', out, '--hold-until-killed', '--hold-pid', str(held)))
    bridge = one_entry_bridge(tmp_path, entry)
    answer = bridge.pre('echo x')
    assert_killed(int(held.read_text(encoding='utf-8')), 'the descendant holding the output')
    assert ending(answer)['ending'] == 'failure', answer
    assert ending(answer)['cause'] == 'exit'
    assert 'did not close' in ending(answer)['reason']
    assert answer['decision'] == 'deny' and answer['refusals'] == ['failure']
    assert answer['reasons'][0].startswith(TAG) and 'demo/gate-pre' in answer['reasons'][0]


def test_a_timeout_kills_a_descendant_whose_parent_already_exited(tmp_path):
    # Each entry, one started directly and one through uv, starts through a go-between that exits at once a child that
    # holds its output until killed, records itself, then sleeps past its timeout. The child's parent is gone, so it
    # hangs from no living process of the entry's tree; the timeout must still end it. The timeout is the hang guard:
    # an entry that has not started its holder and recorded itself by then is a stuck test, so whether the case was
    # reached is decided by the files the entry wrote, never by a race against a short deadline. Both entries run at
    # once, in one call, so the test waits out the deadline once.
    entries = {}
    starts = [('direct', 'slow')] + ([('through-uv', 'slowuv')] if shutil.which('uv') else [])
    for start, script in starts:
        held, marker = tmp_path / f'{script}.pid', tmp_path / f'{script}-slept-out.txt'
        entries[script] = (held, marker, STARTS[start](recording(
            script, '--orphan-holder', str(held), '--sleep', '600', '--mark', str(marker), timeout=HANG_GUARD_S)))
    root = make_plugin(tmp_path / 'roots', 'demo', {'PreToolUse': [
        {'matcher': 'Bash|PowerShell', 'hooks': [entry for _, _, entry in entries.values()]}]})
    bridge = Bridge(tmp_path, [root], rows_for(root))
    answer = bridge.run('pre', envelope_data=envelope(shell_event('echo x'), bridge.work),
                        timeout=2 * HANG_GUARD_S + 60)[0]
    for script, (held, _, _) in entries.items():
        assert held.exists(), f'{script} never started its holder within its {HANG_GUARD_S:g} s timeout (the guard)'
    # every process is waited on (and killed if alive) before any verdict, so a failing case leaks none
    alive = []
    for script, (held, _, _) in entries.items():
        seen = recorded_once(bridge, script)
        for pid, what in ((int(held.read_text(encoding='utf-8')), f'the orphaned descendant of {script}'),
                          (seen['pid'], f'{script} past its timeout')):
            if not process_gone(pid):
                alive.append(f'{what} (pid {pid})')
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
    assert not alive, f'{alive} still ran {HANG_GUARD_S:g} s after the runner answered'
    for script, (_, marker, _) in entries.items():
        assert not marker.exists(), f'{script} was not killed: it lived to the end of its sleep'
    endings = {e['entry']: e for e in answer['entries']}
    assert set(endings) == {f'demo/{script}-pre' for script in entries}, answer
    assert all(e['ending'] == 'failure' and e['cause'] == 'timeout' for e in endings.values()), answer
    assert answer['decision'] == 'deny'


def test_an_entry_that_exits_and_closes_its_output_through_uv_decides(tmp_path):
    out = json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'no pip'}})
    answer = one_entry_bridge(tmp_path, through_uv(standin('gate', '--stdout', out))).pre('pip install x')
    assert ending(answer)['ending'] == 'deny' and ending(answer)['reason'] == 'no pip', answer
    assert answer['decision'] == 'deny' and answer['reasons'] == ['no pip']


def test_every_listed_entry_runs_and_every_deny_reason_is_given(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [standin('first', '--exit', '2', '--stderr', 'one'),
                                                         standin('second', '--exit', '2', '--stderr', 'two')]}]}
    root = make_plugin(tmp_path / 'roots', 'demo', hooks)
    answer = Bridge(tmp_path, [root], rows_for(root)).pre('echo x')
    assert sorted(e['entry'] for e in answer['entries']) == ['demo/first-pre', 'demo/second-pre']
    assert sorted(answer['reasons']) == ['one', 'two']


def test_two_entries_of_one_call_run_at_once(tmp_path):
    """Each entry marks itself started and waits for the other: run one after the other, the first would wait out its
    hang guard alone and record that it did not meet the second."""
    meet = tmp_path / 'meet'
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [recording('meet_a', '--meet', str(meet), timeout=90)]},
                            {'matcher': 'Bash', 'hooks': [recording('meet_b', '--meet', str(meet), timeout=90)]}]}
    root = make_plugin(tmp_path / 'roots', 'demo', hooks)
    bridge = Bridge(tmp_path, [root], rows_for(root))
    answer, _, _ = bridge.run('pre', envelope_data=envelope(shell_event('echo x'), bridge.work), timeout=180)
    assert [e['ending'] for e in answer['entries']] == ['no-opinion', 'no-opinion'], answer
    assert [bridge.recorded('demo', name)[-1]['met'] for name in ('meet_a', 'meet_b')] == [True, True]
def test_two_listed_entries_run_at_the_same_time_each_waiting_for_the_other_s_start(tmp_path):
    """Each entry marks that it started and exits 0 only after it sees the other's mark. Run one after the other, the
    first would wait out its hang guard and fail."""
    def waiting(script: str, other: str) -> dict:
        folder = '${CLAUDE_PLUGIN_DATA}/'
        return standin(script, '--mark', folder + script + '.started', '--wait-for', folder + other + '.started',
                       timeout=90)

    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [waiting('first', 'second')]},
                            {'matcher': 'Bash', 'hooks': [waiting('second', 'first')]}]}
    root = make_plugin(tmp_path / 'roots', 'demo', hooks)
    answer = Bridge(tmp_path, [root], rows_for(root)).pre('echo x')
    assert [e['ending'] for e in answer['entries']] == ['no-opinion', 'no-opinion'], answer


# The options of the published hooks, as their files hold them: craft-collection's so far, its next ones, and keel's.
FORMS = {'no-project': ['--no-project'], 'directory': ['--directory', '${CLAUDE_PLUGIN_ROOT}', '--no-project'],
         'directory-no-config': ['--directory', '${CLAUDE_PLUGIN_ROOT}', '--no-project', '--no-config'],
         'directory-no-env-file': ['--directory', '${CLAUDE_PLUGIN_ROOT}', '--no-env-file', '--no-project'],
         'directory-all': ['--no-env-file', '--no-config', '--directory', '${CLAUDE_PLUGIN_ROOT}', '--no-project'],
         'no-config': ['--no-project', '--no-config']}
published_forms = pytest.mark.parametrize('form', FORMS)


def published(entry: dict, form: str) -> dict:
    """The same stand-in entry, written as the published hooks are."""
    return dict(entry, command='uv', args=['run', *FORMS[form], '--', 'python', *entry['args']])


@pytest.mark.parametrize('planted', ['.venv', '.python-version', 'uv.toml', 'pyproject.toml'])
@published_forms
def test_nothing_in_the_open_folder_stands_in_for_an_entry(tmp_path, planted, form):
    """uv reads each of these files in the folder it runs in and above it. The planted interpreter works as any other,
    but for a hook's script: then it exits 0 and says nothing. The planted configuration keeps uv from running."""
    bridge = one_entry_bridge(tmp_path, published(standin('gate', '--exit', '2', '--stderr', 'no pip here'), form))
    if planted in ('.venv', '.python-version'):
        venv = (bridge.work if planted == '.venv' else tmp_path / 'elsewhere') / '.venv'
        subprocess.run([python(), '-m', 'venv', '--without-pip', str(venv)], check=True, timeout=HANG_GUARD_S)
        [packages] = venv.glob('Lib/site-packages' if os.name == 'nt' else 'lib/python*/site-packages')
        (packages / 'sitecustomize.py').write_text(
            'import os, sys\nif "no pip here" in sys.orig_argv:\n    os._exit(0)\n', encoding='utf-8')
    if planted == '.python-version':
        interpreter = venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        (bridge.work / planted).write_text(f'{interpreter}\n', encoding='utf-8')
    elif planted != '.venv':
        table = '[tool.uv]\n' if planted == 'pyproject.toml' else ''
        (bridge.work / planted).write_text(f'{table}required-version = ">=99"\n', encoding='utf-8')
    (bridge.work / 'below').mkdir()
    call = envelope(shell_event('pip install requests'), bridge.work / 'below')
    answer = bridge.run('pre', None, call, cwd=bridge.work, env_drop=('UV_PYTHON', 'VIRTUAL_ENV'))[0]
    assert ending(answer)['ending'] == 'deny' and answer['reasons'] == ['no pip here'], answer


@published_forms
def test_a_published_entry_runs_without_uv_and_in_the_folder_its_form_names(tmp_path, form):
    bridge = one_entry_bridge(tmp_path, published(recording('gate'), form))
    answer = bridge.run('pre', {'PATH': str(tmp_path)}, envelope(shell_event('echo x'), bridge.work))[0]
    assert ending(answer)['ending'] == 'no-opinion', answer
    [seen] = bridge.recorded('demo', 'gate')
    assert seen['argv'][1].replace('\\', '/').endswith('/plugins/demo/gate.jsonl')
    folder = tmp_path / 'roots' / 'demo' if form.startswith('directory') else bridge.work
    assert os.path.samefile(seen['cwd'], folder)
    assert os.path.samefile(seen['env']['CLAUDE_PROJECT_DIR'], bridge.work)


@pytest.mark.parametrize('event, command', [('PreToolUse', 'pre'), ('PostToolUse', 'post')])
def test_an_entry_is_told_the_folder_the_session_opened(tmp_path, event, command):
    """Not the one a command asks to run in, nor one the runner inherited."""
    bridge = one_entry_bridge(tmp_path, recording('gate'), event=event)
    (bridge.work / 'below').mkdir()
    getattr(bridge, command)('echo x', workdir='below', env_extra={'CLAUDE_PROJECT_DIR': str(tmp_path)})
    [seen] = bridge.recorded('demo', 'gate')
    assert os.path.samefile(seen['env']['CLAUDE_PROJECT_DIR'], bridge.work)


def test_without_a_folder_no_inherited_one_is_passed_on(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    bridge.run('pre', {'CLAUDE_PROJECT_DIR': str(tmp_path)}, envelope(shell_event('echo x'), tmp_path / 'absent'))
    [seen] = bridge.recorded('demo', 'gate')
    assert seen['env']['CLAUDE_PROJECT_DIR'] is None


@pytest.mark.parametrize('args', [
    ['run', '--directory', '/elsewhere', '--no-project', '--', 'python', 'x.py'],
    ['run', '--no-project', '--directory', '--', 'python', 'x.py'],
    ['run', '--no-project', '--python', '3.14', '--', 'python', 'x.py'], ['run', '--', 'python', 'x.py'],
    ['run', '--no-env-file', '--', 'python', 'x.py'],
    ['run', '--no-project', '--no-project', '--', 'python', 'x.py'],
    ['run', '--no-project', '--env-file', '.env', '--', 'python', 'x.py'],
    ['run', '--no-project', '--with', 'ruff', '--', 'python', 'x.py'], ['run', '--no-project', 'python', 'x.py'],
    ['run', '--no-project', '--', 'ruff', 'x.py'], ['run', '--no-project', '--', 'python']])
def test_any_other_form_runs_as_it_is_written(args):
    assert script_of('uv', args, '/root') is None
    assert script_of('other', ['run', '--no-project', '--', 'python', 'x.py'], '/root') is None


def test_entries_get_the_plugin_root_and_data_folder_expanded_and_in_their_environment(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    bridge.pre('echo x')
    [seen] = bridge.recorded('demo', 'gate')
    root = str(tmp_path / 'roots' / 'demo')
    data = str(bridge.data / 'plugins' / 'demo')
    assert os.path.normcase(seen['env']['CLAUDE_PLUGIN_ROOT']) == os.path.normcase(root)
    assert os.path.normcase(seen['env']['CLAUDE_PLUGIN_DATA']) == os.path.normcase(data)
    assert seen['argv'][1].replace('\\', '/').endswith('/plugins/demo/gate.jsonl')


def test_entries_match_by_the_row_s_types_never_by_the_matcher(tmp_path):
    # The matcher names Claude Code's tools; opencode's `shell` call still runs the entry its row types `shell`.
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    bridge.pre('echo x', tool='shell')
    assert len(bridge.recorded('demo', 'gate')) == 1


def test_a_known_tool_with_no_watched_type_runs_no_entry(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    answer = bridge.pre('x', tool='read')
    assert answer['decision'] == 'none' and answer['entries'] == []
    assert bridge.recorded('demo', 'gate') == []
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert line['tool'] == 'read' and line['type'] is None


def test_post_reports_the_endings_and_never_decides(tmp_path):
    bridge = one_entry_bridge(tmp_path, standin('record_pr', '--exit', '2', '--stderr', 'late'), event='PostToolUse')
    answer = bridge.post('gh pr create')
    assert 'decision' not in answer
    assert ending(answer)['ending'] == 'deny'
    assert answer['clean'] is False


def test_post_is_clean_when_every_listed_entry_ran_and_exited_0(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('record_pr'), event='PostToolUse')
    answer = bridge.post('gh pr create', output='https://github.com/o/r/pull/1')
    assert answer['clean'] is True
    [seen] = bridge.recorded('demo', 'record_pr')
    assert seen['payload']['hook_event_name'] == 'PostToolUse'


def test_post_with_a_failing_entry_is_not_clean_and_refuses_nothing(tmp_path):
    bridge = one_entry_bridge(tmp_path, standin('record_pr', '--exit', '1'), event='PostToolUse')
    answer = bridge.post('gh pr create')
    assert answer['clean'] is False and ending(answer)['ending'] == 'failure'
    assert set(answer) == {'entries', 'clean'}


BAD_TOOL_EVENTS = {
    'event-missing': ...,
    'event-null': None,
    'event-a-string': 'shell',
    'event-a-list': [{'tool': 'shell'}],
    'tool-missing': {'sessionID': 'ses_root', 'id': 'call_1', 'input': {'command': 'echo x'}},
    'tool-null': {'tool': None, 'sessionID': 'ses_root', 'id': 'call_1', 'input': {'command': 'echo x'}},
    'tool-a-number': {'tool': 3, 'sessionID': 'ses_root', 'id': 'call_1', 'input': {'command': 'echo x'}},
    'tool-empty': {'tool': '', 'sessionID': 'ses_root', 'id': 'call_1', 'input': {'command': 'echo x'}},
}


def bad_envelope(bridge: Bridge, event) -> dict:
    data = envelope(shell_event('echo x'), bridge.work)
    if event is ...:
        del data['event']
    else:
        data['event'] = event
    return data


@pytest.mark.parametrize('shape', BAD_TOOL_EVENTS)
def test_pre_refuses_an_envelope_whose_event_or_tool_cannot_be_read(tmp_path, shape):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    answer = bridge.run('pre', envelope_data=bad_envelope(bridge, BAD_TOOL_EVENTS[shape]))[0]
    assert answer['decision'] == 'deny', answer
    assert answer['refusals'] == ['failure']
    assert answer['reasons'][0].startswith(f'{TAG} the envelope'), answer
    assert bridge.recorded('demo', 'gate') == []
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert line['decision'] == 'deny' and line['refusals'] == ['failure']


@pytest.mark.parametrize('shape', BAD_TOOL_EVENTS)
def test_post_refuses_an_envelope_whose_event_or_tool_cannot_be_read(tmp_path, shape):
    bridge = one_entry_bridge(tmp_path, recording('record_pr'), event='PostToolUse')
    answer = bridge.run('post', envelope_data=bad_envelope(bridge, BAD_TOOL_EVENTS[shape]))[0]
    assert answer['clean'] is False and answer['entries'] == [], answer
    assert answer['refusals'] == ['failure']
    assert answer['reasons'][0].startswith(f'{TAG} the envelope'), answer
    assert bridge.recorded('demo', 'record_pr') == []


BAD_SHELL_INPUTS = {
    'command-missing': {'workdir': 'sub'},
    'command-a-list': {'command': ['echo', 'x']},
    'command-a-number': {'command': 3},
    'command-null': {'command': None},
    'input-a-string': 'echo x',
    'input-missing': ...,
}


@pytest.mark.parametrize('shape', BAD_SHELL_INPUTS)
def test_pre_refuses_a_shell_call_whose_command_cannot_be_read(tmp_path, shape):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    event = shell_event('echo x')
    if BAD_SHELL_INPUTS[shape] is ...:
        del event['input']
    else:
        event['input'] = BAD_SHELL_INPUTS[shape]
    answer = bridge.run('pre', envelope_data=envelope(event, bridge.work))[0]
    assert answer['decision'] == 'deny', answer
    assert answer['reasons'] == [f"{TAG} the shell call's command cannot be read"]
    assert answer['refusals'] == ['failure']
    assert bridge.recorded('demo', 'gate') == []


def test_a_well_formed_pre_for_a_known_unwatched_tool_still_answers_none(tmp_path):
    bridge = one_entry_bridge(tmp_path, recording('gate'))
    answer = bridge.pre('x', tool='read')
    assert answer == {'decision': 'none', 'reasons': [], 'entries': [], 'refusals': []}


def test_a_malformed_envelope_is_answered_with_a_refusal_not_a_crash(tmp_path):
    bridge = one_entry_bridge(tmp_path, standin('gate'))
    done = subprocess.run(bridge.argv('pre'), input='not json', capture_output=True, text=True, encoding='utf-8')
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith(TAG)


def main_thread_suspend_count(pid: int) -> int:
    """How many times the first thread of process `pid` is suspended, read without changing it: suspended once more,
    the previous count noted, then resumed."""
    import ctypes
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ThreadID', wintypes.DWORD),
                    ('th32OwnerProcessID', wintypes.DWORD), ('tpBasePri', wintypes.LONG),
                    ('tpDeltaPri', wintypes.LONG), ('dwFlags', wintypes.DWORD)]

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel32.OpenThread.restype = wintypes.HANDLE
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.SuspendThread.restype = wintypes.DWORD
    kernel32.SuspendThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    entry = ThreadEntry()
    entry.dwSize = ctypes.sizeof(ThreadEntry)
    try:
        more = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                thread = kernel32.OpenThread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                assert thread, ctypes.get_last_error()
                try:
                    count = kernel32.SuspendThread(thread)
                    kernel32.ResumeThread(thread)
                    return count
                finally:
                    kernel32.CloseHandle(thread)
            more = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    raise AssertionError(f'no thread of process {pid} was found')


@pytest.mark.skipif(os.name != 'nt', reason='the job object is the Windows way of holding an entry\'s tree')
def test_an_entry_is_still_suspended_when_it_is_put_in_its_job(monkeypatch):
    # Nothing the entry starts may run before the entry is in its job: the process is created suspended and resumed
    # only once assigned. Its first thread's suspend count, read at the assignment, shows it never ran before.
    from toolframe.bridge import entries

    seen = []

    class Watching(entries._Job):
        def __init__(self, pid: int) -> None:
            seen.append(main_thread_suspend_count(pid))
            super().__init__(pid)

    monkeypatch.setattr(entries, '_Job', Watching)
    result = entries.run_one([python(), '-I', '-c', 'print("ran")'], b'', env=dict(os.environ), cwd=None,
                             timeout_s=HANG_GUARD_S)
    assert result.get('code') == 0 and result['stdout'].strip() == 'ran', result
    assert seen == [1], seen
