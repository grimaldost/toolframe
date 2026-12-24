"""The guard rules through the runner's `pre`: a refusal names its rule in the answer and in the log line, the rules
run with no listed row typing `shell` or `file.modify`, a real session whose dialect is unknown is refused, and
nothing is refused without `real_guard`."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.bridge.helpers import Bridge, envelope, shell_event

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths')

GIT_BASH = 'C:\\Program Files\\Git\\bin\\bash.exe'
MERGE = "[toolframe bridge] merging and pushing to the default branch stay the owner's"
OUTSIDE = "lies outside the allowed folders (the roots and the session's temporary folder, $TMPDIR): "


def outside_text(path: Path, allowed: Path) -> str:
    """The refusal of a path outside the allowed roots: it names the path as written and the allowed roots."""
    return f'[toolframe bridge] the path {path} {OUTSIDE}{str(allowed).lower()}'


def repository(folder: Path) -> Path:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=str(folder / 'gitconfig'))
    (folder / 'gitconfig').write_text('[user]\n\tname = t\n\temail = t@example.invalid\n', encoding='utf-8')
    repo = folder / 'repo'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True, env=env)
    (repo / 'f.txt').write_text('x\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True, env=env)
    subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-m', 'x'], check=True, env=env)
    return repo


def guarded(tmp_path: Path, **options) -> Bridge:
    bridge = Bridge(tmp_path, [], [], **options)
    return bridge


def pre(bridge: Bridge, event: dict, folder: Path, **kwargs) -> dict:
    return bridge.run('pre', envelope_data=envelope(event, folder, **kwargs))[0]


def test_a_refusal_names_its_rule_in_the_answer_and_the_log_line(tmp_path):
    repo = repository(tmp_path)
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True)
    answer = pre(bridge, shell_event('git push origin main'), repo)
    assert answer['decision'] == 'deny'
    assert 'owner-merge' in answer['refusals'] and MERGE in answer['reasons']
    line = [entry for entry in bridge.log() if entry['command'] == 'pre'][-1]
    assert 'owner-merge' in line['refusals'] and line['decision'] == 'deny'


def test_the_shell_rules_run_with_no_listed_row(tmp_path):
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True)
    answer = pre(bridge, shell_event('claude -p hi'), bridge.work)
    assert answer['decision'] == 'deny' and answer['refusals'] == ['model-clients']


def test_an_unreadable_patch_is_refused_with_no_listed_row(tmp_path):
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True)
    event = {'tool': 'patch', 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'm', 'id': 'c',
             'input': {'patchText': 'not a patch'}}
    assert pre(bridge, event, bridge.work)['decision'] == 'deny'


def test_the_file_arm_refuses_a_write_outside_the_allowed_roots_through_the_runner(tmp_path):
    allowed = tmp_path / 'allowed'
    allowed.mkdir()
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True, allowed_roots=[str(allowed)])
    event = {'tool': 'write', 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'm', 'id': 'c',
             'input': {'path': str(tmp_path / 'elsewhere.txt'), 'content': 'x'}}
    answer = pre(bridge, event, allowed)
    assert answer['decision'] == 'deny' and answer['refusals'] == ['protected-folders']
    assert answer['reasons'] == [outside_text(tmp_path / 'elsewhere.txt', allowed)]
    inside = dict(event, input={'path': str(allowed / 'f.txt'), 'content': 'x'})
    assert pre(bridge, inside, allowed)['decision'] == 'none'


def test_the_shell_arm_refuses_with_the_protected_folders_text(tmp_path):
    allowed = tmp_path / 'allowed'
    allowed.mkdir()
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True, allowed_roots=[str(allowed)])
    answer = pre(bridge, shell_event(f'echo x > "{tmp_path / "elsewhere.txt"}"'), allowed)
    assert answer['refusals'] == ['protected-folders']
    assert answer['reasons'] == [outside_text(tmp_path / 'elsewhere.txt', allowed)]


def test_a_real_session_whose_dialect_is_unknown_is_refused(tmp_path):
    bridge = guarded(tmp_path, real_guard=True, launch_token='0' * 64)
    answer = pre(bridge, shell_event('echo hi'), bridge.work)
    assert answer['decision'] == 'deny' and answer['refusals'] == ['shell-reader']


def test_a_launched_session_reads_the_fixed_dialect(tmp_path):
    bridge = guarded(tmp_path, real_guard=True, launch_token='0' * 64, config_shell='', env_shell=GIT_BASH)
    answer = pre(bridge, shell_event('echo hi'), bridge.work, config_shell='', env_shell=GIT_BASH)
    assert answer['decision'] == 'none'


def test_a_real_call_with_no_shell_inputs_is_refused_even_when_the_options_carry_the_launch_inputs(tmp_path):
    bridge = guarded(tmp_path, real_guard=True, launch_token='0' * 64, config_shell='', env_shell=GIT_BASH)
    answer = pre(bridge, shell_event('echo hi'), bridge.work)
    assert answer['decision'] == 'deny' and answer['refusals'] == ['shell-reader']


def test_the_readme_describes_the_rules_as_catching_mistakes_with_each_rule_and_its_text():
    readme = (Path(__file__).resolve().parents[2] / 'toolframe' / 'bridge' / 'opencode' / 'README.md').read_text(
        encoding='utf-8')
    section = readme.split('## The guard rules', 1)[1].split('\n## ', 1)[0]
    assert 'catch a model\'s mistakes' in section and 'not\nas a promise' in section
    for rule, text in (('owner-merge', MERGE),
                       ('owner-repo', "[toolframe bridge] this repository act is the owner's"),
                       ('owner-credential', "[toolframe bridge] the session's credential and configuration are "
                                            "the owner's"),
                       ('model-clients', "[toolframe bridge] another model client needs the owner's yes")):
        assert f'`{rule}`, `{text}`' in section.replace('\n  ', ' ')
    assert '`protected-folders`' in section


def test_nothing_is_refused_without_the_guard_option(tmp_path):
    repo = repository(tmp_path)
    bridge = guarded(tmp_path, test_no_launcher=True)
    for command in ('git push origin main', 'claude -p hi', 'git push --force origin x', 'gh auth token'):
        assert pre(bridge, shell_event(command), repo)['decision'] == 'none', command


@pytest.mark.parametrize('path', ['Temp:\\x.txt', 'Env:\\x', 'HKCU:\\Software\\x'])
def test_a_drive_or_provider_form_in_a_file_call_is_joined_to_the_agent_folder_and_judged_there(tmp_path, path):
    # the runner joins a path with no drive letter to the agent folder before the file arm sees it, so the file arm
    # judges `<agent folder>\Temp:\x.txt`, not the drive form: inside an allowed root it passes, whatever TEMP is
    allowed = tmp_path / 'allowed'
    allowed.mkdir()
    bridge = guarded(tmp_path, real_guard=True, test_no_launcher=True, allowed_roots=[str(allowed)])
    event = {'tool': 'write', 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'm', 'id': 'c',
             'input': {'path': path, 'content': 'x'}}
    answer = pre(bridge, event, allowed)
    assert answer['decision'] == 'none', answer
    [line] = [entry for entry in bridge.log() if entry.get('type') == 'file.modify']
    assert line['operations'] == [{'kind': 'write', 'path': str(allowed) + '\\' + path}], line
    unknown = bridge.run('pre', envelope_data=envelope(event, ''))[0]
    assert unknown['decision'] == 'deny' and 'the agent folder is unknown' in unknown['reasons'][0], unknown
