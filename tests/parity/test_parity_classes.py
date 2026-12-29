"""Each parity class against a stand-in adapter: the fixture plugins' entries (one per class and event, under
`tests/fixtures/parity_plugins/`) pass against a stand-in plugin that keeps the adapter contract, and the entry of a
class fails against a copy of it broken where that class reads (context dropped, wrong source, batch never run, Stop
block not continued, a deny not enforced, a result entry never run). The cache hits on a second run with an unchanged
key, writing a fresh record that names the reused one, and misses after a change to a key input. The list a passing
run writes is accepted by `allowed --check`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BRIDGE = REPO / 'toolframe' / 'bridge'
FIXTURE = REPO / 'tests' / 'fixtures' / 'parity_plugins'
STANDIN = Path(__file__).resolve().parent / 'standin_plugin.js'
ENTRIES = ['parity-gate/decide-pre', 'parity-gate/note-post', 'parity-gate/hint-prompt',
           'parity-gate/start-session-start', 'parity-gate/stop-stop', 'parity-gate/batch-post-tool-batch']
NAMES = sorted(entry.replace('/', '--') + '.json' for entry in ENTRIES)
CLASSES = {'parity-gate/decide-pre': ['decision'], 'parity-gate/note-post': ['state'],
           'parity-gate/hint-prompt': ['output'], 'parity-gate/start-session-start': ['output'],
           'parity-gate/stop-stop': ['output'], 'parity-gate/batch-post-tool-batch': ['state']}
LIVE = 't2-guard-opencode-fixture-batch--1.json'
# Each break: the marker of the stand-in's line, what replaces the line, and the records that must fail.
BREAKS = {
    'context dropped': ('// break: prompt route', '// the prompt route drops the context',
                        ['parity-gate--hint-prompt.json']),
    'session route dropped': ('// break: session route', '// the session route drops the context',
                              ['parity-gate--start-session-start.json']),
    'wrong source': ('// break: source',
                     'await sessionStart(event.sessionID, history.length ? "startup" : "resume", event.messageID);',
                     ['parity-gate--start-session-start.json']),
    'batch never run': ('// break: batch', '// the batch is never run', ['parity-gate--batch-post-tool-batch.json']),
    'stop block not continued': ('// break: stop', '// the Stop block is not continued',
                                 ['parity-gate--stop-stop.json']),
    'deny not enforced': ('// break: deny', '// the deny is not enforced', ['parity-gate--decide-pre.json']),
    'result entry never run': ('// break: post', '// the result entries never run', ['parity-gate--note-post.json']),
}


def needs_tools() -> None:
    if not shutil.which('node'):
        pytest.fail('node is not on PATH: the replay drives the opencode plugin under Node')
    if not shutil.which('uv'):
        pytest.skip('uv is not on PATH: the fixture entries run `uv run`')


def standin(folder: Path, broken: str | None = None) -> Path:
    """A copy of the bridge folder whose plugin is the stand-in adapter, broken by `broken`'s line when named."""
    copy = folder / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__', 'allowed'))
    (copy / 'allowed' / 'parity').mkdir(parents=True)
    (copy / 'allowed' / 'opencode.toml').write_text('schema = 1\nharness = "opencode"\n', encoding='utf-8')
    text = STANDIN.read_text(encoding='utf-8')
    if broken:
        marker, replacement, _ = BREAKS[broken]
        lines = text.splitlines()
        hit = [i for i, line in enumerate(lines) if line.rstrip().endswith(marker)]
        assert len(hit) == 1, f'the stand-in no longer has the line this test breaks ({broken})'
        indent = lines[hit[0]][:len(lines[hit[0]]) - len(lines[hit[0]].lstrip())]
        lines[hit[0]] = indent + replacement
        text = '\n'.join(lines) + '\n'
    (copy / 'opencode' / 'index.js').write_text(text, encoding='utf-8')
    return copy


def records_folder(folder: Path) -> Path:
    records = folder / 'records'
    live = records / 'fx' / LIVE
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text(json.dumps({'probe_id': 't2-guard-opencode-fixture-batch', 'live': True, 'expected': 'allow',
                                'observed': 'allow'}), encoding='utf-8')
    return records


