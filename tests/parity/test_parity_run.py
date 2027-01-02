"""The parity replay of the committed adapter against the craft-collection clone: one whole run, read here.

Each listed entry's calls run two ways, directly as the script's own tests run it and through the opencode plugin
under Node, and the run writes one record per entry; these tests read those records against the clone itself, against
the committed records and against the committed list. With `TOOLFRAME_REPLAY_PART` the run makes one part of the replay,
and the tests read that part's records.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.parity.conftest import BRIDGE, PART, RECORD_NAMES, UV, records_of
from toolframe.bridge import allowed, parity
from toolframe.bridge.parity import classes, convert, engine

pytestmark = pytest.mark.committed_list

COUNT_KEYS = {'calls', 'equal', 'listed', *convert.SKIPS}
# The whole replay runs with the wave the committed list's header declares, so it writes exactly the list's records.
LISTED = records_of(PART)


def explain(replay: dict) -> str:
    problems = {name: record.get('problems') for name, record in replay['records'].items()
                if record.get('verdict') != 'pass'}
    return f'exit {replay["code"]}\n{replay["stdout"][-4000:]}\n{replay["stderr"][-4000:]}\n{problems}'


# The one row accepted only beside a live record. Those records never enter the repository, so a machine with no
# `TOOLFRAME_RECORDS` sees that row fail for this reason and no other, and every other row pass.
LIVE = 'engineering-discipline--ruff_format-post-tool-batch.json'
NO_LIVE_RECORD = ["no deciding or output entry of its fixture judged this entry's state in the run, and its acceptance "
                  'check ruff-after-write cites no live record']


def test_the_replay_exits_0_with_one_passing_record_per_listed_entry(replay):
    assert sorted(replay['records']) == LISTED
    verdicts = {name: record['verdict'] for name, record in replay['records'].items()}
    if os.environ.get('TOOLFRAME_RECORDS'):
        assert replay['code'] == 0, explain(replay)
        assert verdicts == dict.fromkeys(LISTED, 'pass')
    else:
        refused = {LIVE: 'fail'} if LIVE in LISTED else {}
        assert verdicts == {**dict.fromkeys(LISTED, 'pass'), **refused}, explain(replay)
        assert all(replay['records'][name]['problems'] == NO_LIVE_RECORD for name in refused), explain(replay)
        assert replay['code'] == len(refused), explain(replay)


def as_beside_its_live_record(name: str, record: dict, committed: dict) -> dict:
    """The record as it would be with the live records the committed ones cite: each entry with an acceptance check names
    its record, which a machine without them leaves out, and only the live row is refused for that."""
    if os.environ.get('TOOLFRAME_RECORDS') or 'acceptance_check' not in committed:
        return record
    assert record['acceptance_check'] == {**committed['acceptance_check'], 'record': None}, name
    record = {**record, 'acceptance_check': committed['acceptance_check']}
    if name == LIVE:
        assert record.pop('problems', None) == NO_LIVE_RECORD and record['verdict'] == 'fail', name
        record['verdict'] = 'pass'
    return record


def test_each_record_is_read_against_the_clone_at_its_commit_and_the_committed_adapter(replay, craft):
    head = subprocess.run(['git', '-C', str(craft), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()
    for name, record in replay['records'].items():
        root = craft / 'plugins' / name.split('--')[0]
        meta = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        assert record['craft_collection_sha'] == head, name
        assert (record['plugin'], record['plugin_version']) == (meta['name'], meta['version']), name
        assert record['hooks_digest'] == helpers.hooks_digest(root), name
        assert (record['opencode_version'], record['table_row']) == ('2.2.5', '2.2.5'), name
        assert record['adapter_digest'] == allowed.adapter_digest(BRIDGE), name


def test_each_record_counts_its_calls_equal_listed_and_each_skip_class(replay):
    for name, record in replay['records'].items():
        counts = record['counts']
        assert set(counts) == COUNT_KEYS, name
        assert all(isinstance(value, int) and value >= 0 for value in counts.values()), (name, counts)
        assert counts['calls'] > 0, name
        assert counts['equal'] + counts['listed'] == counts['calls'], (name, counts)
        assert counts['listed'] == 0 or record['listed_rows'], name
        assert isinstance(record['elapsed_s'], (int, float)) and record['elapsed_s'] > 0, name


def test_the_records_of_one_test_module_share_its_skip_counts(replay):
    """The skipped calls of a module reach no entry, so both records of the module carry the same skip counts."""
    def skips(name: str) -> dict:
        return {k: v for k, v in replay['records'][name]['counts'].items() if k.startswith('skip_')}

    if 'session-workflow--series_guard-pre.json' not in LISTED:
        pytest.skip(f'the part {PART} replays no module with two records')
    assert skips('session-workflow--series_guard-pre.json') == skips('session-workflow--series_guard-post.json')
    assert skips('session-workflow--owner_acts_gate-pre.json') == skips(
        'session-workflow--owner_acts_gate-prompt.json')
    assert sum(skips('session-workflow--series_guard-pre.json').values()) > 0
    assert sum(skips('session-workflow--owner_acts_gate-pre.json').values()) > 0


def test_every_listed_row_of_an_entry_still_differs_and_the_uv_rule_lists_none(replay):
    for name, record in replay['records'].items():
        entry = name[:-len('.json')].replace('--', '/')
        rows = [{k: row[k] for k in ('command', 'direction', 'reason')} for row in parity.LISTED_ROWS
                if row['entry'] == entry]
        assert record['listed_rows'][:len(rows)] == rows, name
        # After the listed rows, one per call a loss row of the entry matched: that row's reason, then the refusal
        # opencode gave the call, which holds the row's sentence.
        losses = [row for row in parity.LOSS_ROWS if row['entry'] == entry]
        lost = record['listed_rows'][len(rows):]

        def matched(row: dict, loss: dict) -> bool:
            head = loss['reason'] + parity.REFUSAL_GIVEN
            return row['reason'].startswith(head) and loss['reason_contains'] in row['reason'][len(head):]

        assert all(row['command'] and any(matched(row, loss) for loss in losses) for row in lost), name
        assert all(any(matched(row, loss) for row in lost) for loss in losses), name
        assert record['counts']['listed'] >= len(rows) + len(lost), name
    if UV in LISTED:
        uv = replay['records'][UV]
        assert uv['counts']['listed'] == 0 and uv['listed_rows'] == []
    for name in ('session-workflow--series_guard-pre.json', 'session-workflow--owner_acts_gate-pre.json'):
        assert name not in LISTED or replay['records'][name]['listed_rows'], name


def without_time(record: dict) -> dict:
    # A run's own id and duration differ from run to run, and so does `accepted_count_change`, which says that this
    # run's counts were accepted beside an earlier record (the run that wrote the committed record had one; a fresh
    # replay beside the same counts has nothing to accept). `cached_from` names the run a reused record came from, and
    # this replay reuses none. Each describes the run, not its result. Everything else is the replay's result.
    return {key: value for key, value in record.items()
            if key not in ('elapsed_s', 'run_id', 'accepted_count_change', 'cached_from')}


RESULT = ['adapter_digest', 'counts', 'craft_collection_sha', 'hooks_digest', 'listed_rows', 'opencode_version',
          'parity_classes', 'plugin', 'plugin_version', 'table_row', 'verdict']


@pytest.mark.parametrize('key', RESULT)
def test_a_difference_in_any_result_of_a_record_is_not_left_out(key):
    folder = BRIDGE / 'allowed' / 'parity'
    for path in sorted(folder.glob('*.json')):
        record = json.loads(path.read_text(encoding='utf-8'))
        changed = {**record, key: [record[key]]}
        assert without_time(changed) != without_time(record), path.name
        missing = {name: value for name, value in record.items() if name != key}
        assert without_time(missing) != without_time(record), path.name
        assert set(without_time(record)) <= {*RESULT, 'acceptance_check'}, path.name


def as_a_whole_run(record: dict, committed: dict, craft: Path, folder: Path) -> dict:
    """A slice's record as the whole run's would be: its counts are exactly its own batches', each call equal."""
    if 'slice' not in record:
        return record
    numbers = itertools.count(1)
    batches, _ = engine.uv_batches(craft, folder, lambda prefix: f'{prefix}_{next(numbers)}')
    which = engine.part_name(PART)[1]
    assert record['slice'] == '/'.join(map(str, which))
    calls = sum(len(batch[2]) for batch in engine.in_slice(batches, which))
    assert record['counts'] == {**dict.fromkeys(committed['counts'], 0), 'calls': calls, 'equal': calls}
    return {**{key: value for key, value in record.items() if key != 'slice'}, 'counts': committed['counts']}


