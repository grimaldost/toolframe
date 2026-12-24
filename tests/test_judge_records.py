"""The judgement of a whole records folder (`python -m probes.record judge`): every cell, case, row and rep once,
one toolframe commit, the candidate's code, the reps agreeing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from probes import record

SHA = '1' * 40
OTHER = '2' * 40
LABELS = {'opencode': ['case1', 'case2', 'case3-row1', 'case3-row1-control'], 'claude': ['case1', 'case2']}
STEPS = ('uv-rule', 'variables')


def wanted(reps: int = 3) -> dict[str, record.Wanted]:
    return record.expected_records('t1', reps=reps, refusal_labels=LABELS, path='typed', e2e_steps=STEPS,
                                   real_step='skill-script-real', bytecode_probe='bytecode-patch')


def no_check(data, **kwargs) -> list[str]:
    return []


def put(folder: Path, probe: str, rep: int, **fields) -> None:
    data = {'probe_id': probe, 'rep_id': rep, 'verdict': 'pass', 'toolframe_sha': SHA, 'toolframe_dirty': False,
            'craft_collection_dirty': False} | fields
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{probe}--{rep}.json').write_text(json.dumps(data), encoding='utf-8')


def complete(folder: Path, reps: int = 3) -> None:
    for probe, want in wanted(reps).items():
        for rep in want.exact or (1,):
            extra = {}
            if '-case3-' in probe:
                extra = {'case': 3, 'control': probe.endswith('-control'), 'outcome': 'n/a', 'exit_code': None}
            elif '-refusal-' in probe:
                extra = {'case': int(probe[-1])}
            elif want.kind == 'guard':
                extra = {'guard_cell': 'x', 'observed': 'deny'}
            put(folder, probe, rep, **extra)


def judge(folder: Path, **kwargs) -> dict[str, list[str]]:
    return record.judge_folder(folder, records_root=folder.parent, wanted=wanted(kwargs.pop('reps', 3)), prefix='t1',
                               check=kwargs.pop('check', no_check), **kwargs)


def test_the_expected_set_names_every_cell_case_row_and_rep():
    found = wanted()
    assert found['t1-refusal-opencode-typed-shell-subagent-case3-row1-control'].exact == (1, 2, 3)
    assert found['t1-refusal-claude-typed-PowerShell-subagent-case2'].exact == (1, 2, 3)
    assert 't1-refusal-claude-typed-Bash-main-case3-row1' not in found
    assert found['t1-guard-claude-owner-acts-deny'].kind == 'guard'
    assert found['t1-guard-opencode-guard-near-miss'].exact is None
    assert 't1-guard-claude-guard-near-miss' not in found
    assert found['t1-guard-claude-home-shell'].kind == 'guard'
    assert found['t1-subagent-writes'].kind == 'guard'
    assert found['t1-e2e-variables-mutation'].kind == 'mutation'
    assert 't1-e2e-skill-script-real-mutation' not in found
    assert found['t1-bytecode-patch'].exact == (1,)


def test_a_complete_folder_passes(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    out = judge(folder)
    assert out['missing'] == [] and out['extra'] == [] and out['problems'] == []
    assert out['shas'] == [SHA]


def test_a_folder_with_one_record_of_each_kind_names_what_is_missing(tmp_path):
    folder = tmp_path / 't1'
    put(folder, 't1-refusal-opencode-typed-bash-main-case1', 1, case=1)
    put(folder, 't1-refusal-opencode-typed-bash-main-case3-row1', 1, case=3, control=False, outcome='n/a')
    put(folder, 't1-guard-opencode-owner-acts-deny', 1, guard_cell='owner-acts-deny', observed='deny')
    put(folder, 't1-e2e-uv-rule', 1)
    out = judge(folder)
    assert 't1-refusal-opencode-typed-bash-main-case1 rep 2' in out['missing']
    assert 't1-refusal-opencode-typed-bash-main-case2 rep 1' in out['missing']
    assert 't1-refusal-opencode-typed-shell-subagent-case3-row1-control rep 3' in out['missing']
    assert 't1-refusal-claude-typed-Bash-main-case1 rep 1' in out['missing']
    assert 't1-guard-opencode-series-guard rep 1' in out['missing']
    assert 't1-e2e-uv-rule-mutation rep 1' in out['missing']
    assert 't1-bytecode-patch rep 1' in out['missing']
    assert 't1-guard-opencode-owner-acts-deny rep 1' not in out['missing']


def test_a_rep_past_the_set_or_a_probe_the_set_does_not_name_is_extra(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    put(folder, 't1-refusal-opencode-typed-bash-main-case1', 4, case=1)
    put(folder, 't1-guard-opencode-no-such-cell', 1)
    put(folder, 't1-latency-opencode-all-plugins-typed', 1, verdict='inconclusive')
    out = judge(folder)
    assert out['extra'] == ['t1-guard-opencode-no-such-cell--1.json', 't1-refusal-opencode-typed-bash-main-case1--4.json']
    assert out['not_judged'] == ['t1-latency-opencode-all-plugins-typed--1.json']
    assert out['problems'] == []


def test_a_guard_cell_with_a_gap_in_its_reps_is_missing_that_rep(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    put(folder, 't1-guard-claude-home-shell', 3, guard_cell='claude-home-shell', observed='deny')
    out = judge(folder)
    assert out['missing'] == ['t1-guard-claude-home-shell rep 2']


def test_reps_that_disagree_are_a_problem(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    probe = 't1-refusal-opencode-typed-shell-main-case3-row1'
    (folder / f'{probe}--2.json').unlink()
    put(folder, probe, 2, case=3, control=False, outcome='setting', exit_code=1)
    out = judge(folder)
    assert any(p.startswith(f'{probe}: its reps disagree') for p in out['problems']), out['problems']


def test_a_record_that_did_not_pass_or_is_invalid_is_a_problem(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-e2e-uv-rule--1.json').unlink()
    put(folder, 't1-e2e-uv-rule', 1, verdict='fail')
    out = judge(folder, check=lambda data, **kwargs: ['exit: 4'] if data['probe_id'] == 't1-e2e-variables' else [])
    assert 't1-e2e-uv-rule--1.json: verdict: fail, not pass' in out['problems']
    assert 't1-e2e-variables--1.json: exit: 4' in out['problems']


def test_a_record_without_both_dirty_flags_false_is_a_problem(tmp_path):
    # A refusal record of Claude Code carries no live field, so the record check does not ask it for the flags;
    # the folder's judgement asks every record of the set.
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-refusal-claude-typed-Bash-main-case1--1.json').unlink()
    put(folder, 't1-refusal-claude-typed-Bash-main-case1', 1, case=1, toolframe_dirty=None)
    (folder / 't1-e2e-uv-rule--1.json').unlink()
    put(folder, 't1-e2e-uv-rule', 1, craft_collection_dirty=True)
    out = judge(folder)
    assert any(p.startswith('t1-refusal-claude-typed-Bash-main-case1--1.json: toolframe_dirty:') for p in out['problems'])
    assert any(p.startswith('t1-e2e-uv-rule--1.json: craft_collection_dirty:') for p in out['problems'])


def test_records_of_two_toolframe_commits_are_a_problem(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-e2e-uv-rule--1.json').unlink()
    put(folder, 't1-e2e-uv-rule', 1, toolframe_sha=OTHER)
    out = judge(folder)
    assert any(p.startswith('toolframe_sha: the records name more than one commit') for p in out['problems'])


def test_a_commit_whose_code_differs_from_the_candidate_s_is_refused(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    asked = []

    def differs(sha, candidate):
        asked.append((sha, candidate))
        return True

    out = judge(folder, candidate=OTHER, differs=differs)
    assert asked == [(SHA, OTHER)]
    assert any('differs from the candidate' in p for p in out['problems'])
    assert judge(folder, candidate=OTHER, differs=lambda sha, candidate: False)['problems'] == []
    assert judge(folder, candidate=SHA[:7], differs=differs)['problems'] == []


def test_the_candidate_check_reads_toolframe_and_probes_in_git(tmp_path):
    import subprocess

    repo = tmp_path / 'repo'
    repo.mkdir()

    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    git('init', '-q')
    git('config', 'user.email', 'probe@example.invalid')
    git('config', 'user.name', 'probe')
    for folder, name in (('toolframe', 'a.py'), ('probes', 'b.py'), ('tests', 'c.py')):
        (repo / folder).mkdir()
        (repo / folder / name).write_text('x\n', encoding='utf-8')
    git('add', '-A')
    git('commit', '-q', '-m', 'one')
    first = git('rev-parse', 'HEAD')
    (repo / 'tests' / 'c.py').write_text('y\n', encoding='utf-8')
    git('commit', '-q', '-am', 'tests only')
    tests_only = git('rev-parse', 'HEAD')
    (repo / 'probes' / 'b.py').write_text('y\n', encoding='utf-8')
    git('commit', '-q', '-am', 'probes')
    probes_changed = git('rev-parse', 'HEAD')
    differs = record.git_differs(repo)
    assert differs(first, tests_only) is False
    assert differs(first, probes_changed) is True


# The names of a sample folder holding one record of each kind (one refusal cell's first rep, one guard cell of
# each family, the end-to-end set): the command must refuse it and name what is missing.
SAMPLE = (
    't1-bytecode-patch--1', 't1-e2e-anchor-command--1', 't1-e2e-anchor-command-mutation--1', 't1-e2e-output-style--1',
    't1-e2e-output-style-mutation--1', 't1-e2e-owner-acts-file--1', 't1-e2e-owner-acts-file-mutation--1',
    't1-e2e-owner-acts-shell--1', 't1-e2e-owner-acts-shell-mutation--1', 't1-e2e-series-gate--1',
    't1-e2e-series-gate-mutation--1', 't1-e2e-skill-loaded--1', 't1-e2e-skill-loaded-mutation--1',
    't1-e2e-skill-script-real--1', 't1-e2e-skills-listed--1', 't1-e2e-skills-listed-mutation--1',
    't1-e2e-uv-rule--1', 't1-e2e-uv-rule-mutation--1', 't1-e2e-variables--1', 't1-e2e-variables-mutation--1',
    't1-guard-claude-home-shell--1', 't1-guard-claude-owner-acts-deny--1', 't1-guard-code-config-dir--1',
    't1-guard-opencode-guard-opencode-db--1', 't1-guard-opencode-launcher-config-watch--1',
    't1-guard-opencode-owner-acts-deny--1', 't1-refusal-claude-typed-Bash-main-case1--1',
    't1-refusal-claude-typed-Bash-main-case2--1', 't1-refusal-claude-typed-run--1',
    't1-refusal-opencode-typed-bash-main-case1--1', 't1-refusal-opencode-typed-bash-main-case2--1',
    't1-refusal-opencode-typed-bash-main-case3-row1--1', 't1-refusal-opencode-typed-bash-main-case3-row1-control--1',
    't1-refusal-opencode-typed-run--1', 't1-subagent-writes--1',
)


def test_the_command_refuses_a_folder_of_one_record_of_each_kind_and_names_what_is_missing(tmp_path, monkeypatch,
                                                                                           capsys):
    folder = tmp_path / 'records' / 't1'
    for name in SAMPLE:
        probe, _, rep = name.rpartition('--')
        put(folder, probe, int(rep), **({'cells': ['bash-main']} if probe.endswith('-run') else {}))
    monkeypatch.delenv('TOOLFRAME_RECORDS', raising=False)
    assert record.judge_main([str(folder)]) == 1
    out = capsys.readouterr().out
    for line in ('missing: t1-refusal-opencode-typed-bash-main-case1 rep 2',
                 'missing: t1-refusal-opencode-typed-bash-main-case3-row8-control rep 1',
                 'missing: t1-refusal-opencode-typed-shell-subagent-case2 rep 3',
                 'missing: t1-refusal-claude-typed-PowerShell-main-case1 rep 1',
                 'missing: t1-guard-opencode-series-guard rep 1',
                 'missing: t1-guard-claude-series-guard rep 1',
                 'missing: t1-guard-opencode-guard-near-miss rep 1',
                 'missing: t1-subagent-claude-home-closed rep 1'):
        assert line in out, line
    assert 'missing: t1-e2e-uv-rule rep 1' not in out
    assert 'missing: t1-bytecode-patch rep 1' not in out
    assert out.rstrip().splitlines()[-1].endswith(SHA)


@pytest.mark.parametrize('argv', [[], ['other']])
def test_the_module_names_its_one_command(argv):
    import subprocess
    import sys

    repo = Path(record.__file__).resolve().parents[1]
    proc = subprocess.run([sys.executable, '-B', '-m', 'probes.record', *argv], cwd=repo, capture_output=True,
                          text=True, check=False)
    assert proc.returncode == 2 and 'usage: python -m probes.record judge' in proc.stderr