def run_parity(craft: Path, adapter: Path, out: Path, records: Path, *extra: str) -> dict:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TOOLFRAME_RECORDS=str(records))
    started = time.monotonic()
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.bridge.parity', '--craft', str(craft),
                           '--adapter', str(adapter), '--out', str(out), *extra],
                          cwd=REPO, capture_output=True, text=True, encoding='utf-8', env=env, timeout=1800,
                          check=False)
    found = {path.name: json.loads(path.read_text(encoding='utf-8')) for path in sorted(out.glob('*.json'))}
    return {'code': done.returncode, 'stdout': done.stdout, 'stderr': done.stderr, 'records': found,
            'wall_s': time.monotonic() - started}


def explain(result: dict) -> str:
    problems = {name: record.get('problems') for name, record in result['records'].items()
                if record.get('verdict') != 'pass'}
    return f'exit {result["code"]}\n{result["stdout"][-3000:]}\n{result["stderr"][-3000:]}\n{problems}'


@pytest.fixture(scope='module')
def control(tmp_path_factory) -> dict:
    needs_tools()
    folder = tmp_path_factory.mktemp('control')
    adapter = standin(folder)
    records = records_folder(folder)
    result = run_parity(FIXTURE, adapter, folder / 'out', records, '--write')
    result.update(adapter=adapter, records_folder=records, folder=folder)
    return result


def test_every_fixture_entry_passes_against_the_stand_in_that_keeps_the_contract(control):
    assert control['code'] == 0, explain(control)
    assert sorted(control['records']) == NAMES
    for name, record in control['records'].items():
        assert record['verdict'] == 'pass', (name, record.get('problems'))
        assert record['counts']['calls'] > 0, name
        assert record['counts']['equal'] == record['counts']['calls'], name


def test_each_record_carries_its_entry_s_parity_classes_and_its_acceptance_check(control):
    for entry, classes in CLASSES.items():
        record = control['records'][entry.replace('/', '--') + '.json']
        assert record['parity_classes'] == classes, entry
        if entry == 'parity-gate/batch-post-tool-batch':
            assert record['acceptance_check'] == {'name': 'fixture-batch', 'record': LIVE}
        else:
            assert 'acceptance_check' not in record, entry


def test_the_skip_classes_of_a_notebook_edit_and_a_clear_source_are_counted(control):
    counts = control['records']['parity-gate--decide-pre.json']['counts']
    assert counts['skip_notebook'] == 1 and counts['skip_clear'] == 1


