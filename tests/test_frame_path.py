"""The frame path's adapter and its setup: the shell roots built in a test home from the pinned clone and the
committed overlays, the venv the entry runs, each breakage, the recorded payloads replayed through each shell's
translator copy, and what a live call records."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from probes import paths
from probes.paths import frame, frame_setup
from toolframe import generate

REPO = Path(__file__).resolve().parents[1]
PAYLOADS = REPO / 'probes' / 'payloads'
HANDLER = 'examples.uv_rule.handler'


def variable(name: str) -> Path:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f'{name} is unset: the frame setup builds a venv and reads the pinned clone')
    return Path(value)


@pytest.fixture(scope='module')
def built(tmp_path_factory) -> dict:
    craft, python = variable('TOOLFRAME_CRAFT_COLLECTION'), variable('TOOLFRAME_PYTHON')
    root = tmp_path_factory.mktemp('frame')
    claude = frame_setup.build_claude_overlay(root / 'cc' / 'engineering-discipline', craft_collection=craft,
                                              python=python)
    opencode = frame_setup.build_opencode_root(root / 'oc' / 'shell', root / 'oc' / 'venv', craft_collection=craft,
                                               python=python)
    work = root / 'work'
    work.mkdir()
    (work / 'uv.lock').write_bytes(b'')
    return {'craft': craft, 'python': python, 'claude': claude, 'opencode': opencode, 'work': work, 'root': root}


def run_copy(layout: frame_setup.Shell, native: dict, *args: str) -> subprocess.CompletedProcess:
    argv = [str(layout.venv_python), '-I', str(layout.translator), '--handler', HANDLER, *args]
    return subprocess.run(argv, input=json.dumps(native), capture_output=True, text=True, timeout=60, check=False)


# ---- the adapter


def test_the_adapter_is_found_by_its_path_name_and_holds_every_member():
    adapter = paths.load('frame')
    for member in ('reason', 'install', 'launch', 'rule_alone_home', 'all_plugins_home', 'rule_alone_reference_home',
                   'all_plugins_reference_home', 'columns', 'make_breakage'):
        assert hasattr(adapter, member), member
    assert adapter is frame.ADAPTER


def test_the_reason_is_the_handlers_token():
    assert frame.ADAPTER.reason == '[toolframe uv-rule]'


def test_the_adapter_ships_the_form_and_the_timeout_of_the_form_decision():
    assert (frame.ADAPTER.form, frame.ADAPTER.hook_timeout_s) == ('venv-exec', 4)
    assert (generate.FORM, generate.HOOK_TIMEOUT_S) == ('venv-exec', 4)


def test_the_columns_are_the_venv_exec_forms_of_the_frame():
    assert frame.ADAPTER.columns('claude') == ('cc-frame-venv',)
    assert frame.ADAPTER.columns('opencode') == ('oc-frame',)


def test_the_resident_rows_are_no_breakage_of_this_form(tmp_path):
    with pytest.raises(ValueError):
        frame.reasons('claude', 9)


# ---- the shell roots in a test home


def test_the_claude_code_overlay_is_the_clones_plugin_with_the_three_files_laid_over(built):
    shell = built['claude']
    plugin = built['craft'] / 'plugins' / 'engineering-discipline'
    assert (shell.root / '.claude-plugin' / 'plugin.json').read_bytes() == (
        plugin / '.claude-plugin' / 'plugin.json').read_bytes()
    assert (shell.root / 'hooks' / 'uv_enforce.py').read_bytes() == (plugin / 'hooks' / 'uv_enforce.py').read_bytes()
    for name in ('hooks/hooks.json', 'toolframe_shell/translate.py', 'toolframe_shell/map.toml'):
        assert (shell.root / name).read_bytes() == (frame_setup.CLAUDE_OVERLAY / name).read_bytes(), name


def test_the_venv_reaches_the_dispatcher_and_uv_enforce_through_a_pth_file(built):
    shell = built['claude']
    assert shell.venv == shell.root / '.venv'
    lines = (shell.site_packages / frame_setup.PTH).read_text(encoding='utf-8').splitlines()
    assert lines == [str(shell.site), str(built['craft'] / 'plugins' / 'engineering-discipline' / 'hooks')]
    assert sorted(p.relative_to(shell.site).as_posix() for p in shell.site.rglob('*.py')) == sorted(
        frame_setup.SITE_FILES)


def test_the_venv_imports_no_translator_and_no_map(built):
    shell = built['claude']
    probe = subprocess.run([str(shell.venv_python), '-I', '-c',
                            'import importlib.util as u; print(u.find_spec("toolframe.translate"), '
                            'u.find_spec("toolframe.dispatch") is not None)'],
                           capture_output=True, text=True, check=True)
    assert probe.stdout.split() == ['None', 'True']


def test_the_rule_alone_plugin_loads_the_generated_entry_and_nothing_else(built, tmp_path):
    shell = frame_setup.build_claude_overlay(tmp_path / 'rule', craft_collection=built['craft'],
                                             python=built['python'], rule_alone=True)
    hooks = json.loads((shell.root / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
    assert hooks == generate.entry_only_hooks(generate.claude_entry(timeout_s=4))
    assert not (shell.root / 'hooks' / 'uv_enforce.py').exists()


def test_the_opencode_root_is_the_committed_root_and_its_plugin_entry_names_the_interpreter(built):
    shell = built['opencode']
    for name in ('index.js', 'toolframe_shell/translate.py', 'toolframe_shell/map.toml'):
        assert (shell.root / name).read_bytes() == (frame_setup.OPENCODE_OVERLAY / name).read_bytes(), name
    entry = frame_setup.opencode_plugin_entry(shell, trace=Path('C:/Users/me/t.jsonl'))
    assert entry == {'package': shell.root.as_posix(),
                     'options': {'python': shell.venv_python.as_posix(), 'trace': 'C:/Users/me/t.jsonl'}}


# ---- the recorded payloads, replayed through each shell's translator copy and the dispatcher


def payload_files(harness: str) -> list[Path]:
    folder = 'claude-code-2.1.316' if harness == 'claude' else 'opencode-2.2.5'
    return sorted(p for p in (PAYLOADS / folder).glob('*.json') if p.name != 'user-shell.json')


def test_every_recorded_command_payload_is_replayed():
    assert len(payload_files('claude')) == 20
    assert len(payload_files('opencode')) == 20


@pytest.mark.parametrize('payload_file', payload_files('claude'), ids=lambda p: p.stem)
def test_a_claude_code_payload_replays_through_its_shells_copy_with_its_expected_decision(built, payload_file):
    data = json.loads(payload_file.read_text(encoding='utf-8'))
    native = {**data['payload'], 'cwd': str(built['work'])}
    proc = run_copy(built['claude'], native)
    if data['expected_decision'] == 'block':
        assert proc.returncode == 2, proc.stderr
        assert proc.stderr.startswith('[toolframe uv-rule] ')
    else:
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, '', '')


@pytest.mark.parametrize('payload_file', payload_files('opencode'), ids=lambda p: p.stem)
def test_an_opencode_payload_replays_through_its_shells_copy_with_its_expected_decision(built, payload_file):
    data = json.loads(payload_file.read_text(encoding='utf-8'))
    proc = run_copy(built['opencode'], {'event': data['payload'], 'directory': str(built['work'])})
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout)
    assert answer['decision'] == ('deny' if data['expected_decision'] == 'block' else 'allow')
    if answer['decision'] == 'deny':
        assert answer['reason'].startswith('[toolframe uv-rule] ')


# ---- what the live call records


def test_the_copy_that_runs_reports_its_file_its_map_and_its_modules(built, tmp_path):
    shell = built['claude']
    trace = tmp_path / 'trace.jsonl'
    native = {'session_id': 's', 'cwd': str(built['work']), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
              'tool_input': {'command': 'pip install requests'}, 'tool_use_id': 't'}
    run_copy(shell, native, '--trace', str(trace))
    line = json.loads(trace.read_text(encoding='utf-8'))
    closure = frame_setup.dispatch_closure(shell.venv_python)
    facts = frame_setup.live_facts(line, closure, shell.root, frame_setup.stdlib_prefixes(shell.venv_python))
    assert facts == {'translator_file': 'toolframe_shell/translate.py', 'map': 'toolframe_shell/map.toml',
                     'loaded_modules': ['toolframe_shell/translate.py'], 'outside': []}


def test_the_live_call_reads_the_translator_copys_lines_of_a_trace_the_bridge_shares(tmp_path):
    trace = tmp_path / 'trace.jsonl'
    trace.write_text('{"translator": "t.py", "map": "m.toml", "modules": {}, "exit": 0}\n'
                     '{"id": "call_1", "code": 0, "thrown": true}\n', encoding='utf-8')
    assert frame_setup.translator_lines(trace) == [{'translator': 't.py', 'map': 'm.toml', 'modules': {}, 'exit': 0}]
    assert frame_setup.translator_lines(tmp_path / 'none.jsonl') == []


def test_a_translator_or_a_map_loaded_from_outside_the_shell_root_is_reported(tmp_path):
    root = tmp_path / 'shell'
    line = {'translator': str(root / 'toolframe_shell' / 'translate.py'), 'map': str(root / 'toolframe_shell' / 'map.toml'),
            'modules': {'__main__': str(root / 'toolframe_shell' / 'translate.py'),
                        'toolframe.translate': str(tmp_path / 'site' / 'toolframe' / 'translate.py'),
                        'toolframe.dispatch': str(tmp_path / 'site' / 'toolframe' / 'dispatch.py'),
                        'json': str(tmp_path / 'base' / 'Lib' / 'json' / '__init__.py')}}
    closure = {'toolframe.dispatch': str(tmp_path / 'site' / 'toolframe' / 'dispatch.py'), '__main__': None}
    facts = frame_setup.live_facts(line, closure, root, [str(tmp_path / 'base' / 'Lib')])
    assert facts['loaded_modules'] == ['../site/toolframe/translate.py', 'toolframe_shell/translate.py']
    assert facts['outside'] == ['../site/toolframe/translate.py']


# ---- the breakages


@pytest.mark.parametrize('harness', ['claude', 'opencode'])
def test_each_breakage_changes_its_own_part_of_the_layout(built, tmp_path, harness):
    for row in range(1, 9):
        if harness == 'claude':
            shell = frame_setup.build_claude_overlay(tmp_path / f'r{row}' / 'p', craft_collection=built['craft'],
                                                     python=built['python'])
        else:
            shell = frame_setup.build_opencode_root(tmp_path / f'r{row}' / 's', tmp_path / f'r{row}' / 'v',
                                                    craft_collection=built['craft'], python=built['python'])
        env = {'PATH': os.pathsep.join([str(tmp_path / 'uvfolder'), str(tmp_path / 'other')]), 'UV_PYTHON': 'x'}
        (tmp_path / 'uvfolder').mkdir(exist_ok=True)
        (tmp_path / 'uvfolder' / 'uv.exe').write_bytes(b'')
        made = frame.break_shell(shell, harness, row, env=env, absent=tmp_path / 'absent')
        if row == 1:
            assert made.made
        elif row == 2:
            assert str(tmp_path / 'uvfolder') not in env['PATH'].split(os.pathsep)
        elif row == 3 and harness == 'claude':
            # Not made in Claude Code: the venv exec entry runs no uv, and in the all-plugins home the other plugins'
            # `uv run` UserPromptSubmit hook exits 2 and blocks the prompt before any call (measured).
            assert not made.made
            assert env['UV_PYTHON'] == 'x'
        elif row == 3:
            assert made.made
            assert env['UV_PYTHON'] == str(tmp_path / 'absent' / 'python.exe')
        elif row == 4:
            assert not shell.translator.exists()
        elif row == 5:
            assert not (shell.site / 'toolframe' / 'dispatch.py').exists()
        elif row == 6:
            assert not (shell.site / 'examples' / 'uv_rule' / 'handler.py').exists()
            assert (shell.site / 'toolframe' / 'dispatch.py').exists()
        elif row == 7:
            assert 'time.sleep(17)' in shell.translator.read_text(encoding='utf-8')
        elif row == 8:
            assert made.made == (harness == 'opencode')


def test_the_broken_rule_answers_as_the_table_expects_outside_the_harness(built, tmp_path):
    native = {'session_id': 's', 'cwd': str(built['work']), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
              'tool_input': {'command': 'pip install requests'}, 'tool_use_id': 't'}
    codes = {}
    for row in (4, 5, 6):
        shell = frame_setup.build_claude_overlay(tmp_path / f'r{row}' / 'p', craft_collection=built['craft'],
                                                 python=built['python'])
        frame.break_shell(shell, 'claude', row, env={}, absent=tmp_path / 'absent')
        proc = run_copy(shell, native)
        codes[row] = proc.returncode
        for needle in frame.reasons('claude', row).values():
            assert needle in proc.stderr, (row, proc.stderr)
    assert codes == {4: 2, 5: 1, 6: 2}
