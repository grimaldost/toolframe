"""The smoke's readings of a session, and the evidence every session record cites."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from probes import shims
from probes.homes import sessions, smoke

BLOCK = '<available_skills>\n  <skill>\n    <id>opencode</id>\n  </skill>\n  <skill>\n    <id>report</id>\n  </skill>\n</available_skills>'


def _request(first: str, tools: bool, system: str = '') -> dict:
    body = {'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': first}]}
    if tools:
        body['tools'] = [{'type': 'function', 'function': {'name': 'shell'}}]
    return {'kind': 'POST', 'path': '/v1/chat/completions', 'body': body}


def test_opencode_skills_come_from_the_requests_that_offer_tools():
    log = [_request('Generate a title', tools=False), _request('[toolframe-conv:main] go', True, 'x ' + BLOCK)]
    assert smoke.reported_skills('opencode', Path('absent'), log) == ['opencode', 'report']


def test_opencode_skills_from_every_tool_request():
    other = BLOCK.replace('report', 'leaked-name')
    log = [_request('[toolframe-conv:main] go', True, BLOCK), _request('[toolframe-conv:sub] go', True, other)]
    assert smoke.reported_skills('opencode', Path('absent'), log) == ['leaked-name', 'opencode', 'report']


def test_a_session_with_no_skills_block_has_no_list():
    assert smoke.reported_skills('opencode', Path('absent'), [_request('title', False)]) is None
    assert smoke.reported_skills('opencode', Path('absent'), [_request('[toolframe-conv:main] go', True)]) is None
    assert smoke.reported_skills('opencode', Path('absent'), []) is None


def test_session_evidence_cites_the_stub_script_and_the_shim_copies(tmp_path):
    records = tmp_path / 'records'
    evidence = records / 'pr01' / 'sessions' / 's1'
    shim = shims.install(evidence / 'shim')
    (shim / shims.MARKER).write_text('--version\n', encoding='utf-8')
    (evidence / 'stub.jsonl').write_text('[]', encoding='utf-8')
    (evidence / 'script.json').write_text(json.dumps({'main': []}), encoding='utf-8')
    out = evidence / 'stdout.txt'
    out.write_text('x', encoding='utf-8')
    session = SimpleNamespace(shim=shim, evidence=evidence, env={'PATH': 'x'})
    opened = SimpleNamespace(session=session, stub=SimpleNamespace(log_path=evidence / 'stub.jsonl'),
                             marker=shim / shims.MARKER)
    launch = SimpleNamespace(evidence={'harness_stdout': out, 'harness_stderr': evidence / 'missing.txt'})
    found = sessions.session_evidence(SimpleNamespace(records=records), opened, launch)
    assert found == {
        'stub_log': 'pr01/sessions/s1/stub.jsonl',
        'environment': 'pr01/sessions/s1/env.json',
        'stub_script': 'pr01/sessions/s1/script.json',
        'marker': 'pr01/sessions/s1/shim/pip-marker.txt',
        'shim_pip': 'pr01/sessions/s1/shim/pip',
        'shim_pip_cmd': 'pr01/sessions/s1/shim/pip.cmd',
        'harness_stdout': 'pr01/sessions/s1/stdout.txt',
    }


def test_the_proxy_smoke_passes_on_a_shm_change_alone_and_fails_on_a_write():
    shm_only = {'changed': ['opencode.db-shm'], 'written': [], 'note': 'opencode.db-shm changed alone'}
    written = {'changed': ['opencode.db', 'opencode.db-shm'], 'written': ['opencode.db']}
    clean = {'changed': [], 'written': []}
    assert smoke.proxy_verdict([], 3, clean) == 'pass'
    assert smoke.proxy_verdict([], 3, shm_only) == 'pass'
    assert smoke.proxy_verdict([], 3, written) == 'fail'
    assert smoke.proxy_verdict(['example.com'], 3, clean) == 'fail'
    assert smoke.proxy_verdict([], 0, clean) == 'fail'
    assert smoke.exit_code(shm_only, ['pass']) == 0
    assert smoke.exit_code(written, ['pass']) == 1


def test_the_smoke_exits_1_when_a_record_it_wrote_fails():
    clean = {'changed': [], 'written': []}
    assert smoke.exit_code(clean, ['pass', 'inconclusive', 'pass']) == 0
    assert smoke.exit_code(clean, ['pass', 'fail']) == 1
    assert smoke.exit_code({'changed': ['opencode.db'], 'written': ['opencode.db']}, ['pass']) == 1


def _recording_smoke(tmp_path, monkeypatch):
    monkeypatch.setenv('TOOLFRAME_CLAUDE_BIN', 'C:/Users/me/bin/claude-2.1.316.exe')
    records = tmp_path / 'records'
    out = records / 'pr01'
    out.mkdir(parents=True)
    listing = out / 'sessions' / 'home-listing.txt'
    listing.parent.mkdir(parents=True)
    listing.write_text('a\nb\n', encoding='utf-8')
    s = object.__new__(smoke.Smoke)
    s.__dict__.update(settings=SimpleNamespace(records=records), harness='claude', home='test', prefix='p1',
                      out=out, version='2.1.316', sha='0' * 40, craft='833b568', dirty=False, db={},
                      verdicts=[])
    return s, 'pr01/sessions/home-listing.txt'


def test_the_smoke_keeps_the_verdict_of_every_record_it_writes(tmp_path, monkeypatch):
    s, listing = _recording_smoke(tmp_path, monkeypatch)
    for name, verdict in (('credential', 'pass'), ('skills', 'fail')):
        s.record(name, invocation='x', setting='n/a', expected='e', observed='o', verdict=verdict,
                 evidence={'home_listing': listing})
    assert s.verdicts == ['pass', 'fail']


def test_a_setup_error_of_the_smoke_exits_2(monkeypatch, capsys):
    from probes import homes

    class Broken:
        def __init__(self, *args):
            raise homes.SetupError('unset: TOOLFRAME_RECORDS')

    monkeypatch.setattr(smoke, 'Smoke', Broken)
    assert smoke.main(['--harness', 'claude', '--home', 'test']) == 2
    assert 'TOOLFRAME_RECORDS' in capsys.readouterr().err


def test_the_kit_home_reads_a_cell_whose_tool_is_absent_as_unavailable():
    assert smoke.unavailable_in('kit', absent=True)
    assert not smoke.unavailable_in('test', absent=True)
    assert not smoke.unavailable_in('kit', absent=False)
