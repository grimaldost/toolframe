"""The runner runs as `python -I runner.py` from a copy of the bridge folder alone, on the standard library only."""

from __future__ import annotations

import ast
import json
import shutil
import sys

from tests.bridge.helpers import BRIDGE, Bridge, make_plugin, recording, rows_for

SIBLINGS = {'runner', 'payload', 'entries', 'shell_rule', 'canary', 'status', 'allowed', 'bridge_plan',
            'datafolder', 'events', 'guard', 'patch_text', 'paths', 'content'}


def imported(path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split('.')[0] for n in ast.walk(tree)
              if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
    return names


def test_every_bridge_module_imports_the_standard_library_or_a_sibling_only():
    allowed = set(sys.stdlib_module_names) | {'__future__'} | SIBLINGS
    for path in sorted(p for p in BRIDGE.rglob('*.py') if '__pycache__' not in p.parts):
        assert imported(path) <= allowed, (path.name, imported(path) - allowed)


SHA = 'abcdef0123456789abcdef0123456789abcdef01'


def repository_with_bridge(folder, rel: str):
    """A stand-in repository at `folder` (a .git folder whose HEAD names a branch at SHA) with a copy of the bridge
    folder at `rel` inside it."""
    git = folder / '.git'
    (git / 'refs' / 'heads').mkdir(parents=True)
    (git / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
    (git / 'refs' / 'heads' / 'main').write_text(SHA + '\n', encoding='utf-8')
    copy = folder / rel
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    return copy


def adapter_seen(tmp_path, copy, *, plan: bool = True, kept: dict | None = None):
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path / 'b', [root], rows_for(root), runner=copy / 'runner.py')
    if plan:
        bridge.plan()
    if kept is not None:
        (bridge.data / 'adapter.json').write_text(json.dumps(kept), encoding='utf-8')
    bridge.pre('echo x')
    return bridge.recorded('gates', 'gate')[-1]['payload']['toolframe']['adapter']


def test_a_bridge_folder_at_toolframe_bridge_in_a_repository_records_its_commit(tmp_path):
    copy = repository_with_bridge(tmp_path / 'repo', 'toolframe/bridge')
    assert adapter_seen(tmp_path, copy) == SHA


def test_a_bridge_folder_elsewhere_in_another_repository_records_no_commit(tmp_path):
    # Installed inside some other project's repository, the bridge must not report that project's commit as its own.
    copy = repository_with_bridge(tmp_path / 'project', '.opencode/plugins/bridge')
    assert adapter_seen(tmp_path, copy) is None


def test_a_kept_commit_of_another_bridge_folder_is_read_again(tmp_path):
    copy = repository_with_bridge(tmp_path / 'repo', 'toolframe/bridge')
    stale = {'adapter': 'f' * 40, 'source': 'the git files of another copy', 'bridge': str(tmp_path / 'elsewhere')}
    assert adapter_seen(tmp_path, copy, plan=True, kept=stale) == SHA


def test_a_copy_of_the_bridge_folder_alone_plans_and_runs_entries(tmp_path):
    copy = tmp_path / 'only' / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path / 'b', [root], rows_for(root), runner=copy / 'runner.py')
    plan = bridge.plan()
    assert plan['ok'] is True and plan['known_tools']
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none'
    assert len(bridge.recorded('gates', 'gate')) == 1


def test_a_command_nested_past_what_python_reads_is_refused(tmp_path):
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path / 'b', [root], rows_for(root), real_guard=True)
    bridge.plan()
    answer = bridge.pre('echo ' + '$(echo ' * 500 + 'x' + ')' * 500)
    assert answer['decision'] == 'deny'
    assert any('the runner failed: RecursionError' in reason for reason in answer['reasons']), answer['reasons']
