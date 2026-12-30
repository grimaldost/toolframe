"""The list's check, `python -m toolframe.bridge.allowed --check`, on the committed list and on fixture copies."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.bridge.helpers import BRIDGE, REPO, c1_digest, python, write_list

ADAPTER = ['runner.py', 'bridge_plan.py', 'datafolder.py', 'entries.py', 'payload.py', 'shell_rule.py', 'canary.py',
           'patch_text.py', 'paths.py',
           'guard/__init__.py', 'guard/code.py', 'guard/env_files.py', 'guard/gitread.py', 'guard/lexers.py',
           'guard/rules.py',
           'guard/shell.py',
           'status.py', 'content.py', 'events/__init__.py', 'events/shared.py', 'events/pre.py', 'events/post.py',
           'events/prompt.py',
           'events/session_start.py', 'events/stop.py', 'events/batch.py', 'tables/opencode.toml',
           'opencode/index.js', 'opencode/content.js', 'opencode/lib/runner_call.js', 'opencode/lib/roots.js',
           'opencode/lib/launch.js', 'opencode/events/pre.js', 'opencode/events/post.js', 'opencode/events/prompt.js',
           'opencode/events/session.js', 'opencode/events/idle.js', 'opencode/events/context.js',
           'opencode/events/batch.js']
CRAFT = 'a' * 40


def check(folder: Path, records: Path | None = None) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key != 'TOOLFRAME_RECORDS'}
    if records is not None:
        env['TOOLFRAME_RECORDS'] = str(records)
    return subprocess.run([python(), '-I', str(folder / 'allowed.py'), '--check'], capture_output=True, text=True,
                          encoding='utf-8', timeout=60, env=env)


def table_row(version: str = '2.2.5') -> dict:
    """The committed type table's row for `version`, read from the file itself."""
    table = tomllib.loads((BRIDGE / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    return next(row for row in table['version'] if row['opencode'] == version)


def record(row: dict, adapter_digest: str, **changes) -> dict:
    data = {'craft_collection_sha': CRAFT, 'plugin': row['plugin'], 'plugin_version': row['plugin_version'],
            'hooks_digest': row['hooks_digest'], 'opencode_version': '2.2.5',
            'table_row': table_row(),
            'adapter_digest': adapter_digest,
            'counts': {'calls': 10, 'equal': 9, 'listed': 1, 'skip_file_tool': 0, 'skip_unreadable': 0,
                       'skip_no_session': 0, 'skip_background': 0, 'skip_foreign_tool': 0},
            'listed_rows': [{'command': 'x', 'direction': 'opencode denies', 'reason': 'two dialects'}],
            'elapsed_s': 1.5, 'parity_classes': list(row['parity_classes']), 'verdict': 'pass'}
    if row.get('acceptance_check'):
        data['acceptance_check'] = {'name': row['acceptance_check'],
                                    'record': f't2-guard-opencode-{row["acceptance_check"]}--1.json'}
    data.update(changes)
    return data


def row(plugin: str, entry: str, digest: str) -> dict:
    return {'entry': f'{plugin}/{entry}-pre', 'plugin': plugin, 'plugin_version': '1.0.0', 'hooks_digest': digest,
            'event': 'PreToolUse', 'matcher': 'Bash|PowerShell', 'command': 'uv',
            'args': ['run', '--no-project', '--', 'python', '${CLAUDE_PLUGIN_ROOT}/hooks/' + entry + '.py'],
            'types': ['shell'], 'parity_record': f'{plugin}--{entry}-pre.json', 'parity_classes': ['decision'],
            'marks_session': False}


class Fixture:
    """A copy of the bridge folder with an adapter file per name, two rows and their passing records."""

    def __init__(self, tmp_path: Path) -> None:
        self.folder = tmp_path / 'bridge'
        shutil.copytree(BRIDGE, self.folder, ignore=shutil.ignore_patterns('__pycache__'))
        (self.folder / 'opencode').mkdir(exist_ok=True)
        (self.folder / 'opencode' / 'index.js').write_text('// a stand-in plugin file\n', encoding='utf-8')
        self.digest = c1_digest(self.folder, ADAPTER)
        self.rows = [row('alpha', 'uv_enforce', '1' * 64), row('beta', 'series_guard', '2' * 64)]
        self.records = {r['parity_record']: record(r, self.digest) for r in self.rows}

    def write(self) -> Fixture:
        write_list(self.folder / 'allowed' / 'opencode.toml', self.rows)
        parity = self.folder / 'allowed' / 'parity'
        if parity.exists():
            shutil.rmtree(parity)
        parity.mkdir(parents=True)
        for name, data in self.records.items():
            (parity / name).write_text(json.dumps(data, indent=2), encoding='utf-8')
        return self


@pytest.mark.committed_list
def test_the_committed_list_checks_0():
    done = subprocess.run([python(), '-B', '-m', 'toolframe.bridge.allowed', '--check'], cwd=REPO,
                          capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_an_empty_list_in_a_copy_checks_0_with_its_adapter_file_absent(tmp_path):
    folder = tmp_path / 'bridge'
    shutil.copytree(BRIDGE, folder, ignore=shutil.ignore_patterns('__pycache__'))
    write_list(folder / 'allowed' / 'opencode.toml', [])
    (folder / 'opencode' / 'index.js').unlink(missing_ok=True)
    assert not (folder / 'opencode' / 'index.js').exists()
    done = check(folder)
    assert done.returncode == 0 and 'empty' in done.stdout


def test_a_consistent_fixture_checks_0(tmp_path):
    done = check(Fixture(tmp_path).write().folder)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_adapter_digest_is_the_rule_over_the_listed_files(tmp_path):
    fixture = Fixture(tmp_path)
    from toolframe.bridge import allowed
    assert allowed.adapter_digest(fixture.folder) == fixture.digest
    assert tuple(allowed.ADAPTER_FILES) == tuple(ADAPTER)


def fails(fixture: Fixture, *needles: str) -> str:
    done = check(fixture.write().folder)
    assert done.returncode != 0, done.stdout
    for needle in needles:
        assert needle in done.stdout + done.stderr, (needle, done.stdout)
    return done.stdout


def test_a_row_with_no_record_fails(tmp_path):
    fixture = Fixture(tmp_path)
    del fixture.records['beta--series_guard-pre.json']
    fails(fixture, 'beta--series_guard-pre.json')


def test_a_row_whose_record_did_not_pass_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.records['beta--series_guard-pre.json']['verdict'] = 'fail'
    fails(fixture, 'beta--series_guard-pre.json')


def test_a_row_whose_record_names_another_plugin_version_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.records['alpha--uv_enforce-pre.json']['plugin_version'] = '0.9.0'
    fails(fixture, 'alpha', '0.9.0')


def test_a_row_whose_record_names_another_hooks_digest_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.records['alpha--uv_enforce-pre.json']['hooks_digest'] = '3' * 64
    fails(fixture, 'alpha', '3' * 64)


@pytest.mark.parametrize('field, value', [('craft_collection_sha', 'b' * 40), ('opencode_version', '2.2.6'),
                                          ('adapter_digest', 'c' * 64)])
def test_rows_whose_records_disagree_fail(tmp_path, field, value):
    fixture = Fixture(tmp_path)
    fixture.records['beta--series_guard-pre.json'][field] = value
    fails(fixture, field)


def test_an_adapter_file_edited_after_the_records_fails(tmp_path):
    fixture = Fixture(tmp_path).write()
    with open(fixture.folder / 'payload.py', 'a', encoding='utf-8') as handle:
        handle.write('# edited\n')
    fails(fixture, 'adapter')


def test_an_adapter_file_absent_makes_the_digest_unreadable_and_fails(tmp_path):
    fixture = Fixture(tmp_path).write()
    (fixture.folder / 'opencode' / 'index.js').unlink()
    fails(fixture, 'opencode/index.js')


def test_a_record_missing_a_fixed_field_fails(tmp_path):
    fixture = Fixture(tmp_path)
    del fixture.records['alpha--uv_enforce-pre.json']['counts']['skip_background']
    fails(fixture, 'skip_background')


def prompt_row(plugin: str, entry: str, digest: str) -> dict:
    data = row(plugin, entry, digest)
    data.update(entry=f'{plugin}/{entry}-prompt', event='UserPromptSubmit', matcher='', types=[],
                parity_record=f'{plugin}--{entry}-prompt.json', parity_classes=['state'], marks_session=True)
    return data


def with_prompt_row(fixture: Fixture) -> Fixture:
    extra = prompt_row('beta', 'owner_acts_gate', '2' * 64)
    fixture.rows.append(extra)
    fixture.records[extra['parity_record']] = record(extra, fixture.digest)
    return fixture


def test_a_consistent_fixture_with_a_prompt_row_and_no_types_checks_0(tmp_path):
    done = check(with_prompt_row(Fixture(tmp_path)).write().folder)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_row_naming_another_entry_s_record_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['parity_record'] = 'beta--series_guard-pre.json'
    fails(fixture, 'alpha/uv_enforce-pre', 'alpha--uv_enforce-pre.json')


@pytest.mark.parametrize('name', ['../alpha--uv_enforce-pre.json', 'sub/alpha--uv_enforce-pre.json'])
def test_a_row_whose_record_is_not_a_plain_file_name_fails(tmp_path, name):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['parity_record'] = name
    (fixture.folder / 'allowed' / 'sub').mkdir(parents=True, exist_ok=True)
    (fixture.folder / 'allowed' / 'sub' / 'alpha--uv_enforce-pre.json').write_text(
        json.dumps(fixture.records['alpha--uv_enforce-pre.json']), encoding='utf-8')
    (fixture.folder / 'allowed' / 'alpha--uv_enforce-pre.json').write_text(
        json.dumps(fixture.records['alpha--uv_enforce-pre.json']), encoding='utf-8')
    fails(fixture, 'alpha/uv_enforce-pre', 'parity_record')


def test_a_row_whose_entry_id_gives_a_record_name_outside_the_parity_folder_fails(tmp_path):
    """An entry id with a backslash `..` names, on Windows, a record outside allowed/parity/; the check refuses it."""
    fixture = Fixture(tmp_path)
    outside = row('demo\\..\\..\\outside', 'gate', '4' * 64)
    assert outside['entry'] == 'demo\\..\\..\\outside/gate-pre'
    assert outside['parity_record'] == 'demo\\..\\..\\outside--gate-pre.json'
    fixture.rows.append(outside)
    fixture.write()
    passing = record(outside, fixture.digest)
    (fixture.folder / 'allowed' / 'parity' / outside['parity_record']).write_text(json.dumps(passing),
                                                                                  encoding='utf-8')
    if os.name == 'nt':
        assert (fixture.folder / 'allowed' / 'outside--gate-pre.json').is_file()
    done = check(fixture.folder)
    assert done.returncode != 0, done.stdout
    assert 'demo\\..\\..\\outside/gate-pre' in done.stdout, done.stdout
    assert 'plain file name' in done.stdout, done.stdout


@pytest.mark.parametrize('types', [[], ['Shell'], ['shell', 'file.write'], [3]])
def test_a_tool_row_whose_types_are_not_profiles_of_the_table_fails(tmp_path, types):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['types'] = types
    fails(fixture, 'alpha/uv_enforce-pre', 'types')


def test_a_tool_row_typing_shell_and_file_modify_checks_0(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['types'] = ['shell', 'file.modify']
    fixture.records[fixture.rows[0]['parity_record']] = record(fixture.rows[0], fixture.digest)
    done = check(fixture.write().folder)
    assert done.returncode == 0, done.stdout


def test_a_prompt_row_with_types_fails(tmp_path):
    fixture = with_prompt_row(Fixture(tmp_path))
    fixture.rows[-1]['types'] = ['shell']
    fails(fixture, 'beta/owner_acts_gate-prompt', 'types')


def test_a_row_whose_types_are_not_a_list_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['types'] = 'shell'
    fails(fixture, 'types')


def test_a_record_whose_table_row_is_not_the_table_s_fails(tmp_path):
    fixture = Fixture(tmp_path)
    changed = table_row()
    changed['known'] = [name for name in changed['known'] if name != 'read']
    fixture.records['alpha--uv_enforce-pre.json']['table_row'] = changed
    fails(fixture, 'alpha/uv_enforce-pre', 'table_row')


def test_records_that_name_the_table_row_by_its_version_check_0(tmp_path):
    fixture = Fixture(tmp_path)
    for data in fixture.records.values():
        data['table_row'] = '2.2.5'
    done = check(fixture.write().folder)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_list_with_a_prompt_row_whose_records_name_the_table_row_by_its_version_checks_0(tmp_path):
    fixture = with_prompt_row(Fixture(tmp_path))
    for data in fixture.records.values():
        data['table_row'] = '2.2.5'
    done = check(fixture.write().folder)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize('value', ['2.2.6', '', None, 225, ['2.2.5'], {'opencode': '2.2.5'}])
def test_a_record_whose_table_row_names_no_row_of_its_version_fails(tmp_path, value):
    fixture = Fixture(tmp_path)
    fixture.records['alpha--uv_enforce-pre.json']['table_row'] = value
    fails(fixture, 'alpha/uv_enforce-pre', 'table_row')


def test_records_of_a_version_with_no_table_row_fail(tmp_path):
    fixture = Fixture(tmp_path)
    for data in fixture.records.values():
        data['opencode_version'] = '9.9.9'
    fails(fixture, '9.9.9')


def test_a_crlf_copy_of_the_adapter_files_keeps_the_digest(tmp_path):
    fixture = Fixture(tmp_path).write()
    for name in ADAPTER:
        path = fixture.folder / name
        path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
    done = check(fixture.folder)
    assert done.returncode == 0, done.stdout


# ---- the parity classes, the acceptance check and the session mark


def event_row(plugin: str, entry: str, digest: str, event: str, suffix: str, classes: list[str],
              check_name: str | None = None) -> dict:
    data = row(plugin, entry, digest)
    data.update(entry=f'{plugin}/{entry}-{suffix}', event=event, matcher='', types=[],
                parity_record=f'{plugin}--{entry}-{suffix}.json', parity_classes=classes)
    if check_name:
        data['acceptance_check'] = check_name
    return data


def live_records(tmp_path: Path, *names: str) -> Path:
    records = tmp_path / 'records'
    for name in names:
        path = records / 'fx' / f't2-guard-opencode-{name}--1.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'live': True, 'expected': 'allow', 'observed': 'allow'}), encoding='utf-8')
    return records


def with_session_rows(fixture: Fixture) -> Fixture:
    for extra in (event_row('beta', 'anchor_inject', '2' * 64, 'SessionStart', 'session-start', ['output'],
                            'anchor-reinjection'),
                  event_row('beta', 'final_block_gate', '2' * 64, 'Stop', 'stop', ['output'], 'final-block-advice'),
                  event_row('alpha', 'ruff_format', '1' * 64, 'PostToolBatch', 'post-tool-batch', ['state'],
                            'ruff-after-write')):
        fixture.rows.append(extra)
        fixture.records[extra['parity_record']] = record(extra, fixture.digest)
    return fixture


CHECKS = ('anchor-reinjection', 'final-block-advice', 'ruff-after-write')


def test_rows_of_session_start_stop_and_batch_with_no_types_and_their_checks_pass(tmp_path):
    fixture = with_session_rows(with_prompt_row(Fixture(tmp_path))).write()
    done = check(fixture.folder, live_records(tmp_path, *CHECKS))
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'ok: 6 rows' in done.stdout


@pytest.mark.parametrize('suffix', ['session-start', 'stop', 'post-tool-batch'])
def test_a_session_start_stop_or_batch_row_with_types_fails(tmp_path, suffix):
    fixture = with_session_rows(Fixture(tmp_path))
    target = next(r for r in fixture.rows if r['entry'].endswith('-' + suffix))
    target['types'] = ['shell']
    fails_with(fixture, live_records(tmp_path, *CHECKS), target['entry'], 'types')


def fails_with(fixture: Fixture, records: Path | None, *needles: str) -> str:
    done = check(fixture.write().folder, records)
    assert done.returncode != 0, done.stdout
    for needle in needles:
        assert needle in done.stdout, (needle, done.stdout)
    return done.stdout


def test_a_row_without_parity_classes_fails(tmp_path):
    fixture = Fixture(tmp_path)
    del fixture.rows[0]['parity_classes']
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'parity_classes')


@pytest.mark.parametrize('classes', [[], ['verdict'], ['state', 'output'], ['decision', 'decision'], 'decision'])
def test_a_row_whose_classes_are_not_drawn_from_the_three_in_order_fails(tmp_path, classes):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['parity_classes'] = classes
    fixture.records['alpha--uv_enforce-pre.json']['parity_classes'] = classes
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'parity_classes')


def test_a_row_whose_classes_differ_from_its_record_s_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.records['alpha--uv_enforce-pre.json']['parity_classes'] = ['output']
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'parity_classes')


def test_a_record_without_parity_classes_fails(tmp_path):
    fixture = Fixture(tmp_path)
    del fixture.records['alpha--uv_enforce-pre.json']['parity_classes']
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'parity_classes')


