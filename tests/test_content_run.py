"""The content probes' driver: the local bare repository, the evidence it merges, the verdict rules, and the command
lines it builds. No harness runs here."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from probes import record
from probes.content import analysis, run


def git(*args: str, cwd: Path) -> str:
    done = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


# ---- the local bare repository the Git install probe installs from


def test_a_repository_holds_the_package_in_a_subfolder_and_its_commit_is_what_a_specifier_pins(tmp_path):
    repo = run.make_repo(tmp_path / 'git')
    assert len(repo.sha) == 40
    assert git('--git-dir', str(repo.bare), 'rev-parse', 'HEAD', cwd=tmp_path) == repo.sha
    listed = git('--git-dir', str(repo.bare), 'ls-tree', '-r', '--name-only', 'HEAD', cwd=tmp_path).splitlines()
    assert f'{run.SUBFOLDER}/package.json' in listed
    assert f'{run.SUBFOLDER}/skills/probe-skill/SKILL.md' in listed
    spec = repo.specifier()
    assert analysis.specifier_problems(spec) == []
    assert spec.endswith(f'::path:{run.SUBFOLDER}')
    assert repo.specifier('main').endswith(f'#main::path:{run.SUBFOLDER}')


def test_a_commit_added_later_moves_the_branch_of_the_bare_repository_and_not_the_first_commit(tmp_path):
    repo = run.make_repo(tmp_path / 'git')
    second = run.add_commit(repo)
    assert second != repo.sha and len(second) == 40
    assert git('--git-dir', str(repo.bare), 'rev-parse', 'main', cwd=tmp_path) == second
    assert git('--git-dir', str(repo.bare), 'cat-file', '-t', repo.sha, cwd=tmp_path) == 'commit'


def test_the_repository_makes_no_remote_and_carries_the_probe_identity_only(tmp_path):
    repo = run.make_repo(tmp_path / 'git')
    assert git('--git-dir', str(repo.bare), 'remote', cwd=tmp_path) == ''
    author = git('--git-dir', str(repo.bare), 'log', '-1', '--format=%an <%ae>', cwd=tmp_path)
    assert author == 'toolframe probe <probe@example.invalid>'


# ---- evidence and verdicts


def test_merged_evidence_keeps_one_path_as_a_string_and_several_as_a_list():
    merged = run.merge_evidence([{'stub_log': 'a/1.jsonl', 'environment': 'a/e.json'}, {'stub_log': 'b/2.jsonl'}])
    assert merged == {'stub_log': ['a/1.jsonl', 'b/2.jsonl'], 'environment': 'a/e.json'}
    assert run.merge_evidence([]) == {}
    again = run.merge_evidence([{'stub_log': 'a/1.jsonl'}, {'stub_log': 'a/1.jsonl'}])
    assert again == {'stub_log': 'a/1.jsonl'}


def test_a_probe_passes_when_no_problem_was_found_and_fails_with_them_when_one_was():
    assert run.verdict_of([]) == ('pass', [])
    assert run.verdict_of(['a', 'b']) == ('fail', ['a', 'b'])
    assert run.verdict_of(['a'], inconclusive='the URL was refused') == ('inconclusive', ['a'])
    assert run.verdict_of([], inconclusive='x') == ('inconclusive', [])


def test_a_group_of_sessions_fails_on_a_write_to_the_real_database_or_on_a_request_to_another_host():
    ok = {'written': []}
    assert run.session_problems('s1', exit_code=0, foreign=[], db=ok) == []
    assert run.session_problems('s1', exit_code=1, foreign=[], db=ok) == ['s1: the harness exited 1']
    assert run.session_problems('s1', exit_code=None, foreign=[], db=ok) == ['s1: the harness timed out']
    assert run.session_problems('s1', exit_code=0, foreign=['example.org:443'], db=ok) == [
        's1: a request went to another host: [\'example.org:443\']'
    ]
    assert run.session_problems('s1', exit_code=0, foreign=[], db={'written': ['opencode.db']}) == [
        "s1: the real opencode database was written: ['opencode.db']"
    ]


# ---- the real skill roots, read and never written


def test_the_real_skill_roots_are_the_three_the_spec_names_under_the_users_home():
    roots = run.real_skill_roots(Path('C:/Users/me'))
    assert roots == ['C:/Users/me/.claude/skills', 'C:/Users/me/.config/opencode/skills', 'C:/Users/me/.agents/skills']


def test_a_snapshot_of_the_skill_roots_changes_when_a_skill_file_does(tmp_path):
    root = tmp_path / 'skills'
    (root / 'a').mkdir(parents=True)
    (root / 'a' / 'SKILL.md').write_text('one', encoding='utf-8')
    before = run.snapshot_skill_roots([str(root), str(tmp_path / 'absent')])
    assert list(before) == [(root / 'a' / 'SKILL.md').as_posix()]
    assert run.snapshot_skill_roots([str(root)]) == before
    (root / 'a' / 'SKILL.md').write_text('two, longer', encoding='utf-8')
    (root / 'b').mkdir()
    (root / 'b' / 'SKILL.md').write_text('new', encoding='utf-8')
    after = run.snapshot_skill_roots([str(root)])
    assert run.snapshot_changes(before, after) == sorted([(root / 'a' / 'SKILL.md').as_posix(), (root / 'b' / 'SKILL.md').as_posix()])
    assert run.snapshot_changes(before, before) == []


# ---- command lines


def test_a_run_command_carries_the_permission_setting_and_an_agent_goes_before_the_prompt():
    plain = run.run_argv('go')
    assert plain[:3] == ['run', '--standalone', '--auto']
    assert plain[-1] == 'go'
    assert '--agent' not in plain
    with_agent = run.run_argv('go', agent='probe-agent')
    assert with_agent[-3:] == ['--agent', 'probe-agent', 'go']
    assert record.permission_setting('opencode') in ' '.join(plain)


def test_a_refusal_of_the_url_is_told_from_a_failure_of_the_install():
    assert run.url_refused('Error: the file:// protocol is not allowed')
    assert run.url_refused('git clone refused: file: URLs are disabled')
    assert not run.url_refused('Plugin target must be an npm registry package or Git package specifier')
    assert not run.url_refused('')


def test_an_install_is_installed_when_it_exited_zero_and_loaded_refused_when_the_url_was_and_failed_otherwise():
    assert run.install_outcome(exit_code=0, loaded=True, text='') == 'installed'
    assert run.install_outcome(exit_code=0, loaded=False, text='') == 'failed'
    assert run.install_outcome(exit_code=1, loaded=False, text='file: URLs are disabled') == 'refused'
    assert run.install_outcome(exit_code=1, loaded=False, text='boom') == 'failed'
    assert run.install_outcome(exit_code=None, loaded=False, text='') == 'failed'


# ---- the server's password never reaches the evidence


def test_the_environment_kept_as_evidence_hides_the_server_password():
    env = {'OPENCODE_SERVER_PASSWORD': 'secret-value', 'HOME': 'C:/h', 'STUB_API_KEY': 'stub-not-a-key'}
    kept = run.evidence_env(env)
    assert kept['OPENCODE_SERVER_PASSWORD'] == '<server-password>'
    assert kept['HOME'] == 'C:/h'
    assert 'secret-value' not in json.dumps(kept)


# ---- the question each probe answers has a probe id and a record


def test_the_probes_are_the_six_questions_of_the_section_in_its_order():
    assert run.PROBES == (
        'p2-listing', 'p2-double-load', 'p2-git-install', 'p2-local-install', 'p2-update-check', 'p2-resources',
    )


@pytest.mark.parametrize('probe', run.PROBES)
def test_every_probe_has_a_method_that_runs_it(probe):
    assert callable(getattr(run.Content, run.METHODS[probe]))


# ---- the double-load record cites the control's skill list, and the others apart from it


def test_the_double_load_record_cites_the_control_list_as_the_skill_list_and_the_others_under_another_key():
    kept = {
        'claude-root-and-skills-config': 'pr02/sessions/b/skill-list.json',
        'claude-root-only': 'pr02/sessions/a/skill-list.json',
        'claude-root-and-entry': 'pr02/sessions/c/skill-list.json',
    }
    cited = run.double_load_evidence(kept)
    assert cited['skill_list'] == 'pr02/sessions/a/skill-list.json'
    assert cited['skill_list_conditions'] == ['pr02/sessions/b/skill-list.json', 'pr02/sessions/c/skill-list.json']
    assert run.double_load_evidence({'claude-root-and-entry': 'x.json'}) == {'skill_list_conditions': ['x.json']}
    assert run.double_load_evidence({}) == {}


# ---- a harness writes inside its own test home and probe root only


def make_content(tmp_path: Path, monkeypatch) -> run.Content:
    """A driver over temporary folders, whose sessions can be opened without a harness binary."""
    probe_root = tmp_path / 'probe-root' / 'pr02'
    records = tmp_path / 'records'
    for folder in (probe_root, records):
        folder.mkdir(parents=True)
    monkeypatch.setenv('TOOLFRAME_PYTHON', (tmp_path / 'python.exe').as_posix())
    monkeypatch.setattr(run.homes, 'copy_uv', lambda dest, environ=None: Path(dest))
    content = run.Content.__new__(run.Content)
    content.settings = run.homes.Settings(
        craft_collection=tmp_path / 'craft', probe_root=probe_root, records=records,
        claude_bin=tmp_path / 'claude.exe', opencode_bin=tmp_path / 'opencode.exe', python=tmp_path / 'python.exe',
    )
    content.run_dir = probe_root / 'content-run'
    content.out = records / 'pr02'
    return content


def test_the_entry_in_the_harness_writes_its_report_inside_the_probe_root_and_not_in_the_records(tmp_path, monkeypatch):
    content = make_content(tmp_path, monkeypatch)
    sess = content.open('where-it-writes')
    try:
        report = Path(sess.env['TOOLFRAME_PROBE_OUT'])
        assert report == sess.report
        assert analysis.under(report.as_posix(), sess.folder.as_posix())
        assert analysis.under(report.as_posix(), content.settings.probe_root.as_posix())
        assert not analysis.under(report.as_posix(), content.settings.records.as_posix())
        assert not list(content.settings.records.rglob('report'))
    finally:
        sess.stub.stop()


def test_what_the_entry_reported_is_copied_into_the_evidence_folder_under_the_records(tmp_path, monkeypatch):
    content = make_content(tmp_path, monkeypatch)
    sess = content.open('copied')
    try:
        sess.report.mkdir(parents=True)
        (sess.report / 'setup.json').write_text('{"entry": true}\n', encoding='utf-8')
        target = content.collect(sess, 'run')
        assert target == sess.evidence / 'run-report'
        assert (target / 'setup.json').read_text(encoding='utf-8') == '{"entry": true}\n'
        assert analysis.under(target.as_posix(), content.settings.records.as_posix())
    finally:
        sess.stub.stop()


# ---- the update answer names the installed copies as well as what the commands printed


def test_an_update_answer_gives_the_check_states_the_list_versions_the_other_output_and_the_installed_copies():
    copies = {'before_update': [{'folder': 'c/1/node_modules/p', 'holds': False}],
              'after_update': [{'folder': 'c/1/node_modules/p', 'holds': False},
                               {'folder': 'c/2/node_modules/p', 'holds': True}]}
    steps = {
        'loaded': {'server_ready': True, 'session': True},
        'second_commit': 'abc',
        'check': {'exit': 0, 'output': 'x', 'list': [], 'check': [{'id': 'p', 'version': 'v1', 'state': 'current'}]},
        'list_after_update': {'exit': 0, 'output': 'y', 'check': [], 'list': [{'id': 'p', 'version': 'v0', 'source': ''}]},
        'update': {'exit': 0, 'output': 'updated p', 'list': [], 'check': []},
    }
    answer = run.update_answer({'steps': steps, 'installed': copies})
    assert answer == {
        'installed_copies': copies,
        'check': ['current'],
        'list_after_update': ['v0'],
        'update': 'updated p',
    }
