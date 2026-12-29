"""The hooks digest covers what a hook entry runs: the hooks file, every script an entry launches, the other files of
that script's folder except tests, and the modules those files import from their own folder or the plugin's
`hooks/` folder, wherever the import stands. A plugin root with no hooks file has no entries and no digest.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.helpers import Bridge, envelope, shell_event
from toolframe.bridge import entries

SCRIPT = '''import json, sys
import helper


def judge():
    import late
    return late.VALUE


print(json.dumps({}))
'''


def fixture_plugin(folder: Path) -> Path:
    """A plugin whose one entry launches a script outside `hooks/`, beside a data file, a module it imports at the
    top, a test file, a conftest and a bytecode folder; the script imports a `hooks/` module inside a function."""
    root = Path(folder) / 'fixture'
    scripts = root / 'skills' / 'tool' / 'scripts'
    (root / '.claude-plugin').mkdir(parents=True)
    (root / 'hooks').mkdir()
    scripts.mkdir(parents=True)
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'fixture', 'version': '1.0.0'}),
                                                         encoding='utf-8')
    hooks = {'hooks': {'UserPromptSubmit': [{'hooks': [{
        'type': 'command', 'command': 'uv',
        'args': ['run', '--no-project', '--', 'python', '${CLAUDE_PLUGIN_ROOT}/skills/tool/scripts/run.py']}]}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    (scripts / 'run.py').write_text(SCRIPT, encoding='utf-8')
    (scripts / 'rules.json').write_text('{"rules": []}\n', encoding='utf-8')
    (scripts / 'helper.py').write_text('from deep import THING\n', encoding='utf-8')
    (scripts / 'test_run.py').write_text('def test_x():\n    pass\n', encoding='utf-8')
    (scripts / 'conftest.py').write_text('', encoding='utf-8')
    (scripts / '__pycache__').mkdir()
    (scripts / '__pycache__' / 'run.cpython-314.pyc').write_bytes(b'\0')
    (root / 'hooks' / 'late.py').write_text('VALUE = 1\n', encoding='utf-8')
    (root / 'hooks' / 'deep.py').write_text('THING = 2\n', encoding='utf-8')
    (root / 'hooks' / 'unused.py').write_text('NOTHING = 3\n', encoding='utf-8')
    (root / 'hooks' / 'test_unused.py').write_text('', encoding='utf-8')
    return root


FIXTURE_FILES = ['hooks/deep.py', 'hooks/hooks.json', 'hooks/late.py', 'skills/tool/scripts/helper.py',
                 'skills/tool/scripts/rules.json', 'skills/tool/scripts/run.py']


def test_the_digest_covers_the_launched_script_its_folder_and_its_imports(tmp_path):
    root = fixture_plugin(tmp_path)
    assert entries.hooks_files(root) == FIXTURE_FILES
    assert entries.hooks_digest(root) == helpers.c1_digest(root, FIXTURE_FILES)


@pytest.mark.parametrize('rel', ['skills/tool/scripts/run.py', 'skills/tool/scripts/rules.json',
                                 'skills/tool/scripts/helper.py', 'hooks/late.py', 'hooks/deep.py',
                                 'hooks/hooks.json'])
def test_the_digest_changes_when_a_covered_file_changes(tmp_path, rel):
    root = fixture_plugin(tmp_path)
    before = entries.hooks_digest(root)
    with open(root / rel, 'a', encoding='utf-8') as handle:
        handle.write('\n# changed\n')
    assert entries.hooks_digest(root) != before


@pytest.mark.parametrize('rel', ['skills/tool/scripts/test_run.py', 'skills/tool/scripts/conftest.py',
                                 'skills/tool/scripts/__pycache__/run.cpython-314.pyc', 'hooks/unused.py',
                                 'hooks/test_unused.py'])
def test_the_digest_does_not_change_when_an_uncovered_file_changes(tmp_path, rel):
    root = fixture_plugin(tmp_path)
    before = entries.hooks_digest(root)
    with open(root / rel, 'ab') as handle:
        handle.write(b'\n# changed\n')
    assert entries.hooks_digest(root) == before


def test_a_script_in_hooks_covers_the_whole_hooks_folder_but_its_tests(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate_pre')]}]}
    root = helpers.make_plugin(tmp_path, 'demo', hooks)
    (root / 'hooks' / 'notes.txt').write_text('data\n', encoding='utf-8')
    (root / 'hooks' / 'test_gate_pre.py').write_text('', encoding='utf-8')
    assert entries.hooks_files(root) == ['hooks/gate_pre.py', 'hooks/hooks.json', 'hooks/notes.txt']


def test_a_relative_import_resolves_in_the_importing_folder(tmp_path):
    root = fixture_plugin(tmp_path)
    scripts = root / 'skills' / 'tool' / 'scripts'
    (scripts / 'run.py').write_text('from . import sibling\n', encoding='utf-8')
    (scripts / 'sibling.py').write_text('', encoding='utf-8')
    assert 'skills/tool/scripts/sibling.py' in entries.hooks_files(root)


def test_a_root_with_no_hooks_file_has_no_entries_and_no_digest(tmp_path):
    root = tmp_path / 'content-only'
    (root / '.claude-plugin').mkdir(parents=True)
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'content-only', 'version': '0.1.0'}),
                                                         encoding='utf-8')
    plugin = entries.read_plugin(root)
    assert (plugin.name, plugin.version, plugin.entries, plugin.digest) == ('content-only', '0.1.0', [], None)


def test_a_plan_beside_a_root_with_no_hooks_file_judges_the_listed_root_as_before(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate_pre', '--exit', '2',
                                                                           '--stderr', 'gate says no')]}]}
    listed = helpers.make_plugin(tmp_path / 'roots', 'gates', hooks)
    bare = tmp_path / 'roots' / 'bare'
    (bare / '.claude-plugin').mkdir(parents=True)
    (bare / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'bare', 'version': '1.0.0'}),
                                                         encoding='utf-8')
    bridge = Bridge(tmp_path / 'b', [listed, bare], helpers.rows_for(listed))
    plan = bridge.plan()
    assert plan['ok'] is True, plan
    assert [e['entry'] for e in plan['entries']] == ['gates/gate_pre-pre']
    assert plan['losses'] == [] and plan['refusals'] == []
    answer = bridge.pre('echo hi')
    assert answer['decision'] == 'deny' and answer['reasons'] == ['gate says no']



def test_a_listed_root_whose_hooks_file_is_gone_refuses_the_types_its_rows_watch(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate_pre')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'gates', hooks)
    rows = helpers.rows_for(root)
    (root / 'hooks' / 'hooks.json').unlink()
    bridge = Bridge(tmp_path / 'b', [root], rows)
    plan = bridge.plan()
    assert plan['ok'] is True, plan
    assert plan['entries'] == []
    (refusal,) = plan['refusals']
    assert (refusal['plugin'], refusal['digest'], refusal['types']) == ('gates', 'no hooks file', ['shell'])
    assert refusal['listed_digest'] == rows[0]['hooks_digest']
    assert 'shell' in plan['watched_types']
    answer = bridge.pre('echo hi')
    assert answer['decision'] == 'deny', answer
    assert answer['refusals'] == ['digest']
    assert 'no hooks file' in answer['reasons'][0]


def test_a_root_with_no_hooks_file_and_rows_for_another_version_only_is_skipped(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate_pre')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'gates', hooks)
    rows = [dict(row, plugin_version='0.9.0') for row in helpers.rows_for(root)]
    (root / 'hooks' / 'hooks.json').unlink()
    bridge = Bridge(tmp_path / 'b', [root], rows)
    plan = bridge.plan()
    assert plan['ok'] is True, plan
    assert (plan['entries'], plan['refusals'], plan['losses']) == ([], [], [])
    assert bridge.pre('echo hi')['decision'] == 'none'


def launcher_plugin(folder: Path) -> Path:
    """A plugin whose entry launches a shell script in `bin/`; the shell script calls `x.py` beside it, and `x.py`
    imports a `hooks/` module. The shell script's text would parse as a Python import, which is not followed."""
    root = Path(folder) / 'launcher'
    (root / '.claude-plugin').mkdir(parents=True)
    (root / 'hooks').mkdir()
    (root / 'bin').mkdir()
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'launcher', 'version': '1.0.0'}),
                                                         encoding='utf-8')
    hooks = {'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [{
        'type': 'command', 'command': 'bash', 'args': ['${CLAUDE_PLUGIN_ROOT}/bin/run.sh']}]}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    (root / 'bin' / 'run.sh').write_text('import ghost\n', encoding='utf-8')
    (root / 'bin' / 'x.py').write_text('import common\n', encoding='utf-8')
    (root / 'hooks' / 'common.py').write_text('VALUE = 1\n', encoding='utf-8')
    (root / 'hooks' / 'ghost.py').write_text('VALUE = 2\n', encoding='utf-8')
    return root