def test_a_row_whose_acceptance_check_s_record_names_no_live_record_fails(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path))
    fixture.records['beta--final_block_gate-stop.json']['acceptance_check']['record'] = None
    fails_with(fixture, live_records(tmp_path, *CHECKS), 'beta/final_block_gate-stop', 'acceptance_check')


def test_a_row_whose_acceptance_check_s_record_is_marked_not_live_fails(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path))
    records = live_records(tmp_path, *CHECKS)
    path = records / 'fx' / 't2-guard-opencode-final-block-advice--1.json'
    path.write_text(json.dumps({'live': False}), encoding='utf-8')
    fails_with(fixture, records, 'beta/final_block_gate-stop', 'acceptance_check')


@pytest.mark.parametrize('cited', ['t2-guard-opencode-final-block-advice--1-mutation.json',
                                   't2-guard-opencode-final-block-advice.txt',
                                   'fx-guard-opencode-final-block-advice--1.json',
                                   'fx/t2-guard-opencode-final-block-advice--1.json'])
def test_a_row_whose_acceptance_check_s_record_is_not_a_live_record_file_name_fails(tmp_path, cited):
    fixture = with_session_rows(Fixture(tmp_path))
    fixture.records['beta--final_block_gate-stop.json']['acceptance_check']['record'] = cited
    fails_with(fixture, live_records(tmp_path, *CHECKS), 'beta/final_block_gate-stop', 'acceptance_check')


