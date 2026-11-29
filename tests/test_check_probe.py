"""tools/check_probe.py: what it rejects and what it accepts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from probes import record
from tests.helpers import HEAD, complete_record, refusal_record, save
from tools import check_probe

REPO = Path(__file__).resolve().parents[1]


def errors(root: Path, data: dict, version_of=None) -> list[str]:
    return record.validate(data, records_root=root, version_of=version_of, pinned_head=HEAD)


def test_accepts_a_complete_record(records_root):
    assert errors(records_root, complete_record(records_root)) == []


@pytest.mark.parametrize('field', record.FIELDS)
def test_rejects_a_missing_field(records_root, field):
    data = complete_record(records_root)
    del data[field]
    assert any(field in e for e in errors(records_root, data))


def test_every_record_carries_sixteen_fields():
    assert len(record.FIELDS) == 16


@pytest.mark.parametrize('verdict', ['ok', 'PASS', '', None, 'skipped'])
def test_rejects_a_verdict_outside_the_three(records_root, verdict):
    data = complete_record(records_root, verdict=verdict)
    assert any('verdict' in e for e in errors(records_root, data))


def test_rejects_a_missing_evidence_file(records_root):
    data = complete_record(records_root)
    data['evidence_paths']['stub_log'] = 'pr01/sessions/s1/absent.jsonl'
    assert any('absent.jsonl' in e for e in errors(records_root, data))


def test_rejects_an_empty_evidence_file(records_root):
    data = complete_record(records_root)
    (records_root / data['evidence_paths']['stub_log']).write_text('', encoding='utf-8')
    assert any('empty' in e for e in errors(records_root, data))


def test_rejects_an_absolute_evidence_path(records_root):
    data = complete_record(records_root)
    data['evidence_paths']['stub_log'] = str(records_root / data['evidence_paths']['stub_log'])
    assert any('relative' in e for e in errors(records_root, data))


def test_rejects_no_evidence_at_all(records_root):
    data = complete_record(records_root, evidence_paths={})
    assert any('evidence' in e for e in errors(records_root, data))


def test_rejects_a_version_other_than_the_pinned_target(records_root):
    data = complete_record(records_root, harness_version='2.1.317')
    assert any('pinned' in e for e in errors(records_root, data))


def test_rejects_a_version_other_than_the_binarys(records_root, tmp_path):
    binary = tmp_path / 'claude.exe'
    binary.write_bytes(b'x')
    data = complete_record(records_root, binary_path=binary.as_posix())
    found = errors(records_root, data, version_of=lambda path: '2.1.300')
    assert any('--version' in e for e in found)
    assert errors(records_root, data, version_of=lambda path: '2.1.316') == []


def test_rejects_a_binary_path_that_is_not_a_file_when_binaries_are_checked(records_root, tmp_path):
    data = complete_record(records_root, binary_path=(tmp_path / 'absent' / 'claude.exe').as_posix())
    found = errors(records_root, data, version_of=lambda path: '2.1.316')
    assert any('binary_path' in e and 'not found' in e for e in found)
    assert errors(records_root, data, version_of=None) == []


def test_rejects_another_permission_setting_on_a_session_record(records_root):
    data = complete_record(records_root, permission_setting='--allowedTools Bash')
    assert any('permission' in e for e in errors(records_root, data))


def test_rejects_na_permission_on_a_session_record(records_root):
    data = complete_record(records_root, permission_setting='n/a')
    assert any('permission' in e for e in errors(records_root, data))


def test_rejects_na_setting_on_a_record_that_names_no_invocation(records_root):
    for invocation in ('n/a', '', '   '):
        data = complete_record(records_root, permission_setting='n/a', invocation=invocation)
        assert any('invocation' in e for e in errors(records_root, data)), invocation


def test_accepts_na_setting_on_a_record_that_names_its_invocation(records_root):
    data = complete_record(
        records_root,
        permission_setting='n/a',
        invocation='C:/Users/me/bin/claude-2.1.316.exe --version',
    )
    assert errors(records_root, data) == []


def test_rejects_a_setting_on_a_record_that_drives_no_session(records_root):
    data = complete_record(
        records_root, invocation='C:/Users/me/bin/claude-2.1.316.exe --version'
    )
    assert any('permission' in e for e in errors(records_root, data))


def test_opencode_setting(records_root):
    data = complete_record(
        records_root,
        harness='opencode',
        harness_version='2.2.5',
        binary_path='C:/Users/me/bin/opencode-2.2.5.exe',
        permission_setting='run --standalone --auto',
        invocation='C:/Users/me/bin/opencode-2.2.5.exe run --standalone --auto --format json x',
    )
    assert errors(records_root, data) == []
    data['permission_setting'] = 'run --standalone'
    assert any('permission' in e for e in errors(records_root, data))


def test_accepts_a_refusal_record_whose_pip_is_the_shim(records_root):
    assert errors(records_root, refusal_record(records_root)) == []


def test_accepts_the_shim_as_git_bash_prints_it(records_root):
    data = refusal_record(records_root)
    path = data['resolved_pip_path']
    data['resolved_pip_path'] = '/' + path[0].lower() + path[2:]
    assert errors(records_root, data) == []


def test_rejects_a_refusal_record_whose_pip_is_not_the_shim(records_root, tmp_path):
    real = tmp_path / 'Scripts' / 'pip.exe'
    real.parent.mkdir()
    real.write_bytes(b'MZ')
    for path in (real.as_posix(), 'n/a', '/tmp/x/shim/pip', 'C:/Users/me/missing/pip'):
        data = refusal_record(records_root, resolved_pip_path=path)
        assert any('shim' in e for e in errors(records_root, data)), path


def test_rejects_a_pip_file_that_does_more_than_append(records_root):
    data = refusal_record(records_root)
    shim = Path(data['resolved_pip_path'])
    shim.write_bytes(shim.read_bytes() + b'exec /usr/bin/pip "$@"\n')
    assert any('shim' in e for e in errors(records_root, data))


def test_case_three_may_resolve_no_pip(records_root):
    data = refusal_record(
        records_root,
        probe_id='p1-refusal-claude-x-Bash-main-case3-row1',
        case=3,
        row=1,
        column='baseline',
        control=False,
        outcome='launch',
        exit_code=65,
        resolved_pip_path='n/a',
    )
    assert errors(records_root, data) == []


def test_rejects_a_craft_collection_sha_off_the_pinned_head(records_root):
    for sha in ('833b56', '1234567', 'not-hex'):
        data = complete_record(records_root, craft_collection_sha=sha)
        assert any('craft_collection_sha' in e for e in errors(records_root, data)), sha


def test_rejects_a_failed_refusal_record_without_a_cause(records_root):
    data = refusal_record(records_root, verdict='fail')
    assert any('cause' in e for e in errors(records_root, data))
    stub = data['evidence_paths']['stub_log']
    data['cause'] = f'the tool was absent from the request, see {stub}'
    assert errors(records_root, data) == []


def test_rejects_a_file_named_for_another_record(records_root, monkeypatch):
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(records_root))
    data = complete_record(records_root)
    path = records_root / 'pr01' / 'other--1.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    assert check_probe.check_file(path, version_of=None, pinned_head=HEAD) == ['file name: other--1.json is not p1-smoke-claude-test-proxy--1.json']


def test_the_checker_reads_the_harness_of_a_binary(monkeypatch):
    monkeypatch.setenv('TOOLFRAME_OPENCODE_BIN', 'C:/Users/me/bin/oc.exe')
    assert check_probe.harness_of_binary('C:/Users/me/bin/oc.exe') == 'opencode'
    assert check_probe.harness_of_binary('C:/Users/me/bin/opencode-2.2.5.exe') == 'opencode'
    assert check_probe.harness_of_binary('C:/Users/me/bin/claude-2.1.316.exe') == 'claude'


def test_cli_exit_codes(records_root, monkeypatch):
    good = save(records_root, complete_record(records_root))
    bad = complete_record(records_root, probe_id='p1-bad', verdict='maybe')
    bad_path = save(records_root, bad)
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(records_root))
    args = ['--no-binary-check', '--no-ancestry-check', '--pinned-head', HEAD]
    assert check_probe.main([str(good), *args]) == 0
    assert check_probe.main([str(bad_path), *args]) == 1
    assert check_probe.main([str(good), str(bad_path), *args]) == 1


def test_cli_runs_as_a_script(records_root):
    good = save(records_root, complete_record(records_root))
    proc = subprocess.run(
        [sys.executable, '-B', str(REPO / 'tools' / 'check_probe.py'), str(good)]
        + ['--no-binary-check', '--no-ancestry-check', '--pinned-head', HEAD],
        capture_output=True,
        text=True,
        env={**os.environ, 'TOOLFRAME_RECORDS': str(records_root)},
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