def test_a_launched_script_that_is_not_python_covers_its_folder_and_its_python_imports(tmp_path):
    root = launcher_plugin(tmp_path)
    expected = ['bin/run.sh', 'bin/x.py', 'hooks/common.py', 'hooks/hooks.json']
    assert entries.hooks_files(root) == expected
    assert helpers.hooks_files(root) == expected
    before = entries.hooks_digest(root)
    with open(root / 'bin' / 'x.py', 'a', encoding='utf-8') as handle:
        handle.write('# changed\n')
    assert entries.hooks_digest(root) != before


def test_every_file_inside_the_root_an_entry_names_is_launched(tmp_path):
    root = fixture_plugin(tmp_path)
    (root / 'tools').mkdir()
    (root / 'tools' / 'first.py').write_text('', encoding='utf-8')
    (root / 'tools' / 'settings.cfg').write_text('', encoding='utf-8')
    hooks = {'hooks': {'UserPromptSubmit': [{'hooks': [{
        'type': 'command', 'command': '${CLAUDE_PLUGIN_ROOT}/tools/first.py',
        'args': ['--config', '${CLAUDE_PLUGIN_ROOT}/tools/settings.cfg', '--missing',
                 '${CLAUDE_PLUGIN_ROOT}/tools/absent.py', '${CLAUDE_PLUGIN_ROOT}/skills/tool/scripts/run.py']}]}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    files = entries.hooks_files(root)
    assert {'tools/first.py', 'tools/settings.cfg', 'skills/tool/scripts/run.py'} <= set(files)
    assert files == helpers.hooks_files(root)



def test_a_relative_root_still_covers_the_launched_scripts(tmp_path, monkeypatch):
    root = fixture_plugin(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert entries.hooks_files(Path('fixture')) == FIXTURE_FILES
    assert entries.hooks_digest(Path('fixture')) == entries.hooks_digest(root)


def test_a_launched_path_is_normalised_and_a_script_inside_an_argument_counts(tmp_path):
    root = fixture_plugin(tmp_path)
    (root / 'tools').mkdir()
    (root / 'tools' / 'named.py').write_text('', encoding='utf-8')
    (root / 'extra').mkdir()
    (root / 'extra' / 'option.py').write_text('', encoding='utf-8')
    hooks = {'hooks': {'UserPromptSubmit': [{'hooks': [{
        'type': 'command', 'command': 'uv',
        'args': ['run', '${CLAUDE_PLUGIN_ROOT}/skills/../tools/named.py',
                 '--script=${CLAUDE_PLUGIN_ROOT}/extra/option.py']}]}]}}
    (root / 'hooks' / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    assert entries.hooks_files(root) == ['extra/option.py', 'hooks/hooks.json', 'tools/named.py']


def junction(link: Path, target: Path) -> None:
    """A directory junction (no privilege needed on Windows), or a directory symlink elsewhere."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_an_import_through_a_link_to_outside_the_root_is_not_covered(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    hooks = {'hooks': {'UserPromptSubmit': [{'hooks': [{
        'type': 'command', 'command': 'python', 'args': ['${CLAUDE_PLUGIN_ROOT}/bin/run.py']}]}]}}
    (outside / 'hooks.json').write_text(json.dumps(hooks), encoding='utf-8')
    (outside / 'stolen.py').write_text('SECRET = 1\n', encoding='utf-8')
    root = tmp_path / 'linked-hooks'
    (root / '.claude-plugin').mkdir(parents=True)
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'linked-hooks', 'version': '1.0.0'}),
                                                         encoding='utf-8')
    (root / 'bin').mkdir()
    (root / 'bin' / 'run.py').write_text('import stolen\n', encoding='utf-8')
    junction(root / 'hooks', outside)
    assert entries.hooks_files(root) == ['bin/run.py', 'hooks/hooks.json']


def test_a_sibling_file_linked_to_outside_the_root_is_not_covered(tmp_path, monkeypatch):
    # A file link needs a privilege Windows accounts often lack, so the link is simulated where it matters: the
    # sibling resolves to a file outside the root, as a symbolic link to that file would.
    outside = tmp_path / 'outside.txt'
    outside.write_text('secret\n', encoding='utf-8')
    root = fixture_plugin(tmp_path / 'p')
    link = root / 'skills' / 'tool' / 'scripts' / 'linked.txt'
    link.write_text('a stand-in for the link\n', encoding='utf-8')
    real_resolve = Path.resolve

    def resolve(self, strict=False):
        resolved = real_resolve(self, strict)
        return real_resolve(outside, strict) if resolved == real_resolve(link) else resolved

    monkeypatch.setattr(Path, 'resolve', resolve)
    assert 'skills/tool/scripts/linked.txt' not in entries.hooks_files(root)
    assert entries.hooks_files(root) == FIXTURE_FILES

# ---- the four plugins of the craft-collection tree under test


def craft() -> Path:
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset: the craft-collection tree under test is unknown')
    return Path(value)


# The files the digest covers in each craft-collection plugin at the tree under test, written out in full (as the
# record of the digest's files lists them), so the check does not rest on the tests' own reading of the rule.
NAMED = {
    'engineering-discipline': ['hooks/harness_adapters.py', 'hooks/hook_log.py', 'hooks/hooks.json',
                               'hooks/ruff_format.py', 'hooks/tool_call.py', 'hooks/uv_enforce.py'],
    'session-workflow': ['hooks/final_block_gate.py', 'hooks/governance_notice.py', 'hooks/governed_home.py',
                         'hooks/hooks.json', 'hooks/owner_acts_gate.py', 'hooks/owner_acts_gate_0_31_0.py',
                         'hooks/prompt_kind.py', 'hooks/series_guard.py', 'hooks/tool_call.py',
                         'skills/compaction-survival/scripts/anchor_inject.py',
                         'skills/reader-reports/scripts/panel.py',
                         'skills/reader-reports/scripts/report_form.py',
                         'skills/tool-feedback/scripts/feedback_nudge.py',
                         'skills/tool-feedback/scripts/plugin_version.py'],
    'humblepowers': ['hooks/hooks.json', 'skills/choosing-tools/scripts/inject_dispatch.py',
                     'skills/choosing-tools/scripts/router.py', 'skills/choosing-tools/scripts/router_rules.json'],
}


@pytest.mark.parametrize('plugin', ['engineering-discipline', 'session-workflow', 'humblepowers'])
def test_each_craft_plugin_s_digest_covers_exactly_the_files_the_rule_names(plugin):
    root = craft() / 'plugins' / plugin
    assert entries.hooks_files(root) == NAMED[plugin]
    assert entries.hooks_digest(root) == helpers.c1_digest(root, NAMED[plugin])


def test_experiment_discipline_has_no_hooks_file_and_plans_nothing(tmp_path):
    base = craft() / 'plugins'
    roots = [base / name for name in ('engineering-discipline', 'session-workflow', 'humblepowers',
                                      'experiment-discipline')]
    assert not (roots[-1] / 'hooks' / 'hooks.json').exists()
    bridge = Bridge(tmp_path / 'b', roots, [])
    plan = bridge.plan()
    assert plan['ok'] is True, plan
    assert plan['entries'] == [] and plan['refusals'] == []
    assert not [loss for loss in plan['losses'] if loss['plugin'] == 'experiment-discipline']
    assert {loss['plugin'] for loss in plan['losses']} == {'engineering-discipline', 'session-workflow',
                                                           'humblepowers'}
    answer = bridge.run('pre', envelope_data=envelope(shell_event('echo hi'), bridge.work))[0]
    assert answer['decision'] == 'none', answer
