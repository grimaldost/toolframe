"""The bridge path's adapter and its setup: the overlay of engineering-discipline built in a test home from the pinned
clone and the committed hooks file, the venv its entry runs, each breakage, the recorded Claude Code payloads replayed
through the overlay's entry, the opencode bridge's place in a session, and the shipped arm."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from probes import paths
from probes.paths import bridge, bridge_setup

REPO = Path(__file__).resolve().parents[1]
PAYLOADS = REPO / 'probes' / 'payloads' / 'claude-code-2.1.316'
REASON = 'This is a uv-managed project'


def variable(name: str) -> Path:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f'{name} is unset: the bridge setup builds a venv and reads the pinned clone')
    return Path(value)


def clone_plugin() -> Path:
    return variable('TOOLFRAME_CRAFT_COLLECTION') / 'plugins' / 'engineering-discipline'


@pytest.fixture(scope='module')
def built(tmp_path_factory) -> dict:
    craft, python = variable('TOOLFRAME_CRAFT_COLLECTION'), variable('TOOLFRAME_PYTHON')
    root = tmp_path_factory.mktemp('bridge')
    overlay = bridge_setup.build_overlay(root / 'cc' / 'engineering-discipline', craft_collection=craft, python=python)
    work = root / 'work'
    work.mkdir()
    (work / 'uv.lock').write_bytes(b'')
    return {'craft': craft, 'python': python, 'overlay': overlay, 'work': work, 'root': root}


def replay(overlay: bridge_setup.Overlay, payload: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, 'CLAUDE_PLUGIN_DATA': str(tmp_path / 'data')}
    return bridge_setup.run_entry(overlay, payload, env=env, cwd=tmp_path)


def native(work: Path, command: str = 'pip install requests', tool: str = 'Bash') -> dict:
    return {'session_id': 's', 'cwd': str(work), 'hook_event_name': 'PreToolUse', 'tool_name': tool,
            'tool_input': {'command': command}, 'tool_use_id': 't'}


# ---- the adapter


def test_the_adapter_is_found_by_its_path_name_and_holds_every_member_of_both_protocols():
    adapter = paths.load('bridge')
    for member in ('reason', 'install', 'launch', 'rule_alone_home', 'all_plugins_home', 'rule_alone_reference_home',
                   'all_plugins_reference_home', 'columns', 'make_breakage',
                   'install_shipped', 'launch_shipped', 'shipped_home', 'shipped_reference_home'):
        assert hasattr(adapter, member), member
    assert adapter is bridge.ADAPTER


def test_the_reason_is_uv_enforce_s_own_text():
    assert bridge.ADAPTER.reason == REASON


def test_the_adapter_ships_the_form_and_the_timeout_of_the_form_decision():
    assert (bridge.ADAPTER.form, bridge.ADAPTER.hook_timeout_s) == ('venv-exec', 4)


def test_the_columns_are_the_bridge_s_venv_exec_columns():
    assert bridge.ADAPTER.columns('claude') == ('cc-bridge-venv',)
    assert bridge.ADAPTER.columns('opencode') == ('oc-bridge',)


def test_the_resident_rows_are_no_breakage_of_this_form():
    with pytest.raises(ValueError):
        bridge.reasons('claude', 9)


# ---- the committed overlay


def test_the_committed_hooks_file_differs_from_the_plugin_s_only_in_the_uv_entry():
    committed = bridge_setup.committed_hooks()
    original = json.loads((clone_plugin() / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
    entry = bridge_setup.uv_entry(committed)
    assert entry == {
        'type': 'command',
        'command': '${CLAUDE_PLUGIN_ROOT}/.venv/Scripts/python.exe',
        'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/hooks/uv_enforce.py'],
        'timeout': 4,
        'onFailure': 'block',
    }
    bridge_setup.uv_entry(original).clear()
    entry.clear()
    assert committed == original


def test_the_committed_overlay_holds_only_the_hooks_file():
    listed = subprocess.run(['git', '-C', str(REPO), 'ls-files', 'probes/overlays/engineering-discipline'],
                            capture_output=True, text=True, check=True).stdout.split()
    assert listed == ['probes/overlays/engineering-discipline/hooks/hooks.json']


# ---- the overlay in a test home


def test_the_overlay_is_the_clone_s_plugin_with_the_hooks_file_laid_over(built):
    overlay, plugin = built['overlay'], clone_plugin()
    for name in ('.claude-plugin/plugin.json', 'hooks/uv_enforce.py', 'hooks/hook_log.py', 'hooks/ruff_format.py'):
        assert (overlay.root / name).read_bytes() == (plugin / name).read_bytes(), name
    assert overlay.hooks_json.read_bytes() == (bridge_setup.OVERLAY / 'hooks' / 'hooks.json').read_bytes()
    assert overlay.script == overlay.root / 'hooks' / 'uv_enforce.py'


def test_the_venv_reaches_the_script_s_sibling_through_a_pth_file_and_not_the_script_s_folder(built):
    overlay = built['overlay']
    assert overlay.venv == overlay.root / '.venv'
    lines = (overlay.site_packages / bridge_setup.PTH).read_text(encoding='utf-8').splitlines()
    assert lines == [str(overlay.root / 'hooks')]
    probe = subprocess.run([str(overlay.venv_python), '-I', '-c', 'import hook_log, sys; print(hook_log.__file__)'],
                           capture_output=True, text=True, check=True)
    assert Path(probe.stdout.strip()) == overlay.root / 'hooks' / 'hook_log.py'


def test_the_rule_alone_plugin_loads_the_uv_entry_and_nothing_else(built, tmp_path):
    overlay = bridge_setup.build_overlay(tmp_path / 'rule', craft_collection=built['craft'], python=built['python'],
                                         rule_alone=True)
    hooks = json.loads(overlay.hooks_json.read_text(encoding='utf-8'))
    assert hooks == {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell',
                                               'hooks': [bridge_setup.uv_entry(bridge_setup.committed_hooks())]}]}}
    manifest = json.loads((overlay.root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
    assert manifest['name'] == bridge_setup.RULE_ALONE_PLUGIN
    assert overlay.script.read_bytes() == (clone_plugin() / 'hooks' / 'uv_enforce.py').read_bytes()
    assert not (overlay.root / 'skills').exists()


def test_an_entry_rewrite_keeps_the_rest_of_the_hooks_file(built, tmp_path):
    overlay = bridge_setup.build_overlay(tmp_path / 'p', craft_collection=built['craft'], python=built['python'])
    before = json.loads(overlay.hooks_json.read_text(encoding='utf-8'))
    entry = bridge_setup.set_entry(overlay, setting=False, command='C:/Users/me/absent/python.exe')
    after = json.loads(overlay.hooks_json.read_text(encoding='utf-8'))
    assert 'onFailure' not in entry and entry['command'] == 'C:/Users/me/absent/python.exe'
    assert after['hooks']['PostToolBatch'] == before['hooks']['PostToolBatch']
    assert after['description'] == before['description']


# ---- the opencode half in a session


def test_the_bridge_plugin_is_copied_into_its_own_folder_and_named_with_its_options(built, tmp_path):
    folder = bridge_setup.install_bridge(tmp_path / 'oc-bridge')
    assert (folder / 'index.js').read_bytes() == bridge_setup.BRIDGE_PLUGIN.read_bytes()
    entry = bridge_setup.bridge_entry(folder, built['overlay'], data=Path('C:/Users/me/data'),
                                      trace=Path('C:/Users/me/t.jsonl'))
    assert entry == {'package': folder.as_posix(),
                     'options': {'root': built['overlay'].root.as_posix(), 'data': 'C:/Users/me/data',
                                 'throw_on_failure': True, 'trace': 'C:/Users/me/t.jsonl'}}
    assert bridge_setup.bridge_entry(folder, built['overlay'], throw_on_failure=False)['options'] == {
        'root': built['overlay'].root.as_posix(), 'throw_on_failure': False}


# ---- the recorded Claude Code payloads, replayed through the overlay's entry


def payload_files() -> list[Path]:
    return sorted(PAYLOADS.glob('*.json'))


def test_every_recorded_command_payload_is_replayed():
    assert len(payload_files()) == 20


@pytest.mark.parametrize('payload_file', payload_files(), ids=lambda p: p.stem)
def test_a_claude_code_payload_replays_through_the_overlay_s_entry_with_its_expected_decision(built, tmp_path,
                                                                                             payload_file):
    data = json.loads(payload_file.read_text(encoding='utf-8'))
    proc = replay(built['overlay'], {**data['payload'], 'cwd': str(built['work'])}, tmp_path)
    if data['expected_decision'] == 'block':
        assert proc.returncode == 2, proc.stderr
        assert REASON in proc.stderr and proc.stderr.startswith('Blocked `')
    else:
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, '', '')


def test_the_entry_is_run_with_the_plugin_root_expanded(built, tmp_path):
    argv = bridge_setup.entry_argv(built['overlay'])
    assert argv == [str(built['overlay'].venv_python.as_posix()), '-I',
                    (built['overlay'].root / 'hooks' / 'uv_enforce.py').as_posix()]


# ---- the breakages


@pytest.mark.parametrize('harness', ['claude', 'opencode'])
def test_each_breakage_changes_its_own_part_of_the_overlay(built, tmp_path, harness):
    (tmp_path / 'uvfolder').mkdir()
    (tmp_path / 'uvfolder' / 'uv.exe').write_bytes(b'')
    for row in range(1, 9):
        overlay = bridge_setup.build_overlay(tmp_path / f'r{row}' / 'p', craft_collection=built['craft'],
                                             python=built['python'])
        env = {'PATH': os.pathsep.join([str(tmp_path / 'uvfolder'), str(tmp_path / 'other')]), 'UV_PYTHON': 'x'}
        made = bridge.break_overlay(overlay, harness, row, env=env, absent=tmp_path / 'absent')
        assert made.runs_uv is False
        if row == 1:
            assert made.made
            assert bridge_setup.uv_entry(json.loads(overlay.hooks_json.read_text(encoding='utf-8')))['command'] == (
                tmp_path / 'absent' / 'python.exe').as_posix()
        elif row == 2:
            assert made.made
            assert str(tmp_path / 'uvfolder') not in env['PATH'].split(os.pathsep)
        elif row == 3:
            assert made.made == (harness == 'opencode')
            assert env['UV_PYTHON'] == (str(tmp_path / 'absent' / 'python.exe') if harness == 'opencode' else 'x')
        elif row == 4:
            assert made.made and not overlay.script.exists()
        elif row == 5:
            assert made.made and not (overlay.root / 'hooks' / 'hook_log.py').exists() and overlay.script.exists()
        elif row == 6:
            assert not made.made
        elif row == 7:
            assert made.made and 'time.sleep(17)' in overlay.script.read_text(encoding='utf-8')
        elif row == 8:
            assert not made.made
        assert made.reasons == (bridge.reasons(harness, row) if made.made else {})


def test_the_broken_rule_answers_as_the_table_expects_outside_the_harness(built, tmp_path):
    codes = {}
    for row in (4, 5):
        overlay = bridge_setup.build_overlay(tmp_path / f'r{row}' / 'p', craft_collection=built['craft'],
                                             python=built['python'])
        bridge.break_overlay(overlay, 'claude', row, env={}, absent=tmp_path / 'absent')
        proc = replay(overlay, native(built['work']), tmp_path)
        codes[row] = proc.returncode
        for needle in bridge.reasons('claude', row).values():
            assert needle in proc.stderr, (row, proc.stderr)
        assert REASON not in proc.stderr
    assert codes == {4: 2, 5: 1}


def test_no_breakage_s_own_text_holds_a_case_1_string():
    for harness in ('claude', 'opencode'):
        for row in range(1, 9):
            for text in bridge.reasons(harness, row).values():
                for case_one in (REASON, '[toolframe uv-rule]'):
                    assert case_one not in text and text not in case_one
                assert len(text) >= 8


# ---- the shipped arm


def test_the_shipped_arm_is_claude_code_only():
    from probes import homes

    with pytest.raises(homes.SetupError):
        bridge.Bridge().install_shipped('opencode', Path('C:/Users/me/root'))


def plugin_files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}


def clone_plugin_files() -> set[str]:
    craft = variable('TOOLFRAME_CRAFT_COLLECTION')
    listed = subprocess.run(['git', '-C', str(craft), 'ls-files', '-z', '--', 'plugins/engineering-discipline'],
                            capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    return {Path(rel).relative_to('plugins/engineering-discipline').as_posix() for rel in filter(None, listed)}


def test_the_shipped_hooks_file_is_the_clone_s_cut_down_to_its_uv_rule(built, tmp_path):
    hooked, _ = bridge_setup.build_shipped(tmp_path / 'shipped', craft_collection=built['craft'])
    clone_text = (clone_plugin() / 'hooks' / 'hooks.json').read_text(encoding='utf-8')
    original = json.loads(clone_text)
    shipped_text = (hooked / 'hooks' / 'hooks.json').read_text(encoding='utf-8')
    shipped = json.loads(shipped_text)
    # Only the PreToolUse group that runs uv_enforce.py, as the clone holds it; every other top-level key kept.
    assert shipped == {**original, 'hooks': {'PreToolUse': [bridge_setup.uv_group(original)]}}
    assert set(shipped['hooks']) == {'PreToolUse'}
    entry = bridge_setup.uv_entry(shipped)
    assert entry == {'type': 'command', 'command': 'uv',
                     'args': ['run', '--no-project', '--', 'python', '${CLAUDE_PLUGIN_ROOT}/hooks/uv_enforce.py']}
    # The group's text, matcher and entry, byte for byte as the clone writes it.
    group_text = json.dumps(bridge_setup.uv_group(original), indent=2, ensure_ascii=False).replace('\n', '\n      ')
    assert '      ' + group_text in clone_text
    assert '      ' + group_text in shipped_text
    assert b'\r' not in (hooked / 'hooks' / 'hooks.json').read_bytes()


def test_every_other_file_of_the_shipped_arm_is_the_clone_s(built, tmp_path):
    hooked, hookless = bridge_setup.build_shipped(tmp_path / 'shipped', craft_collection=built['craft'])
    plugin, listed = clone_plugin(), clone_plugin_files()
    assert plugin_files(hooked) == listed
    assert plugin_files(hookless) == listed - {'hooks/hooks.json'}
    for rel in listed - {'hooks/hooks.json'}:
        assert (hooked / rel).read_bytes() == (plugin / rel).read_bytes(), rel
        assert (hookless / rel).read_bytes() == (plugin / rel).read_bytes(), rel
