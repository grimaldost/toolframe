"""The parts of a whole replay: together they run every call of it, each once, with the whole list in every part."""

from __future__ import annotations

import argparse
import itertools
import json

import pytest

from tests.parity.conftest import BRIDGE, UV, records_of
from tools.suite_part import REPLAYS
from toolframe.bridge.parity import engine


def test_the_parts_write_every_record_and_only_the_uv_rule_s_is_written_by_more_than_one():
    parts = [records_of(part) for part in REPLAYS.values()]
    written = [name for part in parts for name in part]
    assert sorted(set(written)) == records_of(None)
    assert {name for name in written if written.count(name) > 1} == {UV}


def test_the_slices_hold_every_call_of_the_uv_rule_once_and_as_many_as_the_committed_record(craft, tmp_path):
    numbers = itertools.count(1)
    batches, failed = engine.uv_batches(craft, tmp_path, lambda prefix: f'{prefix}_{next(numbers)}')
    assert failed == []
    whole = [call[1] for batch in batches for call in batch[2]]
    slices = [engine.part_name(part)[1] for part in REPLAYS.values() if part != 'rest']
    assert slices == [(k, len(slices)) for k in range(1, len(slices) + 1)]
    shares = [[call[1] for batch in engine.in_slice(batches, which) for call in batch[2]] for which in slices]
    assert all(shares)
    assert sorted(call for share in shares for call in share) == sorted(whole)
    assert len(whole) == len(set(whole))
    counts = json.loads((BRIDGE / 'allowed' / 'parity' / UV).read_text(encoding='utf-8'))['counts']
    assert len(whole) == counts['calls']


@pytest.mark.parametrize('text', ['uv-0/3', 'uv-4/3', 'uv-1', 'uv-1/0', 'all', '', 'rest '])
def test_a_part_that_names_no_share_is_refused(text):
    with pytest.raises(argparse.ArgumentTypeError):
        engine.part_name(text)


@pytest.mark.parametrize('more', [['--write'], ['--entry', 'engineering-discipline/uv_enforce-pre']])
def test_a_part_is_never_written_as_the_list_nor_mixed_with_a_named_entry(more, capsys):
    assert engine.main(['--craft', 'x', '--adapter', 'x', '--out', 'x', '--part', 'rest', *more]) == 2
    assert '--part' in capsys.readouterr().err


class Judged:
    """A run that replayed some of the uv rule's calls, each equal, as `judge_records` reads it."""

    def __init__(self, calls: int, which: tuple[int, int]) -> None:
        import types

        plugin = types.SimpleNamespace(name='engineering-discipline', version='v', digest='d')
        entry = engine.UV_ENTRY
        call = {'command': 'x', 'tool': 'Bash', 'direct': 'deny', 'opencode': 'deny', 'note': None, 'direct_exit': 0,
                'opencode_exit': 0, 'opencode_reason': ''}
        self.corpora = [c for c in engine.drivers.CORPORA if c.name == 'uv']
        self.targets = {entry: engine.classes_module.ENTRIES[entry]}
        self.judged = self.selected = [entry]
        self.plugins, self.calls = {plugin.name: plugin}, {entry: [dict(call) for _ in range(calls)]}
        self.skips, self.problems, self.enforcement, self.elapsed = {}, {}, {}, {'uv': 1.0}
        self.plan_version, self.run_id, self.uv_slice = '2.2.5', 'r', which


@pytest.mark.parametrize(('which', 'verdict'), [((1, 3), 'pass'), ((1, 1), 'fail')])
def test_a_slice_s_counts_are_held_to_no_whole_run_and_a_whole_run_s_are(tmp_path, which, verdict):
    counts = json.loads((BRIDGE / 'allowed' / 'parity' / UV).read_text(encoding='utf-8'))['counts']
    (tmp_path / 'allowed' / 'parity').mkdir(parents=True)
    (tmp_path / 'allowed' / 'parity' / UV).write_text(
        json.dumps({'plugin_version': 'v', 'hooks_digest': 'd', 'counts': counts}), encoding='utf-8')
    records = engine.judge_records(Judged(5, which), tmp_path, 'a', 'c', {}, '', lambda text: text)
    record = records[engine.UV_ENTRY]
    assert record['verdict'] == verdict, record
    assert record.get('slice') == ('1/3' if verdict == 'pass' else None)