def test_a_cited_live_record_the_records_folder_does_not_hold_fails(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path))
    fails_with(fixture, live_records(tmp_path, 'anchor-reinjection', 'ruff-after-write'),
               'beta/final_block_gate-stop', 'acceptance_check')


def test_a_cited_live_record_whose_observed_differs_from_its_expected_fails(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path))
    records = live_records(tmp_path, *CHECKS)
    path = records / 'fx' / 't2-guard-opencode-final-block-advice--1.json'
    path.write_text(json.dumps({'live': True, 'expected': 'allow', 'observed': 'deny'}), encoding='utf-8')
    fails_with(fixture, records, 'beta/final_block_gate-stop', 'acceptance_check')


def test_a_cited_live_record_with_an_observed_decision_and_no_expected_one_passes(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path)).write()
    records = live_records(tmp_path, *CHECKS)
    path = records / 'fx' / 't2-guard-opencode-final-block-advice--1.json'
    path.write_text(json.dumps({'probe_id': 't2-guard-opencode-final-block-advice', 'verdict': 'pass',
                                'observed': 'allow'}), encoding='utf-8')
    done = check(fixture.folder, records)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_cited_live_record_file_name_is_read_by_its_form_alone_with_no_records_folder(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path)).write()
    done = check(fixture.folder)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_record_whose_acceptance_check_names_another_check_fails(tmp_path):
    fixture = with_session_rows(Fixture(tmp_path))
    fixture.records['beta--final_block_gate-stop.json']['acceptance_check'] = {
        'name': 'dispatch-hint', 'record': 't2-guard-opencode-dispatch-hint--1.json'}
    fails_with(fixture, live_records(tmp_path, *CHECKS, 'dispatch-hint'), 'beta/final_block_gate-stop',
               'acceptance_check')