def test_the_list_a_passing_run_writes_has_the_new_fields_and_is_accepted_by_the_check(control):
    adapter = control['adapter']
    text = (adapter / 'allowed' / 'opencode.toml').read_text(encoding='utf-8')
    import tomllib
    rows = {row['entry']: row for row in tomllib.loads(text)['row']}
    assert sorted(rows) == sorted(ENTRIES)
    for entry, classes in CLASSES.items():
        assert rows[entry]['parity_classes'] == classes
        assert rows[entry]['marks_session'] is False
    for entry in ('parity-gate/start-session-start', 'parity-gate/stop-stop', 'parity-gate/batch-post-tool-batch'):
        assert rows[entry]['types'] == [], entry
    assert rows['parity-gate/batch-post-tool-batch']['acceptance_check'] == 'fixture-batch'
    # Written with no `--wave`, the header names no wave.
    assert not [line for line in text.splitlines() if line.startswith('#') and 'wave' in line]
    env = dict(os.environ, TOOLFRAME_RECORDS=str(control['records_folder']))
    done = subprocess.run([sys.executable, '-B', '-I', str(adapter / 'allowed.py'), '--check'], capture_output=True,
                          text=True, encoding='utf-8', env=env, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'ok: 6 rows' in done.stdout


@pytest.mark.parametrize('broken', list(BREAKS))
def test_the_entry_of_each_class_fails_against_a_stand_in_broken_where_it_reads(broken, tmp_path, control):
    assert control['code'] == 0, explain(control)
    records = records_folder(tmp_path)
    result = run_parity(FIXTURE, standin(tmp_path, broken), tmp_path / 'out', records, '--no-cache')
    assert result['code'] != 0, explain(result)
    for name in BREAKS[broken][2]:
        # A replay that ended before it wrote its records (stopped from outside, say) is no verdict on the entry.
        assert name in result['records'], f'the replay wrote no record of {name}: {explain(result)}'
        assert result['records'][name]['verdict'] == 'fail', (broken, name)


def test_the_cache_hits_on_a_second_run_and_writes_a_fresh_record_naming_the_reused_one(control, tmp_path):
    assert control['code'] == 0, explain(control)
    craft = tmp_path / 'fixture'
    shutil.copytree(FIXTURE, craft)
    (craft / 'notes.txt').write_text('a file outside every key input\n', encoding='utf-8')
    result = run_parity(craft, control['adapter'], tmp_path / 'out', control['records_folder'])
    assert result['code'] == 0, explain(result)
    for name, record in result['records'].items():
        first = control['records'][name]
        assert record['cached_from']['record'] == name, name
        cited = control['records_folder'] / record['cached_from']['cache_file']
        assert cited.is_file(), name
        assert json.loads(cited.read_text(encoding='utf-8'))['run_id'] == record['cached_from']['run'], name
        assert record['cached_from']['run'] == first['run_id'], name
        assert record['run_id'] != first['run_id'], name
        assert record['craft_collection_sha'] != first['craft_collection_sha'], name
        assert record['counts'] == first['counts'], name


def test_a_run_of_one_entry_reuses_the_record_a_run_of_all_entries_stored(control, tmp_path):
    assert control['code'] == 0, explain(control)
    result = run_parity(FIXTURE, control['adapter'], tmp_path / 'out', control['records_folder'],
                        '--entry', 'parity-gate/hint-prompt')
    assert result['code'] == 0, explain(result)
    record = result['records']['parity-gate--hint-prompt.json']
    assert record['cached_from']['run'] == control['records']['parity-gate--hint-prompt.json']['run_id']


def test_a_state_entry_replayed_alone_is_judged_through_its_fixture_s_decisions_and_outputs(control, tmp_path):
    """The entries its corpus drives run beside it and are judged in the run; only its own record is written."""
    assert control['code'] == 0, explain(control)
    result = run_parity(FIXTURE, control['adapter'], tmp_path / 'out', control['records_folder'], '--no-cache',
                        '--entry', 'parity-gate/note-post')
    assert result['code'] == 0, explain(result)
    assert sorted(result['records']) == ['parity-gate--note-post.json']
    record = result['records']['parity-gate--note-post.json']
    assert record['verdict'] == 'pass' and 'cached_from' not in record
    assert record['counts'] == control['records']['parity-gate--note-post.json']['counts']


def edit_adapter(craft: Path, adapter: Path) -> None:
    path = adapter / 'payload.py'
    path.write_text(path.read_text(encoding='utf-8') + '\n# changed\n', encoding='utf-8')


def edit_plugin_version(craft: Path, adapter: Path) -> None:
    path = craft / 'plugins' / 'parity-gate' / '.claude-plugin' / 'plugin.json'
    path.write_text(path.read_text(encoding='utf-8').replace('"1.0.0"', '"1.0.1"'), encoding='utf-8')


def edit_hooks(craft: Path, adapter: Path) -> None:
    path = craft / 'plugins' / 'parity-gate' / 'hooks' / 'note.py'
    path.write_text(path.read_text(encoding='utf-8') + '\n', encoding='utf-8')


def edit_corpus(craft: Path, adapter: Path) -> None:
    path = craft / 'parity_cases.json'
    path.write_text(path.read_text(encoding='utf-8') + '\n', encoding='utf-8')


@pytest.mark.parametrize('change', [edit_adapter, edit_plugin_version, edit_hooks, edit_corpus])
def test_the_cache_misses_after_a_change_to_a_key_input(change, control, tmp_path):
    assert control['code'] == 0, explain(control)
    craft = tmp_path / 'fixture'
    shutil.copytree(FIXTURE, craft)
    adapter = tmp_path / 'bridge'
    shutil.copytree(control['adapter'], adapter, ignore=shutil.ignore_patterns('__pycache__'))
    change(craft, adapter)
    result = run_parity(craft, adapter, tmp_path / 'out', control['records_folder'])
    assert result['code'] == 0, explain(result)
    assert all('cached_from' not in record for record in result['records'].values())
