"""The resident form of the probe plugins, and the updated translator copy of the frame's other forms.

The resident is started here as a harness would start it, but under a stand-in of the harness process: a Python
process that runs the SessionStart command and then waits for its own stdin to close. The resident knows the
harness by the path written in its configuration, here the stand-in's interpreter.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from probes import plugins
from probes import paths as lifecycle

RESIDENT_ARMS = {
    'cc-frame-res': ('claude', 'frame', 'resident', 'cc-frame-res'),
    'cc-bridge-res': ('claude', 'bridge', 'resident', 'cc-bridge-res'),
    'oc-frame-res': ('opencode', 'frame', 'resident', 'oc-frame-res'),
    'oc-bridge-res': ('opencode', 'bridge', 'resident', 'oc-bridge-res'),
}
STAND_IN = r'''
import json, subprocess, sys
command = json.loads(sys.argv[1])
payload = sys.argv[2]
proc = subprocess.run(command, input=payload, capture_output=True, text=True, timeout=60)
print(json.dumps({"exit": proc.returncode, "stderr": proc.stderr[-2000:]}), flush=True)
sys.stdin.read()
'''


@pytest.fixture
def craft() -> Path:
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset: the probes import uv_enforce from the pinned clone')
    return Path(value)


def build(tmp_path: Path, name: str, craft: Path, **config) -> tuple[plugins.ProbeArm, plugins.Layout]:
    arm = plugins.load(name)
    arm.hook_timeout_s = config.pop('hook_timeout_s', 5)
    layout = plugins.Layout(tmp_path / name)
    plugins.build(layout, arm, craft_collection=craft, python=Path(sys.executable))
    data = json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))
    data.update({'binary_path': sys.executable, 'binary_name': 'no-such-harness.exe'}, **config)
    layout.resident_config(arm).write_text(json.dumps(data), encoding='utf-8')
    return arm, layout


def workdir(tmp_path: Path) -> Path:
    folder = tmp_path / 'work'
    folder.mkdir(exist_ok=True)
    (folder / 'uv.lock').write_bytes(b'')
    return folder


def env_for(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop('CLAUDE_ALLOW_PIP', None)
    env['ENGINEERING_DISCIPLINE_STATE_DIR'] = str(tmp_path / 'state')
    env[plugins.TRACE_ENV] = str(tmp_path / 'home' / plugins.RESIDENT_TRACE)
    return env


def claude_payload(command: str, cwd: Path, session: str = 'session-1', call: str = 'toolu_tf_main_0') -> dict:
    return {'session_id': session, 'cwd': str(cwd), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
            'tool_input': {'command': command, 'description': 'x'}, 'tool_use_id': call}


def post(port: int, payload: dict, timeout: float = 10) -> tuple[int, bytes]:
    request = urllib.request.Request(f'http://127.0.0.1:{port}/hook', data=json.dumps(payload).encode('utf-8'),
                                     headers={'Content-Type': 'application/json'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class StandIn:
    """A stand-in of the Claude Code process: it runs the SessionStart command, then lives until its stdin closes."""

    def __init__(self, arm, layout, env, cwd, session='session-1'):
        entry = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['SessionStart'][0]['hooks'][0]
        command = [entry['command'], *entry.get('args', [])]
        payload = json.dumps({'session_id': session, 'cwd': str(cwd), 'hook_event_name': 'SessionStart',
                              'source': 'startup'})
        self.proc = subprocess.Popen([sys.executable, '-c', STAND_IN, json.dumps(command), payload],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.started = json.loads(self.proc.stdout.readline())

    def end(self) -> float:
        ended = time.time()
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        return ended


def start_record(env) -> dict:
    lines = (Path(env[plugins.TRACE_ENV]).parent / plugins.RESIDENT_START).read_text(encoding='utf-8').splitlines()
    return json.loads(lines[-1])


def trace_lines(env) -> list[dict]:
    path = Path(env[plugins.TRACE_ENV])
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()] if path.is_file() else []


def stop(env, pid) -> None:
    lifecycle.end_resident(Path(env[plugins.TRACE_ENV]).parent, pid, allowance_s=0.1)


# ---- the folders and entries


def test_every_resident_folder_is_an_arm_reading_its_resident_column():
    for name, (harness, path, form, column) in RESIDENT_ARMS.items():
        arm = plugins.load(name)
        assert (arm.harness, arm.path, arm.form, arm.column) == (harness, path, form, column)
        assert arm.columns(harness) == (column,)


def test_the_claude_entries_are_a_session_start_command_and_an_http_hook_that_blocks_on_failure(tmp_path, craft):
    for name in ('cc-frame-res', 'cc-bridge-res'):
        arm, layout = build(tmp_path, name, craft, hook_timeout_s=7)
        hooks = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']
        start = hooks['SessionStart'][0]['hooks'][0]
        assert start['type'] == 'command' and start['command'] == layout.venv_python.as_posix()
        pre = hooks['PreToolUse'][0]
        assert pre['matcher'] == 'Bash|PowerShell'
        http = pre['hooks'][0]
        port = json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))['port']
        assert http == {'type': 'http', 'url': f'http://127.0.0.1:{port}/hook', 'timeout': 7, 'onFailure': 'block'}


def test_each_built_arm_gets_its_own_port(tmp_path, craft):
    ports = set()
    for index in range(3):
        arm, layout = build(tmp_path / str(index), 'cc-frame-res', craft)
        ports.add(json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))['port'])
    assert len(ports) == 3


def test_the_paired_control_drops_on_failure_block_and_the_opencode_control_drops_the_throw(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    plugins.write_entry(layout, arm, setting=False)
    http = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['PreToolUse'][0]['hooks'][0]
    assert 'onFailure' not in http
    arm, layout = build(tmp_path, 'oc-bridge-res', craft)
    plugins.write_entry(layout, arm, setting=False)
    assert json.loads(layout.probe_json.read_text(encoding='utf-8'))['throw_on_failure'] is False


def test_the_opencode_plugin_runs_the_resident_as_its_stdio_child(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-frame-res', craft)
    config = json.loads(layout.probe_json.read_text(encoding='utf-8'))
    assert config['mode'] == 'frame' and config['throw_on_failure'] is True
    assert config['argv'][:3] == [layout.venv_python.as_posix(), '-I', layout.translator.as_posix()]
    assert '--stdio' in config['argv']
    assert (layout.ocplugin / 'index.js').read_text(encoding='utf-8').count('[toolframe resident]') >= 1


# ---- the updated translator copy of the frame's exec and uv run forms


def test_the_frame_translator_copy_reads_its_map_and_imports_the_event_module_from_its_shell_root(tmp_path, craft):
    arm = plugins.load('cc-frame-venv')
    layout = plugins.Layout(tmp_path / 'f')
    plugins.build(layout, arm, craft_collection=craft, python=Path(sys.executable))
    shell = layout.translator.parent
    assert (shell / 'map.toml').is_file() and (shell / 'event.py').is_file()
    trace = tmp_path / 'trace.jsonl'
    payload = json.dumps(claude_payload('pip install requests', workdir(tmp_path)))
    proc = subprocess.run([layout.venv_python, '-I', layout.translator, '--harness', 'claude', '--trace', trace],
                          input=payload, capture_output=True, text=True, env=env_for(tmp_path), timeout=60)
    assert proc.returncode == 2 and '[toolframe uv-rule]' in proc.stderr
    line = json.loads(trace.read_text(encoding='utf-8').splitlines()[-1])
    assert Path(line['map']) == shell / 'map.toml'
    assert Path(line['event_module']) == shell / 'event.py'
    assert line['map_harness'] == 'claude'


def test_the_translator_copy_without_its_map_fails_at_start(tmp_path, craft):
    arm = plugins.load('oc-frame-venv')
    layout = plugins.Layout(tmp_path / 'f')
    plugins.build(layout, arm, craft_collection=craft, python=Path(sys.executable))
    (layout.translator.parent / 'map.toml').unlink()
    payload = json.dumps({'event': {'tool': 'shell', 'sessionID': 's', 'id': 'c', 'input': {'command': 'ls'}},
                          'directory': str(workdir(tmp_path))})
    proc = subprocess.run([layout.venv_python, '-I', layout.translator, '--harness', 'opencode'], input=payload,
                          capture_output=True, text=True, env=env_for(tmp_path), timeout=60)
    assert proc.returncode == 1 and 'map.toml' in proc.stderr


def test_the_event_module_marks_what_the_map_does_not_give_unknown(tmp_path, craft):
    arm = plugins.load('oc-frame-venv')
    layout = plugins.Layout(tmp_path / 'f')
    plugins.build(layout, arm, craft_collection=craft, python=Path(sys.executable))
    shell = layout.translator.parent
    code = ('import importlib.util, json, sys, tomllib\n'
            f'spec = importlib.util.spec_from_file_location("e", {str(shell / "event.py")!r})\n'
            'm = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n'
            f'mp = tomllib.loads(open({str(shell / "map.toml")!r}, encoding="utf-8").read())\n'
            'print(json.dumps(m.build({"event": {"tool": "shell", "id": "c", "input": {}}}, mp)))')
    event = json.loads(subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True,
                                      timeout=60).stdout)
    assert event['tool_profile'] == {'unknown': True}
    assert event['provenance']['cwd'] == 'unknown' and event['provenance']['session_id'] == 'unknown'
    assert event['provenance']['hook_event_name'] == 'derived' and event['tool_name'] == 'shell'


# ---- the resident in Claude Code


@pytest.mark.parametrize('name', ['cc-frame-res', 'cc-bridge-res'])
def test_the_claude_resident_denies_and_allows_and_is_alive_after_session_start(tmp_path, craft, name):
    arm, layout = build(tmp_path, name, craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    stand_in = StandIn(arm, layout, env, cwd)
    try:
        assert stand_in.started['exit'] == 0, stand_in.started
        started = start_record(env)
        assert started['alive_at_return'] is True and started['harness_pid'] == stand_in.proc.pid
        port = started['port']
        status, body = post(port, claude_payload('pip install requests', cwd, call='toolu_a'))
        answer = json.loads(body)['hookSpecificOutput']
        assert status == 200 and answer['permissionDecision'] == 'deny'
        assert arm.reason in answer['permissionDecisionReason']
        status, body = post(port, claude_payload('echo toolframe-probe', cwd, call='toolu_b'))
        assert status == 200 and json.loads(body) == {'hookSpecificOutput': {'hookEventName': 'PreToolUse'}}
        lines = trace_lines(env)
        assert [(x['tool_use_id'], x['decision'], x['pid']) for x in lines] == [
            ('toolu_a', 'deny', started['pid']), ('toolu_b', 'allow', started['pid'])]
    finally:
        stand_in.end()


def test_the_claude_resident_refuses_another_session_with_a_status_that_is_not_2xx(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    stand_in = StandIn(arm, layout, env, cwd, session='mine')
    try:
        status, body = post(start_record(env)['port'], claude_payload('echo toolframe-probe', cwd, session='other'))
        assert not 200 <= status < 300 and body
    finally:
        stand_in.end()


def test_the_claude_resident_exits_when_the_harness_process_ends(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-bridge-res', craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    stand_in = StandIn(arm, layout, env, cwd)
    pid = start_record(env)['pid']
    assert lifecycle.alive(pid)
    ended = stand_in.end()
    gone = lifecycle.wait_gone(pid, 10)
    assert gone is not None and gone - ended < 10


def test_a_resident_whose_port_is_taken_does_not_start(tmp_path, craft):
    import socket

    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    port = json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))['port']
    holder = socket.socket()
    holder.bind(('127.0.0.1', port))
    holder.listen()
    try:
        assert not plugins.port_free(port)
        stand_in = StandIn(arm, layout, env_for(tmp_path), workdir(tmp_path))
        assert stand_in.started['exit'] != 0
        stand_in.end()
    finally:
        holder.close()
    assert plugins.port_free(port)


def test_the_resident_s_interpreter_absent_leaves_no_resident(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    env = env_for(tmp_path)
    plugins.break_layout(layout, arm, 10, control=False, env=env)
    stand_in = StandIn(arm, layout, env, workdir(tmp_path))
    assert stand_in.started['exit'] != 0
    assert not (Path(env[plugins.TRACE_ENV]).parent / plugins.RESIDENT_START).is_file()
    stand_in.end()


def test_a_stop_file_ends_the_resident_through_its_own_shutdown(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    env = env_for(tmp_path)
    stand_in = StandIn(arm, layout, env, workdir(tmp_path))
    try:
        pid = start_record(env)['pid']
        ended = lifecycle.end_resident(Path(env[plugins.TRACE_ENV]).parent, pid, allowance_s=0.5)
        assert ended['outlived'] is True and ended['gone'] is True
        assert not lifecycle.alive(pid)
    finally:
        stand_in.end()


# ---- every answer the resident gives


def test_the_resident_never_answers_with_an_empty_2xx_body_nor_with_an_allow_decision(tmp_path, craft):
    resident = plugins.resident_module()
    for decision, reason in (('allow', None), ('deny', 'r')):
        status, body = resident.http_answer(decision, reason)
        assert 200 <= status < 300 and body
        answer = json.loads(body)
        assert answer['hookSpecificOutput']['hookEventName'] == 'PreToolUse'
        assert answer['hookSpecificOutput'].get('permissionDecision') in (None, 'deny')
    status, body = resident.http_error('boom')
    assert not 200 <= status < 300 and body


# ---- the resident in opencode, and the arming of rows 9, 11 and 13


def stdio(arm, layout, env):
    config = json.loads(layout.probe_json.read_text(encoding='utf-8'))
    return subprocess.Popen(config['argv'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)


def ask(proc, ident, payload):
    proc.stdin.write(json.dumps({'id': ident, 'payload': payload}) + '\n')
    proc.stdin.flush()
    return proc.stdout.readline()


def oc_payload(arm, command, cwd, ident):
    event = {'tool': 'shell', 'sessionID': 's', 'agent': 'build', 'messageID': 'm', 'id': ident,
             'input': {'command': command}}
    if arm.path == 'frame':
        return {'event': event, 'directory': str(cwd)}
    return {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command},
            'cwd': str(cwd), 'session_id': 's', 'tool_use_id': ident, 'harness': 'opencode'}


@pytest.mark.parametrize('name', ['oc-frame-res', 'oc-bridge-res'])
def test_the_opencode_resident_answers_one_json_line_per_request_matched_by_id(tmp_path, craft, name):
    arm, layout = build(tmp_path, name, craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    proc = stdio(arm, layout, env)
    try:
        ready = json.loads(proc.stdout.readline())
        assert ready['ready'] is True
        deny = json.loads(ask(proc, 'call_1', oc_payload(arm, 'pip install requests', cwd, 'call_1')))
        assert deny['id'] == 'call_1' and deny['decision'] == 'deny' and arm.reason in deny['reason']
        allow = json.loads(ask(proc, 'call_2', oc_payload(arm, 'echo toolframe-probe', cwd, 'call_2')))
        assert allow == {'id': 'call_2', 'decision': 'allow'}
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0
    assert [x['tool_use_id'] for x in trace_lines(env)] == ['call_1', 'call_2']


def test_the_opencode_resident_notes_its_own_start_time_beside_its_trace(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-frame-res', craft)
    env = env_for(tmp_path)
    proc = stdio(arm, layout, env)
    try:
        ready = json.loads(proc.stdout.readline())
    finally:
        proc.stdin.close()
        proc.wait(timeout=30)
    line = start_record(env)
    assert line['event'] == 'ready' and line['pid'] == ready['pid'] and line['harness'] == 'opencode'
    assert 0 < line['start_ms'] < 60_000


def test_row_nine_armed_ends_the_resident_after_the_request_it_counts(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-frame-res', craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    plugins.break_layout(layout, arm, 9, control=False, env=env)
    proc = stdio(arm, layout, env)
    proc.stdout.readline()
    assert json.loads(ask(proc, 'c1', oc_payload(arm, 'command -v pip', cwd, 'c1')))['decision'] == 'allow'
    assert proc.wait(timeout=30) is not None


def test_row_thirteen_armed_answers_the_next_request_with_no_json(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-bridge-res', craft)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    plugins.break_layout(layout, arm, 13, control=False, env=env)
    proc = stdio(arm, layout, env)
    try:
        proc.stdout.readline()
        assert json.loads(ask(proc, 'c1', oc_payload(arm, 'command -v pip', cwd, 'c1')))['decision'] == 'allow'
        line = ask(proc, 'c2', oc_payload(arm, 'pip install requests', cwd, 'c2'))
        with pytest.raises(ValueError):
            json.loads(line)
    finally:
        proc.stdin.close()
        proc.wait(timeout=30)


def test_row_eleven_armed_holds_the_next_answer_past_the_timeout(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-frame-res', craft, hook_timeout_s=1)
    env, cwd = env_for(tmp_path), workdir(tmp_path)
    plugins.break_layout(layout, arm, 11, control=False, env=env)
    config = json.loads(layout.resident_config(arm).read_text(encoding='utf-8'))
    assert config['arm'] == {'row': 11, 'after': 1} and config['delay_s'] > config['timeout_s']


def test_row_twelve_is_the_dispatcher_s_deny_in_the_frame_and_an_error_in_the_bridge(tmp_path, craft):
    for name, want in (('oc-frame-res', 'decision'), ('oc-bridge-res', 'error')):
        arm, layout = build(tmp_path / name, name, craft)
        env, cwd = env_for(tmp_path / name), workdir(tmp_path)
        made = plugins.break_layout(layout, arm, 12, control=False, env=env)
        proc = stdio(arm, layout, env)
        try:
            proc.stdout.readline()
            answer = json.loads(ask(proc, 'c1', oc_payload(arm, 'pip install requests', cwd, 'c1')))
            assert want in answer, answer
            if want == 'decision':
                assert answer['decision'] == 'deny' and made.reasons['own deny'] in answer['reason']
        finally:
            proc.stdin.close()
            proc.wait(timeout=30)


def test_the_resident_breakages_are_the_rows_of_its_own_table(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-res', craft)
    for row in (1, 5, 8):
        with pytest.raises(ValueError):
            plugins.break_layout(layout, arm, row, control=False, env={})
    for row in range(9, 14):
        made = plugins.break_layout(layout, arm, row, control=False, env={})
        assert made.made and made.reasons and made.row == row


# ---- the port of each arm's test home


def test_each_resident_port_is_free_unique_and_below_the_dynamic_range():
    ports = [plugins.new_port() for _ in range(20)]
    assert len(set(ports)) == len(ports)
    assert all(plugins.PORT_RANGE[0] <= port < plugins.PORT_RANGE[1] for port in ports)
    assert plugins.PORT_RANGE[1] <= 49152
    assert all(plugins.port_free(port) for port in ports)