def test_the_committed_records_are_the_ones_this_run_writes(replay, craft, tmp_path):
    committed = {path.name: json.loads(path.read_text(encoding='utf-8'))
                 for path in sorted((BRIDGE / 'allowed' / 'parity').glob('*.json'))}
    assert sorted(committed) == records_of(None)
    different = {}  # every record that differs, each key's committed and written value
    for name in LISTED:
        written = as_beside_its_live_record(name, replay['records'][name], committed[name])
        written = without_time(as_a_whole_run(written, committed[name], craft, tmp_path))
        expected = without_time(committed[name])
        keys = {key for key in {*expected, *written} if expected.get(key) != written.get(key)}
        if keys or set(expected) != set(written):
            different[name] = {key: (expected.get(key), written.get(key)) for key in keys}
    assert different == {}


def test_the_committed_list_holds_one_row_per_record_as_the_hooks_files_write_the_entries(craft):
    data = tomllib.loads((BRIDGE / 'allowed' / 'opencode.toml').read_text(encoding='utf-8'))
    assert (data['schema'], data['harness']) == (1, 'opencode')
    # Every entry of the class table: the hooks files give each row's command fields, the table its types, classes and
    # mark.
    events = {spec.event: [] for spec in classes.ENTRIES.values()}
    expected = []
    for plugin in ('engineering-discipline', 'humblepowers', 'session-workflow'):
        expected += helpers.rows_for(craft / 'plugins' / plugin, events, only=set(classes.ENTRIES))
    for row in expected:
        spec = classes.ENTRIES[row['entry']]
        row.update(types=list(spec.types), parity_classes=list(spec.classes), marks_session=spec.marks_session)
        if spec.acceptance_check:
            row['acceptance_check'] = spec.acceptance_check
    key = (lambda row: row['entry'])
    assert sorted(data['row'], key=key) == sorted(expected, key=key)
    assert sorted(row['parity_record'] for row in data['row']) == RECORD_NAMES


