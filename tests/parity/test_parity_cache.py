"""The parity cache: its key, and what a hit writes. A passing record is reused only when its key is equal; the key
changes with each of its inputs, and a hit writes a fresh record naming the reused one."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from toolframe.bridge.parity import cache

PACKAGE = Path(cache.__file__).resolve().parent


def inputs(tmp_path: Path, **changes) -> dict:
    module = tmp_path / 'test_mod.py'
    if not module.exists():
        module.write_text('def test_x():\n    pass\n', encoding='utf-8')
    base = {'entry': 'alpha/x-pre', 'adapter_digest': 'a' * 64,
            'plugins': [('alpha', '1.0.0', 'b' * 64), ('beta', '2.0.0', 'c' * 64)],
            'opencode_version': '2.2.5', 'corpus_files': [module], 'package_digest': 'd' * 64}
    base.update(changes)
    return base


def test_the_key_is_the_same_for_the_same_inputs(tmp_path):
    assert cache.key(**inputs(tmp_path)) == cache.key(**inputs(tmp_path))
    assert len(cache.key(**inputs(tmp_path))) == 64


@pytest.mark.parametrize('change', [
    {'entry': 'alpha/y-pre'},
    {'adapter_digest': 'e' * 64},
    {'plugins': [('alpha', '1.0.1', 'b' * 64), ('beta', '2.0.0', 'c' * 64)]},
    {'plugins': [('alpha', '1.0.0', 'f' * 64), ('beta', '2.0.0', 'c' * 64)]},
    {'plugins': [('alpha', '1.0.0', 'b' * 64)]},
    {'plugins': [('gamma', '1.0.0', 'b' * 64), ('beta', '2.0.0', 'c' * 64)]},
    {'opencode_version': '2.2.6'},
    {'package_digest': '0' * 64},
])
def test_the_key_changes_with_each_input(tmp_path, change):
    assert cache.key(**inputs(tmp_path, **change)) != cache.key(**inputs(tmp_path))


def test_the_key_changes_when_a_driven_test_module_changes(tmp_path):
    before = cache.key(**inputs(tmp_path))
    (tmp_path / 'test_mod.py').write_text('def test_x():\n    assert True\n', encoding='utf-8')
    assert cache.key(**inputs(tmp_path)) != before


def test_the_package_digest_covers_every_file_of_the_parity_package(tmp_path):
    copy = tmp_path / 'parity'
    shutil.copytree(PACKAGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    before = cache.package_digest(copy)
    assert before == cache.package_digest(PACKAGE)
    for path in sorted(p for p in copy.rglob('*') if p.is_file()):
        saved = path.read_bytes()
        path.write_bytes(saved + b'\n# changed\n')
        assert cache.package_digest(copy) != before, path.name
        path.write_bytes(saved)
    (copy / 'extra.txt').write_text('x', encoding='utf-8')
    assert cache.package_digest(copy) != before


def test_a_stored_passing_record_is_found_by_its_key_and_a_failing_one_is_not_stored(tmp_path):
    store = cache.Cache(tmp_path / 'parity-cache')
    record = {'verdict': 'pass', 'counts': {'calls': 3}, 'craft_collection_sha': '1' * 40, 'run_id': 'run-1'}
    store.store('k1', 'alpha/x-pre', record)
    store.store('k2', 'alpha/y-pre', {**record, 'verdict': 'fail'})
    found = store.lookup('k1')
    assert found is not None and found['record']['counts'] == {'calls': 3} and found['run_id'] == 'run-1'
    assert store.lookup('k2') is None
    assert store.lookup('k3') is None
    assert store.lookup('k1', 'alpha/x-pre') is not None
    assert store.lookup('k1', 'alpha/y-pre') is None


def test_a_hit_writes_a_fresh_record_with_the_current_fields_and_cached_from(tmp_path):
    store = cache.Cache(tmp_path / 'parity-cache')
    old = {'verdict': 'pass', 'counts': {'calls': 3}, 'craft_collection_sha': '1' * 40, 'run_id': 'run-1',
           'elapsed_s': 12.5}
    store.store('k1', 'alpha/x-pre', old)
    fresh = cache.hit_record(store.lookup('k1'), craft_collection_sha='2' * 40, run_id='run-2')
    assert fresh['craft_collection_sha'] == '2' * 40
    assert fresh['run_id'] == 'run-2'
    assert fresh['counts'] == {'calls': 3} and fresh['verdict'] == 'pass'
    assert fresh['cached_from'] == {'record': 'alpha--x-pre.json', 'run': 'run-1', 'cache_file': 'parity-cache/k1.json'}
    cited = json.loads((tmp_path / fresh['cached_from']['cache_file']).read_text(encoding='utf-8'))
    assert cited['run_id'] == fresh['cached_from']['run']
    assert json.loads((tmp_path / 'parity-cache' / 'k1.json').read_text(encoding='utf-8'))['record'] == old


def test_no_cache_folder_means_no_hit_and_no_store():
    store = cache.Cache(None)
    store.store('k1', 'alpha/x-pre', {'verdict': 'pass'})
    assert store.lookup('k1') is None


def test_a_failing_fresh_record_deletes_the_cache_file_of_its_key(tmp_path):
    store = cache.Cache(tmp_path / 'parity-cache')
    store.store('k1', 'alpha/x-pre', {'verdict': 'pass', 'run_id': 'run-1'})
    store.store('k1', 'alpha/x-pre', {'verdict': 'fail', 'run_id': 'run-2'})
    assert not (tmp_path / 'parity-cache' / 'k1.json').exists()
    assert store.lookup('k1') is None


def test_the_live_record_of_a_check_is_an_acceptance_task_s_guard_cell(tmp_path, monkeypatch):
    from toolframe.bridge.parity import engine
    body = json.dumps({'live': True, 'expected': 'allow', 'observed': 'allow'})
    (tmp_path / 'a').mkdir()
    (tmp_path / 'a' / 'fx-guard-opencode-dispatch-hint--1.json').write_text(body, encoding='utf-8')
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(tmp_path))
    assert engine.find_live_record('dispatch-hint') is None
    (tmp_path / 'a' / 't2-guard-opencode-dispatch-hint--1.json').write_text(body, encoding='utf-8')
    assert engine.find_live_record('dispatch-hint') == 't2-guard-opencode-dispatch-hint--1.json'


# A record that failed on another check, its decision being the expected one.
FAILED = {'live': True, 'verdict': 'fail', 'expected': 'allow', 'observed': 'allow'}


@pytest.mark.parametrize(('verdict', 'found'), [('fail', False), ('not_measured', False), ('pass', True)])
def test_the_replay_takes_no_live_record_that_did_not_pass(tmp_path, monkeypatch, verdict, found):
    from toolframe.bridge.parity import engine
    name = 't2-guard-opencode-dispatch-hint--1.json'
    (tmp_path / name).write_text(json.dumps({**FAILED, 'verdict': verdict}), encoding='utf-8')
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(tmp_path))
    assert engine.find_live_record('dispatch-hint') == (name if found else None)


@pytest.mark.parametrize(('verdict', 'found'), [('fail', False), ('not_measured', False), ('pass', True)])
def test_the_list_check_takes_no_live_record_that_did_not_pass(tmp_path, monkeypatch, verdict, found):
    from toolframe.bridge import allowed
    name = 't2-guard-opencode-dispatch-hint--1.json'
    (tmp_path / name).write_text(json.dumps({**FAILED, 'verdict': verdict}), encoding='utf-8')
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(tmp_path))
    problem = allowed._live_problem('dispatch-hint', name)
    assert problem is None if found else 'a verdict other than pass' in problem
