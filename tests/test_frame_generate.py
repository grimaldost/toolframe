"""The generator of the frame's two shell roots, and the shell roots it wrote into the repository."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from toolframe import generate

REPO = Path(__file__).resolve().parents[1]
CLAUDE_ROOT = REPO / 'probes' / 'overlays' / 'engineering-discipline-frame'
OPENCODE_ROOT = REPO / 'probes' / 'overlays' / 'engineering-discipline-frame-opencode'
BRIDGE = REPO / 'toolframe' / 'bridges' / 'opencode' / 'index.js'


@pytest.fixture
def craft() -> Path:
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip("TOOLFRAME_CRAFT_COLLECTION is unset: the Claude Code root overlays the clone's hooks file")
    return Path(value)


def files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())


def text(path: Path) -> str:
    return path.read_bytes().decode('utf-8').replace('\r\n', '\n')


def test_the_form_and_the_timeout_shipped_are_venv_exec_and_4_seconds():
    assert generate.FORM == 'venv-exec'
    assert generate.HOOK_TIMEOUT_S == 4


def test_the_claude_code_entry_runs_the_shells_translator_copy_with_the_venvs_python():
    entry = generate.claude_entry(timeout_s=4)
    assert entry == {
        'type': 'command',
        'command': '${CLAUDE_PLUGIN_ROOT}/.venv/Scripts/python.exe',
        'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/toolframe_shell/translate.py', '--handler', 'examples.uv_rule.handler'],
        'timeout': 4,
        'onFailure': 'block',
    }


def test_the_paired_control_entry_has_no_setting():
    assert 'onFailure' not in generate.claude_entry(timeout_s=4, setting=False)


def test_a_form_the_generator_does_not_write_is_refused():
    with pytest.raises(ValueError):
        generate.claude_entry(timeout_s=4, form='uv-run')
    with pytest.raises(ValueError):
        generate.opencode_settings(timeout_s=4, form='resident')


def test_the_hooks_file_replaces_only_the_uv_enforce_entry(craft):
    source = json.loads((craft / 'plugins' / 'engineering-discipline' / 'hooks' / 'hooks.json').read_text('utf-8'))
    entry = generate.claude_entry(timeout_s=4)
    hooks = generate.claude_hooks(source, entry)
    assert hooks['description'] == source['description']
    assert hooks['hooks']['PostToolBatch'] == source['hooks']['PostToolBatch']
    assert hooks['hooks']['PreToolUse'] == [{'matcher': 'Bash|PowerShell', 'hooks': [entry]}]
    assert source['hooks']['PreToolUse'][0]['hooks'][0]['command'] == 'uv'


def test_a_hooks_file_without_the_uv_enforce_entry_is_refused():
    with pytest.raises(ValueError):
        generate.claude_hooks({'hooks': {'PreToolUse': []}}, generate.claude_entry(timeout_s=4))


def test_the_rule_alone_hooks_file_holds_the_entry_and_nothing_else():
    entry = generate.claude_entry(timeout_s=4)
    assert generate.entry_only_hooks(entry) == {'hooks': {'PreToolUse': [{'matcher': 'Bash|PowerShell',
                                                                           'hooks': [entry]}]}}


def test_the_opencode_plugin_is_the_bridge_with_its_settings_written_in():
    template = BRIDGE.read_text(encoding='utf-8')
    assert len(re.findall(r'(?m)^const SETTINGS = .*;$', template)) == 1
    settings = generate.opencode_settings(timeout_s=4)
    assert settings == {'form': 'venv-exec', 'timeout_ms': 4000, 'throw_on_failure': True,
                        'handlers': ['examples.uv_rule.handler']}
    plugin = generate.opencode_plugin(template, settings)
    assert f'const SETTINGS = {json.dumps(settings)};' in plugin
    assert plugin.replace(f'const SETTINGS = {json.dumps(settings)};', '') == re.sub(
        r'(?m)^const SETTINGS = .*;$', '', template)


def test_the_bridge_runs_on_execute_before_for_bash_and_shell_only():
    source = BRIDGE.read_text(encoding='utf-8')
    assert re.findall(r'hook\("([^"]+)"', source) == ['execute.before']
    assert 'new Set(["bash", "shell"])' in source
    assert 'import.meta.url' in source
    assert 'process.env' not in source


def test_the_bridge_hands_its_trace_option_to_the_translator_copy():
    source = BRIDGE.read_text(encoding='utf-8')
    assert '...(trace ? ["--trace", trace] : [])' in source


def test_the_generated_roots_hold_the_generated_files_and_nothing_else(craft, tmp_path):
    generate.write_claude_root(tmp_path / 'cc', craft_collection=craft, timeout_s=4)
    generate.write_opencode_root(tmp_path / 'oc', timeout_s=4)
    assert files(tmp_path / 'cc') == ['hooks/hooks.json', 'toolframe_shell/map.toml', 'toolframe_shell/translate.py']
    assert files(tmp_path / 'oc') == ['index.js', 'toolframe_shell/map.toml', 'toolframe_shell/translate.py']
    for root, harness in ((tmp_path / 'cc', 'claude'), (tmp_path / 'oc', 'opencode')):
        assert (root / 'toolframe_shell' / 'translate.py').read_bytes() == (REPO / 'toolframe' / 'translate.py').read_bytes()
        assert (root / 'toolframe_shell' / 'map.toml').read_bytes() == (
            REPO / 'toolframe' / 'maps' / f'{harness}.toml').read_bytes()


def test_the_committed_shell_roots_are_what_the_generator_writes(craft, tmp_path):
    generate.write_claude_root(tmp_path / 'cc', craft_collection=craft, timeout_s=4)
    generate.write_opencode_root(tmp_path / 'oc', timeout_s=4)
    for fresh, committed in ((tmp_path / 'cc', CLAUDE_ROOT), (tmp_path / 'oc', OPENCODE_ROOT)):
        assert files(committed) == files(fresh)
        for name in files(fresh):
            assert text(committed / name) == text(fresh / name), name


def test_each_committed_map_is_a_byte_copy_of_its_source():
    for root, harness in ((CLAUDE_ROOT, 'claude'), (OPENCODE_ROOT, 'opencode')):
        assert (root / 'toolframe_shell' / 'map.toml').read_bytes() == (
            REPO / 'toolframe' / 'maps' / f'{harness}.toml').read_bytes()
        assert (root / 'toolframe_shell' / 'translate.py').read_bytes() == (
            REPO / 'toolframe' / 'translate.py').read_bytes()


def test_the_generator_runs_as_a_command(craft, tmp_path):
    code = generate.main(['--craft-collection', str(craft), '--claude-root', str(tmp_path / 'cc'),
                          '--opencode-root', str(tmp_path / 'oc')])
    assert code == 0
    hooks = json.loads((tmp_path / 'cc' / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
    assert hooks['hooks']['PreToolUse'][0]['hooks'][0]['timeout'] == 4
