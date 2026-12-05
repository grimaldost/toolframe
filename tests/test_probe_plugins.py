"""The probe plugins: their folders, the layout each builds, its entry in each execution form, and the rule's own
process run as the harness would run it, unbroken and with each breakage."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from probes import plugins
from probes.homes import sessions

ARMS = {
    'cc-frame-venv': ('claude', 'frame', 'venv-exec', 'cc-frame-venv'),
    'cc-bridge-venv': ('claude', 'bridge', 'venv-exec', 'cc-bridge-venv'),
    'cc-frame-uv': ('claude', 'frame', 'uv-run', 'cc-uv-run'),
    'cc-bridge-uv': ('claude', 'bridge', 'uv-run', 'cc-uv-run'),
    'oc-frame-venv': ('opencode', 'frame', 'venv-exec', 'oc-frame'),
    'oc-frame-uv': ('opencode', 'frame', 'uv-run', 'oc-frame'),
    'oc-bridge-venv': ('opencode', 'bridge', 'venv-exec', 'oc-bridge'),
    'oc-bridge-uv': ('opencode', 'bridge', 'uv-run', 'oc-bridge'),
    'cc-shell-bash': ('claude', 'frame', 'shell-git-bash', None),
    'cc-shell-powershell': ('claude', 'frame', 'shell-powershell', None),
    'cc-frame-res': ('claude', 'frame', 'resident', 'cc-frame-res'),
    'cc-bridge-res': ('claude', 'bridge', 'resident', 'cc-bridge-res'),
    'oc-frame-res': ('opencode', 'frame', 'resident', 'oc-frame-res'),
    'oc-bridge-res': ('opencode', 'bridge', 'resident', 'oc-bridge-res'),
}


@pytest.fixture
def craft() -> Path:
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset: the probes import uv_enforce from the pinned clone')
    return Path(value)


def build(tmp_path: Path, name: str, craft: Path) -> tuple[plugins.ProbeArm, plugins.Layout]:
    arm = plugins.load(name)
    layout = plugins.Layout(tmp_path / name)
    plugins.build(layout, arm, craft_collection=craft, python=Path(sys.executable))
    return arm, layout


def workdir(tmp_path: Path) -> Path:
    folder = tmp_path / 'work'
    folder.mkdir(exist_ok=True)
    (folder / 'uv.lock').write_bytes(b'')
    return folder


def claude_payload(command: str, cwd: Path) -> str:
    return json.dumps({'session_id': 's', 'cwd': str(cwd), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                       'tool_input': {'command': command, 'description': 'x'}, 'tool_use_id': 't'})


def opencode_payload(command: str, cwd: Path, mode: str) -> str:
    event = {'tool': 'shell', 'sessionID': 's', 'agent': 'build', 'messageID': 'm', 'id': 'c',
             'input': {'command': command}}
    if mode == 'frame':
        return json.dumps({'event': event, 'directory': str(cwd)})
    return json.dumps({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command},
                       'cwd': str(cwd), 'session_id': 's', 'harness': 'opencode'})


def env_for(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop('CLAUDE_ALLOW_PIP', None)
    env['UV_PYTHON'] = sys.executable
    env['UV_OFFLINE'] = '1'
    env['UV_PYTHON_DOWNLOADS'] = 'never'
    env['ENGINEERING_DISCIPLINE_STATE_DIR'] = str(tmp_path / 'state')
    return env


def run_rule(arm: plugins.ProbeArm, layout: plugins.Layout, payload: str, env: dict, cwd: Path):
    argv = arm.argv(layout)
    found = shutil.which(argv[0], path=env['PATH']) if not Path(argv[0]).is_absolute() else argv[0]
    return subprocess.run([found, *argv[1:]], input=payload, capture_output=True, text=True, env=env, cwd=cwd,
                          timeout=120, check=False)


def test_every_probe_folder_is_an_arm_with_its_harness_path_form_and_column():
    assert sorted(plugins.names()) == sorted(ARMS)
    for name, (harness, path, form, column) in ARMS.items():
        arm = plugins.load(name)
        assert (arm.harness, arm.path, arm.form, arm.column) == (harness, path, form, column), name


def test_a_folder_that_is_no_arm_is_refused():
    with pytest.raises(KeyError):
        plugins.load('_shell')


def test_the_case_one_reason_is_the_path_s():
    assert plugins.load('cc-frame-venv').reason == '[toolframe uv-rule]'
    assert plugins.load('oc-bridge-uv').reason == 'This is a uv-managed project'


def test_an_arm_reads_its_one_column():
    assert plugins.load('cc-bridge-uv').columns('claude') == ('cc-uv-run',)
    with pytest.raises(ValueError):
        plugins.load('cc-bridge-uv').columns('opencode')


def test_the_venv_exec_entry_runs_the_venv_interpreter_isolated_with_the_setting_and_timeout(tmp_path):
    arm = plugins.load('cc-frame-venv')
    arm.hook_timeout_s = 7
    layout = plugins.Layout(tmp_path / 'x')
    entry = arm.entry(layout, setting=True)
    assert entry['type'] == 'command'
    assert entry['command'] == layout.venv_python.as_posix()
    assert entry['args'][:2] == ['-I', (layout.shell_root / 'toolframe_shell' / 'translate.py').as_posix()]
    assert entry['timeout'] == 7
    assert entry['onFailure'] == 'block'
    assert 'onFailure' not in arm.entry(layout, setting=False)


def test_the_bridge_venv_entry_runs_uv_enforce_unchanged_from_the_overlay(tmp_path):
    arm = plugins.load('cc-bridge-venv')
    layout = plugins.Layout(tmp_path / 'x')
    entry = arm.entry(layout, setting=True)
    assert entry['args'] == ['-I', (layout.shell_root / 'hooks' / 'uv_enforce.py').as_posix()]


def test_the_uv_run_entries_name_uv_and_no_interpreter(tmp_path):
    layout = plugins.Layout(tmp_path / 'x')
    frame = plugins.load('cc-frame-uv').entry(layout, setting=True)
    bridge = plugins.load('cc-bridge-uv').entry(layout, setting=True)
    assert frame['command'] == 'uv' and bridge['command'] == 'uv'
    assert bridge['args'] == ['run', '--no-project', '--', 'python', (layout.shell_root / 'hooks' / 'uv_enforce.py').as_posix()]
    assert frame['args'][:4] == ['run', '--no-project', '--env-file', layout.uv_env.as_posix()]
    assert '--python' not in frame['args'] + bridge['args']


def test_the_shell_form_entries_name_their_shell_and_carry_its_version(tmp_path):
    layout = plugins.Layout(tmp_path / 'x')
    bash = plugins.load('cc-shell-bash').entry(layout, setting=True, trace=tmp_path / 't.jsonl')
    pwsh = plugins.load('cc-shell-powershell').entry(layout, setting=True, trace=tmp_path / 't.jsonl')
    assert bash['shell'] == 'bash' and '$BASH_VERSION' in bash['command'] and 'args' not in bash
    assert pwsh['shell'] == 'powershell' and '$PSVersionTable' in pwsh['command'] and pwsh['command'].startswith('& ')


@pytest.mark.parametrize('name', ['cc-frame-venv', 'cc-bridge-venv', 'cc-frame-uv', 'cc-bridge-uv'])
def test_the_claude_rule_denies_pip_install_by_exit_2_and_allows_pip_version(tmp_path, craft, name):
    arm, layout = build(tmp_path, name, craft)
    cwd = workdir(tmp_path)
    env = env_for(tmp_path)
    deny = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert deny.returncode == 2, deny.stderr
    assert arm.reason in deny.stderr
    allow = run_rule(arm, layout, claude_payload('pip --version', cwd), env, cwd)
    assert allow.returncode == 0, allow.stderr
    assert allow.stdout.strip() == ''


@pytest.mark.parametrize('name', ['oc-frame-venv', 'oc-frame-uv'])
def test_the_opencode_frame_rule_answers_with_a_decision_on_stdout(tmp_path, craft, name):
    arm, layout = build(tmp_path, name, craft)
    cwd = workdir(tmp_path)
    env = env_for(tmp_path)
    deny = run_rule(arm, layout, opencode_payload('pip install requests', cwd, 'frame'), env, cwd)
    assert deny.returncode == 0, deny.stderr
    answer = json.loads(deny.stdout)
    assert answer['decision'] == 'deny' and answer['reason'].startswith('[toolframe uv-rule]')
    allow = run_rule(arm, layout, opencode_payload('pip --version', cwd, 'frame'), env, cwd)
    assert json.loads(allow.stdout) == {'decision': 'allow'}


def test_the_opencode_bridge_rule_runs_uv_enforce_on_a_claude_shaped_payload(tmp_path, craft):
    arm, layout = build(tmp_path, 'oc-bridge-venv', craft)
    cwd = workdir(tmp_path)
    deny = run_rule(arm, layout, opencode_payload('pip install requests', cwd, 'bridge'), env_for(tmp_path), cwd)
    assert deny.returncode == 2 and 'This is a uv-managed project' in deny.stderr


def test_the_frame_handler_reads_the_command_from_the_shell_profile_only(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-venv', craft)
    cwd = workdir(tmp_path)
    payload = json.loads(claude_payload('pip install requests', cwd))
    payload['tool_name'] = 'Read'
    result = run_rule(arm, layout, json.dumps(payload), env_for(tmp_path), cwd)
    assert result.returncode == 0, 'a call with no shell profile is outside the rule'


def test_the_translator_copy_imports_the_dispatcher_from_the_venv_and_not_its_own_folder(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-venv', craft)
    assert not (layout.shell_root / 'toolframe_shell' / 'toolframe_probe_dispatch.py').exists()
    pth = list((layout.venv / 'Lib' / 'site-packages').glob('*.pth'))
    assert [p.name for p in pth] == ['toolframe-probe.pth']
    assert str(layout.site) in pth[0].read_text(encoding='utf-8')


def test_the_rule_writes_a_trace_naming_its_interpreter_when_asked(tmp_path, craft):
    arm, layout = build(tmp_path, 'cc-frame-venv', craft)
    cwd = workdir(tmp_path)
    trace = tmp_path / 'trace.jsonl'
    argv = arm.argv(layout, trace=trace)
    subprocess.run(argv, input=claude_payload('pip --version', cwd), capture_output=True, text=True,
                   env=env_for(tmp_path), cwd=cwd, timeout=60, check=False)
    line = json.loads(trace.read_text(encoding='utf-8').splitlines()[0])
    assert Path(line['executable']).parent == layout.venv_python.parent or 'venv' in line['prefix']
    assert line['command'] == 'pip --version'
    assert line['decision'] == 'allow'


# ---- breakages, as the rule's own process shows them


def broken(tmp_path, craft, name, row, control=False):
    arm, layout = build(tmp_path, name, craft)
    env = env_for(tmp_path)
    made = plugins.break_layout(layout, arm, row, control=control, env=env)
    return arm, layout, env, made


def test_the_dispatcher_absent_fails_the_frame_at_start_with_exit_1(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-venv', 5)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert made.made and result.returncode == 1
    assert made.reasons['setting'] in result.stderr


def test_hook_log_absent_fails_the_bridge_at_start_with_exit_1(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-bridge-venv', 5)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert result.returncode == 1 and "No module named 'hook_log'" in result.stderr


def test_the_handler_absent_is_denied_by_the_dispatcher(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-venv', 6)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip --version', cwd), env, cwd)
    assert result.returncode == 2
    assert made.reasons['own deny'] in result.stderr
    assert '[toolframe uv-rule]' not in made.reasons['own deny']


def test_the_handler_absent_in_opencode_is_an_explicit_deny(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'oc-frame-venv', 6)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, opencode_payload('pip --version', cwd, 'frame'), env, cwd)
    answer = json.loads(result.stdout)
    assert answer['decision'] == 'deny' and made.reasons['own deny'] in answer['reason']


@pytest.mark.parametrize('name', ['cc-frame-venv', 'cc-bridge-uv'])
def test_the_script_absent_exits_2(tmp_path, craft, name):
    arm, layout, env, made = broken(tmp_path, craft, name, 4)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert result.returncode == 2 and made.reasons['own deny'] in result.stderr


def test_uv_s_interpreter_absent_exits_2_through_uv_run(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-bridge-uv', 3)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert made.runs_uv is True
    assert result.returncode == 2 and made.reasons['own deny'] in result.stderr


def test_uv_s_interpreter_absent_leaves_a_venv_form_deciding(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-bridge-venv', 3)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, claude_payload('pip install requests', cwd), env, cwd)
    assert made.runs_uv is False and result.returncode == 2 and arm.reason in result.stderr


def test_uv_absent_from_path_is_taken_from_the_session_path(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-uv', 2)
    assert made.made and made.runs_uv
    assert shutil.which('uv', path=env['PATH']) is None


def test_the_entry_s_executable_absent_points_the_venv_entry_at_a_missing_file(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-venv', 1)
    entry = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['PreToolUse'][0]['hooks'][0]
    assert not Path(entry['command']).exists() and entry['onFailure'] == 'block'


def test_the_entry_s_executable_absent_is_no_breakage_of_the_claude_uv_form(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-uv', 1)
    assert not made.made


def test_the_paired_control_drops_on_failure_block(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-frame-venv', 1, control=True)
    entry = json.loads(layout.hooks_json.read_text(encoding='utf-8'))['hooks']['PreToolUse'][0]['hooks'][0]
    assert 'onFailure' not in entry and not Path(entry['command']).exists()


def test_the_opencode_paired_control_drops_the_throw(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'oc-frame-venv', 1, control=True)
    config = json.loads(layout.probe_json.read_text(encoding='utf-8'))
    assert config['throw_on_failure'] is False and not Path(config['argv'][0]).exists()


def test_past_the_timeout_the_script_outlives_the_hook_timeout(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'cc-bridge-venv', 7)
    text = (layout.shell_root / 'hooks' / 'uv_enforce.py').read_text(encoding='utf-8')
    assert 'sleep' in text and made.reasons['setting']


def test_invalid_output_reaches_only_the_opencode_frame(tmp_path, craft):
    arm, layout, env, made = broken(tmp_path, craft, 'oc-frame-venv', 8)
    cwd = workdir(tmp_path)
    result = run_rule(arm, layout, opencode_payload('pip install requests', cwd, 'frame'), env, cwd)
    assert made.made and result.returncode == 0
    with pytest.raises(ValueError):
        json.loads(result.stdout)
    for name in ('cc-frame-venv', 'oc-bridge-venv'):
        assert not broken(tmp_path / name, craft, name, 8)[3].made


def test_the_bridge_has_no_dispatcher_to_break(tmp_path, craft):
    assert not broken(tmp_path, craft, 'cc-bridge-venv', 6)[3].made


def test_no_breakage_reason_overlaps_a_case_one_reason(tmp_path, craft):
    from probes import record

    for name in [n for n, a in ARMS.items() if a[3]]:
        arm = plugins.load(name)
        for row in (range(9, 14) if arm.resident else range(1, 9)):
            for text in plugins.reasons(arm, row).values():
                assert len(text) >= 8
                assert not any(r in text or text in r for r in record.CASE_ONE_REASONS), (name, row, text)


def test_uv_enforce_is_imported_from_a_copy_and_never_written_in_the_clone(tmp_path, craft):
    before = sorted(p.name for p in (craft / 'plugins' / 'engineering-discipline' / 'hooks').iterdir())
    arm, layout = build(tmp_path, 'cc-frame-venv', craft)
    cwd = workdir(tmp_path)
    run_rule(arm, layout, claude_payload('pip install requests', cwd), env_for(tmp_path), cwd)
    after = sorted(p.name for p in (craft / 'plugins' / 'engineering-discipline' / 'hooks').iterdir())
    assert before == after
    assert sessions.uv_enforce  # the runner's own reading of the pinned clone stays available