def test_a_record_with_an_acceptance_check_its_row_does_not_name_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.records['alpha--uv_enforce-pre.json']['acceptance_check'] = {
        'name': 'x', 'record': 't2-guard-opencode-x--1.json'}
    fails_with(fixture, live_records(tmp_path, 'x'), 'alpha/uv_enforce-pre', 'acceptance_check')


@pytest.mark.parametrize('value', ['yes', 1, None])
def test_a_row_whose_marks_session_is_not_a_boolean_fails(tmp_path, value):
    fixture = Fixture(tmp_path)
    if value is None:
        del fixture.rows[0]['marks_session']
    else:
        fixture.rows[0]['marks_session'] = value
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'marks_session')


def test_a_tool_row_that_marks_the_session_fails(tmp_path):
    fixture = Fixture(tmp_path)
    fixture.rows[0]['marks_session'] = True
    fails_with(fixture, None, 'alpha/uv_enforce-pre', 'marks_session')


def test_records_that_mix_cache_hits_from_an_earlier_candidate_with_fresh_runs_pass(tmp_path):
    fixture = with_prompt_row(Fixture(tmp_path))
    hit = fixture.records['alpha--uv_enforce-pre.json']
    hit['run_id'] = 'run-now'
    hit['cached_from'] = {'record': 'alpha--uv_enforce-pre.json', 'run': 'run-earlier'}
    for name in ('beta--series_guard-pre.json', 'beta--owner_acts_gate-prompt.json'):
        fixture.records[name]['run_id'] = 'run-now'
    done = check(fixture.write().folder)
    assert done.returncode == 0, done.stdout + done.stderr
