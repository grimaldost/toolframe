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


CRAFT = 'a' * 40
ROWS = {'opencode': [1], 'claude': []}


def put(folder: Path, probe: str, rep: int, **fields) -> None:
    data = {'probe_id': probe, 'rep_id': rep, 'verdict': 'pass', 'toolframe_sha': SHA, 'craft_collection_sha': CRAFT,
            'toolframe_dirty': False, 'craft_collection_dirty': False} | fields
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{probe}--{rep}.json').write_text(json.dumps(data), encoding='utf-8')


def put_run(folder: Path, harness: str, *, first_rep: int = 1, reps: int = 3, cells: list[str] | None = None,
            suffix: str = '', written: list[str] | None = None, **fields) -> None:
    """A refusal run record, as the refusal runner writes it: the cells, rows and reps it ran, and the real user's
    opencode database files written during the run."""
    put(folder, f't1-refusal-{harness}-typed-run{suffix}', first_rep, harness=harness, path='typed', reps=reps,
        first_rep=first_rep, cells=cells if cells is not None else record.cells(harness), rows=ROWS[harness],
        observed={'real_opencode_db_written': written or []}, **fields)


def complete(folder: Path, reps: int = 3, runs: bool = True) -> None:
    if runs:
        for harness in LABELS:
            put_run(folder, harness, reps=reps)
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
    mutated = {probe for probe, want in found.items() if want.kind == 'mutation' and '-guard-' in probe}
    assert mutated == {f't1-guard-opencode-{cell}-mutation' for cell in record.GUARD_CELLS_FLOOR}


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


def test_a_floor_cell_with_no_mutation_record_is_missing_it(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-guard-opencode-dispatch-hint-mutation--1.json').unlink()
    assert judge(folder)['missing'] == ['t1-guard-opencode-dispatch-hint-mutation rep 1']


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
    assert judge(folder, candidate=SHA, differs=differs)['problems'] == []


@pytest.mark.parametrize('candidate', ['1', SHA[:7], SHA[:39], 'AB' * 20, SHA + '1'])
def test_a_candidate_that_is_not_a_full_commit_sha_is_refused(tmp_path, candidate):
    # A prefix such as "1" used to match every commit starting with 1 and skip the code comparison.
    folder = tmp_path / 't1'
    complete(folder)
    out = judge(folder, candidate=candidate, differs=lambda sha, cand: False)
    assert any(p.startswith('candidate:') and '40' in p for p in out['problems']), out['problems']


@pytest.mark.parametrize('candidate', ['1', 'f' * 40])
def test_the_command_refuses_a_candidate_that_does_not_name_a_commit(tmp_path, monkeypatch, capsys, candidate):
    folder = tmp_path / 'records' / 't1'
    complete(folder)
    monkeypatch.delenv('TOOLFRAME_RECORDS', raising=False)
    assert record.judge_main([str(folder), '--candidate', candidate]) == 2
    assert '--candidate' in capsys.readouterr().err


def test_records_of_two_craft_collection_commits_are_a_problem(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-refusal-opencode-typed-bash-main-case1--2.json').unlink()
    put(folder, 't1-refusal-opencode-typed-bash-main-case1', 2, case=1, craft_collection_sha='b' * 40)
    out = judge(folder)
    assert any(p.startswith('craft_collection_sha: the records name more than one commit') for p in out['problems'])


def test_a_folder_without_a_refusal_run_record_fails_naming_it(tmp_path):
    # The real opencode database check of a refusal run lives only in its run record: a run that stopped after its
    # last case record and never wrote the run record must not pass.
    folder = tmp_path / 't1'
    complete(folder)
    (folder / 't1-refusal-opencode-typed-run--1.json').unlink()
    out = judge(folder)
    assert any(line.startswith('t1-refusal-opencode-typed-run ') for line in out['missing']), out['missing']
    assert not any(line.startswith('t1-refusal-claude-typed-run ') for line in out['missing'])
    assert out['problems'] == []


def test_a_folder_with_no_run_record_at_all_fails_for_each_harness(tmp_path):
    folder = tmp_path / 't1'
    complete(folder, runs=False)
    out = judge(folder)
    for harness in ('opencode', 'claude'):
        assert any(line.startswith(f't1-refusal-{harness}-typed-run ') for line in out['missing']), out['missing']


def test_run_records_that_leave_a_rep_or_a_cell_uncovered_fail(tmp_path):
    folder = tmp_path / 't1'
    complete(folder, runs=False)
    put_run(folder, 'opencode', reps=2)
    put_run(folder, 'claude', cells=record.cells('claude')[1:])
    out = judge(folder)
    assert any(line.startswith('t1-refusal-opencode-typed-run ') and 'rep 3' in line for line in out['missing'])
    first = record.cells('claude')[0]
    assert any(line.startswith('t1-refusal-claude-typed-run ') and first in line for line in out['missing'])


def test_run_records_that_together_cover_the_set_pass(tmp_path):
    # A lost rep made again alone with --first-rep writes its own run record beside the full run's.
    folder = tmp_path / 't1'
    complete(folder, runs=False)
    put_run(folder, 'opencode', reps=2)
    put_run(folder, 'opencode', first_rep=3, reps=1)
    for cell in record.cells('claude'):
        put_run(folder, 'claude', cells=[cell], suffix=f'-{cell}', first_rep=1, reps=3)
    out = judge(folder)
    assert out['missing'] == [] and out['extra'] == [] and out['problems'] == []


def test_a_run_record_that_names_a_written_real_database_file_does_not_cover(tmp_path):
    folder = tmp_path / 't1'
    complete(folder, runs=False)
    put_run(folder, 'opencode', written=['opencode.db-wal'])
    put_run(folder, 'claude')
    out = judge(folder)
    assert any(p.startswith('t1-refusal-opencode-typed-run--1.json: real_opencode_db_written')
               for p in out['problems']), out['problems']
    assert any(line.startswith('t1-refusal-opencode-typed-run ') for line in out['missing'])


def test_a_failed_run_record_left_beside_a_re_made_rep_says_to_move_it_to_superseded(tmp_path):
    folder = tmp_path / 't1'
    complete(folder)
    put_run(folder, 'opencode', first_rep=3, reps=1)
    (folder / 't1-refusal-opencode-typed-run--1.json').unlink()
    put_run(folder, 'opencode', verdict='fail')
    out = judge(folder)
    line = next(p for p in out['problems'] if p.startswith('t1-refusal-opencode-typed-run--1.json: verdict: fail'))
    assert 'superseded/' in line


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


def test_the_command_takes_a_candidate_that_names_a_commit(tmp_path, monkeypatch, capsys):
    import subprocess

    repo = Path(record.__file__).resolve().parents[1]
    head = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False)
    if head.returncode != 0:
        pytest.skip('the tree is not a git checkout')
    folder = tmp_path / 'records' / 't1'
    put(folder, 't1-e2e-uv-rule', 1)
    monkeypatch.delenv('TOOLFRAME_RECORDS', raising=False)
    assert record.judge_main([str(folder), '--candidate', head.stdout.strip()]) == 1
    assert capsys.readouterr().err == ''