# A drive path, but not the `s:/` of a web address, which the plugins' own tests hold.
HOME_PATH = re.compile(r'[A-Za-z]:[\\/](?<!http:/)(?<!https:/)|/home/|/Users/|AppData|[\\/]tmp[\\/]',
                       re.IGNORECASE)


@pytest.mark.parametrize('text, found', [
    ('https://u:x@example.com', False), ('http://example.com', False),
    (r'C:\\Users\\x', True), ('file:///C:/Users/x', True), ('https://example.com C:/x', True),
    (r'a line\nC:\\Users\\x', True), (r'a line\nc:\\users\\x', True), ('https://example.com c:/x', True),
    ('file:///c:/users/x', True)])
def test_a_web_address_is_no_drive_path_and_a_drive_path_beside_one_is_found(text, found):
    # The texts are a record's raw JSON: a line end in a command is the two characters `\\` and `n`.
    assert bool(HOME_PATH.search(text)) is found


def test_no_record_carries_a_home_path_or_the_machine_s_name(replay):
    names = {value.lower() for value in (os.environ.get('COMPUTERNAME'), os.environ.get('USERNAME'),
                                         os.environ.get('USER')) if value}
    committed = sorted((BRIDGE / 'allowed' / 'parity').glob('*.json'))
    texts = [path.read_text(encoding='utf-8') for path in committed]
    texts += [json.dumps(record) for record in replay['records'].values()]
    for text in texts:
        assert not HOME_PATH.search(text), HOME_PATH.search(text)
        assert not any(name in text.lower() for name in names)
