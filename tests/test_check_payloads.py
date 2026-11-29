"""The payload check: each committed payload file against the raw recording its record cites, on synthetic files."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from probes.recorder import check_payloads

REPO = Path(__file__).resolve().parents[1]
NAMES = ['--name', 'me', '--name', 'DESKTOP-X1']
RAW = {
    'session_id': '00000000-0000-4000-8000-000000000001',
    'cwd': 'C:\\Users\\me\\AppData\\Local\\Temp\\probes\\pr04\\run\\s1\\work',
    'hook_event_name': 'PreToolUse',
    'tool_input': {'command': 'pip install requests'},
    'env': {'NUMBER_OF_PROCESSORS': '8', 'COMPUTERNAME': 'DESKTOP-X1', 'OS': 'Windows_NT',
            'TEMP': 'C:\\Users\\me\\AppData\\Local\\Temp\\probes\\pr04\\run\\s1\\home\\tmp'},
    'args': ['-c', 'echo'],
}
SCRUBBED = {
    'session_id': '<session-id>',
    'cwd': '<cwd>',
    'hook_event_name': 'PreToolUse',
    'tool_input': {'command': 'pip install requests'},
    'env': {'NUMBER_OF_PROCESSORS': '<processor-count>', 'COMPUTERNAME': '<machine-value>', 'OS': 'Windows_NT',
            'TEMP': '<test-home>\\tmp'},
    'args': ['-c', 'echo'],
}


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')
    return path


def recorded(tmp_path: Path, name: str, payload: dict, raw: dict = RAW) -> tuple[Path, Path]:
    """A records folder holding a record of `name` and its raw recording, and a payloads folder holding one payload
    file that cites that record."""
    records, payloads = tmp_path / 'records', tmp_path / 'payloads'
    write(records / 'pr04' / 'sessions' / name / 'recording.json', raw)
    write(records / 'pr04' / f'{name}--1.json',
          {'probe_id': name, 'evidence_paths': {'recording': f'pr04/sessions/{name}/recording.json'}})
    write(payloads / 'claude-code-2.1.316' / f'{name}.json',
          {'payload': payload, 'command': 'pip install requests', 'record': f'pr04/{name}--1.json'})
    return records, payloads


def run(capsys, records: Path, payloads: Path) -> tuple[int, list[str]]:
    code = check_payloads.main(['--records', str(records), '--payloads', str(payloads), *NAMES])
    return code, capsys.readouterr().out.splitlines()


# ---- the rule


def test_the_rule_accepts_a_payload_that_replaces_exactly_the_listed_values():
    assert check_payloads.departures(RAW, SCRUBBED, ['me', 'DESKTOP-X1']) == []


def test_the_rule_catches_a_kept_listed_value_and_a_changed_other_value():
    raw = {'env': {'NUMBER_OF_PROCESSORS': '8', 'OS': 'Windows_NT', 'TEMP': 'C:\\x'}}
    assert check_payloads.departures(raw, {'env': {'NUMBER_OF_PROCESSORS': '<processor-count>', 'OS': 'Windows_NT',
                                                    'TEMP': '<test-home>\\tmp'}}, []) == []
    kept = check_payloads.departures(raw, raw, [])
    assert any('NUMBER_OF_PROCESSORS' in d for d in kept) and any('TEMP' in d for d in kept)
    changed = check_payloads.departures(raw, {'env': {'NUMBER_OF_PROCESSORS': '<processor-count>', 'OS': '<os>',
                                                      'TEMP': '<machine-path>'}}, [])
    assert changed == [".env.OS: a value of no listed kind differs from the recording ('<os>')"]


def test_the_rule_catches_a_value_that_holds_a_machine_name():
    raw = {'USERNAME': 'me', 'HOST': 'DESKTOP-X1'}
    assert check_payloads.departures(raw, raw, ['me', 'DESKTOP-X1']) == [
        '.USERNAME: a value of a listed kind is kept as recorded', '.HOST: a value of a listed kind is kept as recorded']
    assert check_payloads.departures(raw, {'USERNAME': '<machine-value>', 'HOST': '<machine-value>'},
                                     ['me', 'DESKTOP-X1']) == []


def test_the_rule_catches_keys_that_differ_or_change_order_and_lists_that_differ():
    assert check_payloads.departures({'a': '1', 'b': '2'}, {'b': '2', 'a': '1'}, []) == [': the keys differ']
    assert check_payloads.departures({'a': '1'}, {'a': '1', 'c': '3'}, []) == [': the keys differ']
    assert check_payloads.departures({'a': ['1', '2']}, {'a': ['1']}, []) == ['.a: the lists differ']
    assert check_payloads.departures({'a': 1}, {'a': 2}, []) == [
        '.a: a value of no listed kind differs from the recording (2)']


# ---- the files


def test_a_payload_file_that_replaces_exactly_the_listed_values_passes(tmp_path, capsys):
    records, payloads = recorded(tmp_path, 'p4-rec-good', SCRUBBED)
    code, lines = run(capsys, records, payloads)
    assert (code, lines) == (0, ['claude-code-2.1.316/p4-rec-good.json: ok'])


def test_a_payload_file_that_keeps_a_listed_value_fails_on_one_line(tmp_path, capsys):
    kept = json.loads(json.dumps(SCRUBBED))
    kept['env']['NUMBER_OF_PROCESSORS'] = '8'
    kept['session_id'] = RAW['session_id']
    records, payloads = recorded(tmp_path, 'p4-rec-kept', kept)
    code, lines = run(capsys, records, payloads)
    assert code == 1
    assert len(lines) == 1
    assert lines[0].startswith('claude-code-2.1.316/p4-rec-kept.json: ')
    assert '.env.NUMBER_OF_PROCESSORS' in lines[0] and '.session_id' in lines[0]


def test_one_failing_file_fails_the_run_and_every_file_gets_its_line(tmp_path, capsys):
    records, payloads = recorded(tmp_path, 'p4-rec-good', SCRUBBED)
    changed = {**SCRUBBED, 'hook_event_name': 'PostToolUse'}
    recorded(tmp_path, 'p4-rec-changed', changed)
    code, lines = run(capsys, records, payloads)
    assert code == 1
    assert lines[0].startswith('claude-code-2.1.316/p4-rec-changed.json: .hook_event_name')
    assert lines[1] == 'claude-code-2.1.316/p4-rec-good.json: ok'


def test_a_payload_file_whose_record_or_recording_is_missing_fails(tmp_path, capsys):
    records, payloads = recorded(tmp_path, 'p4-rec-gone', SCRUBBED)
    (records / 'pr04' / 'sessions' / 'p4-rec-gone' / 'recording.json').unlink()
    code, lines = run(capsys, records, payloads)
    assert code == 1 and len(lines) == 1 and 'recording' in lines[0]
    (records / 'pr04' / 'p4-rec-gone--1.json').unlink()
    code, lines = run(capsys, records, payloads)
    assert code == 1 and len(lines) == 1 and 'record' in lines[0]
    write(payloads / 'claude-code-2.1.316' / 'p4-rec-gone.json', {'payload': SCRUBBED})
    code, lines = run(capsys, records, payloads)
    assert code == 1 and lines == ['claude-code-2.1.316/p4-rec-gone.json: the file names no record']


def test_no_payload_files_or_no_records_folder_fails(tmp_path, capsys):
    records, payloads = recorded(tmp_path, 'p4-rec-good', SCRUBBED)
    code, lines = run(capsys, records, tmp_path / 'none')
    assert code == 1 and len(lines) == 1 and 'no payload files' in lines[0]
    code = check_payloads.main(['--payloads', str(payloads), *NAMES], environ={})
    assert code == 1
    assert 'TOOLFRAME_RECORDS' in capsys.readouterr().out


def test_the_records_folder_defaults_to_toolframe_records(tmp_path, capsys):
    records, payloads = recorded(tmp_path, 'p4-rec-good', SCRUBBED)
    code = check_payloads.main(['--payloads', str(payloads), *NAMES], environ={'TOOLFRAME_RECORDS': str(records)})
    assert code == 0
    assert capsys.readouterr().out.splitlines() == ['claude-code-2.1.316/p4-rec-good.json: ok']


def test_the_tool_runs_as_a_module(tmp_path):
    records, payloads = recorded(tmp_path, 'p4-rec-good', SCRUBBED)
    proc = subprocess.run(
        [sys.executable, '-B', '-m', 'probes.recorder.check_payloads', '--payloads', str(payloads), *NAMES],
        capture_output=True, text=True, cwd=REPO, env={**os.environ, 'TOOLFRAME_RECORDS': str(records)}, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.splitlines() == ['claude-code-2.1.316/p4-rec-good.json: ok']
