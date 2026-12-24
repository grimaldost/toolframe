"""The typed bridge path in the latency harness: `--path typed`, the per-sample check of the runner's log in opencode,
the void it makes in the schedule mode, and the veto the typed cell's pooled record carries."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from probes import latency, noise, record
from probes.paths import typed_setup
from tests.test_schedule import Folder, env_for, schedule_text

REPO = Path(__file__).resolve().parents[1]
UV = 'engineering-discipline/uv_enforce-pre'
SERIES_PRE = 'session-workflow/series_guard-pre'
OWNER_PRE = 'session-workflow/owner_acts_gate-pre'
SERIES_POST = 'session-workflow/series_guard-post'


def _listed_plugins() -> list[tuple[str, str]]:
    # The plugins and versions the committed list holds, in its order: a parity write moves the versions, and these
    # tests follow the list rather than pin a version it no longer holds.
    rows = tomllib.loads(typed_setup.LIST.read_text(encoding='utf-8')).get('row', [])
    return list(dict.fromkeys((row['plugin'], row['plugin_version']) for row in rows))


LISTED = _listed_plugins()
ALL = {'pre': [UV, SERIES_PRE, OWNER_PRE], 'post': [SERIES_POST]}
RULE_ALONE = {'pre': [UV], 'post': []}


# ---- the path


def test_the_typed_path_loads_its_adapter_and_names_its_module():
    arm = latency.load_arm(path='typed', plugin=None)
    assert arm.label == 'typed' and arm.loaded == 'probes/paths/typed.py' and not arm.shipped
    assert type(arm.adapter).__name__ == 'Typed'


def test_the_single_run_command_line_accepts_the_typed_path(capsys):
    with pytest.raises(SystemExit):
        latency.main(['--harness', 'opencode', '--cell', 'all-plugins', '--path', 'typed'])
    err = capsys.readouterr().err
    assert 'invalid choice' not in err
    assert 'needs --warm, --cold' in err


def test_a_typed_record_is_named_by_harness_cell_and_path():
    assert latency.probe_id('p7', 'opencode', 'all-plugins', 'typed', 'probes/paths/typed.py') == \
        'p7-latency-opencode-all-plugins-typed'


# ---- the entries a call must show


def test_the_listed_entries_of_both_plugins_are_three_pre_entries_and_one_post_entry():
    assert latency.listed_entries(LISTED) == ALL


def test_the_listed_entries_of_the_rule_alone_home_are_the_uv_entry_alone():
    assert latency.listed_entries(LISTED[:1]) == RULE_ALONE


def test_a_plugin_version_with_no_row_lists_no_entry():
    assert latency.listed_entries([('engineering-discipline', '99.0.0')]) == {'pre': [], 'post': []}


def test_the_listed_entries_of_plugin_roots_are_read_from_their_plugin_files(tmp_path):
    roots = []
    for name, version in LISTED:
        root = tmp_path / name
        (root / '.claude-plugin').mkdir(parents=True)
        (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}),
                                                              encoding='utf-8')
        roots.append(root.as_posix())
    assert latency.root_plugins(roots) == LISTED


# ---- the per-sample check


def ending(entry: str, value: str = 'no-opinion', code=0) -> dict:
    return {'entry': entry, 'ending': value, 'exit_code': code, 'cause': None, 'ms': 300, 'reason': ''}


def line(command: str, call: str, entries: list[dict]) -> dict:
    return {'time': '2026-12-09T10:00:00Z', 'source': 'runner', 'command': command, 'call_id': call, 'tool': 'shell',
            'type': 'shell', 'entries': entries, 'decision': 'none' if command == 'pre' else None}


def full_call(call: str) -> list[dict]:
    return [line('pre', call, [ending(e) for e in ALL['pre']]), line('post', call, [ending(SERIES_POST)])]


def test_a_call_whose_pre_and_post_lines_show_every_listed_entry_with_its_ending_is_accepted():
    assert latency.bridge_log_problems(full_call('c1'), 'c1', ALL) == []


def test_a_call_with_no_pre_line_is_rejected():
    lines = [x for x in full_call('c1') if x['command'] != 'pre']
    assert latency.bridge_log_problems(lines, 'c1', ALL)


def test_a_call_whose_pre_line_lacks_a_listed_entry_is_rejected():
    lines = full_call('c1')
    lines[0]['entries'] = [e for e in lines[0]['entries'] if e['entry'] != OWNER_PRE]
    problems = latency.bridge_log_problems(lines, 'c1', ALL)
    assert any(OWNER_PRE in p for p in problems), problems


def test_a_call_with_no_post_line_is_rejected_when_a_post_entry_is_listed():
    lines = [x for x in full_call('c1') if x['command'] != 'post']
    problems = latency.bridge_log_problems(lines, 'c1', ALL)
    assert any(SERIES_POST in p for p in problems), problems


def test_the_rule_alone_call_needs_no_post_line():
    assert latency.bridge_log_problems([line('pre', 'c1', [ending(UV)])], 'c1', RULE_ALONE) == []


def test_an_entry_that_failed_did_not_decide_and_is_rejected():
    lines = full_call('c1')
    lines[0]['entries'][0] = ending(UV, 'failure', None)
    assert latency.bridge_log_problems(lines, 'c1', ALL)


def test_an_entry_with_no_ending_is_rejected():
    lines = full_call('c1')
    del lines[1]['entries'][0]['ending']
    assert latency.bridge_log_problems(lines, 'c1', ALL)


def test_the_lines_of_another_call_do_not_count():
    assert latency.bridge_log_problems(full_call('c2'), 'c1', ALL)


def test_a_check_with_no_listed_pre_entry_rejects_every_call():
    assert latency.bridge_log_problems(full_call('c1'), 'c1', {'pre': [], 'post': []})


def samples(calls: list[str], side: str = 'arm') -> list[dict]:
    return [{'call_id': c, 'cold': i == 0, 'reference': side == 'reference', 'excluded': False,
             'excluded_why': None, 'ms': 500.0} for i, c in enumerate(calls)]


def write_log(path: Path, lines: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    return path


def test_each_arm_sample_is_checked_against_the_runner_s_log_and_a_rejected_one_is_excluded(tmp_path):
    log = write_log(tmp_path / 'home' / 'bridge-data' / 'bridge-log.jsonl',
                    full_call('c0') + [line('pre', 'c1', [ending(UV), ending(SERIES_PRE)])])
    out = latency.check_bridge_samples(samples(['c0', 'c1']), log, ALL, kept='pr07/sessions/s/bridge-log.jsonl')
    assert out[0]['bridge_log_ok'] is True and out[0]['excluded'] is False and out[0]['excluded_why'] is None
    assert out[1]['bridge_log_ok'] is False and out[1]['excluded'] is True and out[1]['excluded_why'] == 'bridge-log'
    assert out[1]['bridge_log_problems']
    assert all(x['bridge_log'] == 'pr07/sessions/s/bridge-log.jsonl' for x in out)


def test_a_sample_already_excluded_for_its_verdict_keeps_that_reason(tmp_path):
    log = write_log(tmp_path / 'bridge-log.jsonl', [])
    given = samples(['c0'])
    given[0].update(excluded=True, excluded_why='verdict')
    out = latency.check_bridge_samples(given, log, ALL, kept=None)
    assert out[0]['bridge_log_ok'] is False and out[0]['excluded_why'] == 'verdict'


def test_with_no_runner_log_every_arm_sample_is_rejected(tmp_path):
    out = latency.check_bridge_samples(samples(['c0', 'c1']), tmp_path / 'absent.jsonl', ALL, kept=None)
    assert [x['bridge_log_ok'] for x in out] == [False, False]
    assert all(x['excluded_why'] == 'bridge-log' for x in out)


def typed_home(tmp_path: Path, lines: list[dict]) -> tuple[Path, dict]:
    home = tmp_path / 'home'
    write_log(home / 'bridge-data' / 'bridge-log.jsonl', lines)
    roots = []
    for name, version in LISTED:
        root = tmp_path / 'plugins' / name
        (root / '.claude-plugin').mkdir(parents=True)
        (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}),
                                                              encoding='utf-8')
        roots.append(root.as_posix())
    return home, {'bridge_log': 'bridge-data/bridge-log.jsonl', 'plugin_roots': roots}


def test_the_check_applies_to_the_arm_samples_of_the_typed_path_in_opencode_only(tmp_path):
    home, facts = typed_home(tmp_path, [])
    given = samples(['c0'])
    checked = latency.typed_marks(given, facts, home, harness='opencode', arm='typed', side='arm', kept=None)
    assert checked[0]['bridge_log_ok'] is False
    for harness, arm, side in (('claude', 'typed', 'arm'), ('opencode', 'typed', 'reference'),
                               ('opencode', 'bridge', 'arm')):
        out = latency.typed_marks(samples(['c0'], side), facts, home, harness=harness, arm=arm, side=side, kept=None)
        assert 'bridge_log_ok' not in out[0] and out[0]['excluded'] is False, (harness, arm, side)


def test_the_check_reads_the_log_the_launch_facts_name_and_the_entries_of_the_session_s_roots(tmp_path):
    home, facts = typed_home(tmp_path, full_call('c0'))
    out = latency.typed_marks(samples(['c0']), facts, home, harness='opencode', arm='typed', side='arm', kept=None)
    assert out[0]['bridge_log_ok'] is True
    facts['plugin_roots'] = facts['plugin_roots'][:1]
    home2, _ = typed_home(tmp_path / 'two', [line('pre', 'c0', [ending(UV)])])
    out = latency.typed_marks(samples(['c0']), facts, home2, harness='opencode', arm='typed', side='arm', kept=None)
    assert out[0]['bridge_log_ok'] is True


def test_an_opencode_typed_launch_without_a_log_path_rejects_every_arm_sample(tmp_path):
    home, facts = typed_home(tmp_path, full_call('c0'))
    del facts['bridge_log']
    out = latency.typed_marks(samples(['c0']), facts, home, harness='opencode', arm='typed', side='arm', kept=None)
    assert out[0]['bridge_log_ok'] is False


# ---- both modes check each arm session they run


def stand_in_session(tmp_path: Path, monkeypatch, records: Path):
    """A stand-in opencode session of the typed path: calls c0 to c7 (c0 cold), whose runner log shows every listed
    entry for c0 to c6 and only the pre line for c7; the launch kept its copy of that log under `records`."""
    from types import SimpleNamespace

    from probes import paths

    home, facts = typed_home(tmp_path, [x for i in range(7) for x in full_call(f'c{i}')]
                             + [line('pre', 'c7', [ending(e) for e in ALL['pre']])])
    kept = records / 'pr07' / 'sessions' / 's1' / 'bridge-log.jsonl'
    write_log(kept, [])
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    session = SimpleNamespace(folder=tmp_path / 'lat-session-1', test_home=home, evidence=evidence, env={})
    stub = SimpleNamespace(stop=lambda: None, log_path=records / 'pr07' / 'stub.jsonl', timing={})
    monkeypatch.setattr(latency, 'open_timed_session', lambda *a, **k: SimpleNamespace(session=session, stub=stub,
                                                                                         conversation='main'))
    monkeypatch.setattr(latency.stub_model, 'ensure_log', lambda p: None)
    monkeypatch.setattr(latency.stub_model, 'read_log', lambda p: [])
    monkeypatch.setattr(latency, 'session_samples', lambda *a: [
        {'start': '2026-12-09T10:00:00+00:00', 'ms': 500.0, 'cold': i == 0, 'excluded': False, 'index': i,
         'call_id': f'c{i}'} for i in range(8)])
    arm = latency.Arm('typed', 'probes/paths/typed.py', object())
    arm.home = lambda s, cell: home
    arm.reference = lambda s, cell: home
    arm.launch = lambda s, h: paths.Launch(invocation='opencode run x', exit_code=0, seconds=1.0,
                                          evidence={'bridge_log': kept}, facts=dict(facts))
    return arm


def assert_checked(lines: list[dict]) -> None:
    by_call = {x['call_id']: x for x in lines}
    assert all(by_call[f'c{i}']['bridge_log_ok'] is True and by_call[f'c{i}']['excluded'] is False for i in range(7))
    assert by_call['c7']['bridge_log_ok'] is False
    assert (by_call['c7']['excluded'], by_call['c7']['excluded_why']) == (True, 'bridge-log')
    assert all(x['bridge_log'] == 'pr07/sessions/s1/bridge-log.jsonl' for x in lines)


def test_the_single_run_mode_checks_each_arm_sample_of_an_opencode_typed_session(tmp_path, monkeypatch):
    from types import SimpleNamespace

    records = tmp_path / 'records'
    arm = stand_in_session(tmp_path, monkeypatch, records)
    run = object.__new__(latency.Run)
    run.harness, run.cell, run.tool, run.sha, run.arm = 'opencode', 'all-plugins', 'shell', 'a' * 40, arm
    run.settings, run.out = SimpleNamespace(records=records), records / 'pr07'
    run.outlived, run.resident_sessions = 0, 0
    lines, _launch = run.one_session(tmp_path / 'run', 'r1', 'arm')
    assert_checked(lines)
    reference, _launch = run.one_session(tmp_path / 'run', 'r1', 'reference')
    assert not any('bridge_log_ok' in x for x in reference)


def test_a_schedule_session_checks_each_arm_sample_of_an_opencode_typed_session(tmp_path, monkeypatch):
    schedule, folder = typed_schedule(tmp_path, monkeypatch)
    schedule.sha = 'a' * 40
    arm = stand_in_session(tmp_path, monkeypatch, folder.records)
    base = {'run': 'r1', 'harness': 'opencode', 'latency_cell': 'all-plugins', 'arm': 'typed',
            'loaded': 'probes/paths/typed.py', 'round': 1, 'position': 1}
    assert_checked(schedule.session(('cell', 0), arm, 'r1', base, 'arm'))
    assert not any('bridge_log_ok' in x for x in schedule.session(('cell', 0), arm, 'r1', base, 'reference'))


# ---- the schedule mode: the void and the veto


GATED = {'harness': 'opencode', 'latency_cell': 'all-plugins', 'path': 'typed'}
REPORTED = [{'harness': 'opencode', 'latency_cell': 'rule-alone', 'path': 'typed', 'warm': 14, 'cold': 2},
            {'harness': 'claude', 'latency_cell': 'all-plugins', 'path': 'typed', 'warm': 14, 'cold': 2}]


def typed_schedule(tmp_path: Path, monkeypatch, cells=(GATED,)) -> tuple[latency.Schedule, Folder]:
    for key, value in env_for(tmp_path, 'pr07').items():
        if key.startswith('TOOLFRAME_'):
            monkeypatch.setenv(key, value)
    folder = Folder(tmp_path / 'records', task='pr07')
    path = folder.out / 'latency_rounds_typed.toml'
    path.write_text(schedule_text(list(cells), rounds=1, reported=REPORTED), encoding='utf-8')
    return latency.Schedule(path, matches=lambda sha: True), folder


def test_a_gated_typed_run_with_a_rejected_arm_sample_is_void(tmp_path, monkeypatch):
    schedule, folder = typed_schedule(tmp_path, monkeypatch)
    t = folder.floor(1, 0)
    folder.run(GATED, run='good', start=t + 10, round_=1, position=1, arm_extra={'bridge_log_ok': True})
    folder.run(GATED, run='bad', start=t + 100, round_=1, position=1, redo_of='good',
               arm_extra={'bridge_log_ok': False})
    folder.defender([(-60, 1000, 'on')])
    runs = {r['run']: r for r in schedule.state().runs[('cell', 0)]}
    assert runs['good']['void'] is None
    assert runs['bad']['void'] == ['bridge-log']


def test_a_gated_typed_opencode_run_whose_arm_samples_carry_no_check_is_void(tmp_path, monkeypatch):
    schedule, folder = typed_schedule(tmp_path, monkeypatch)
    t = folder.floor(1, 0)
    folder.run(GATED, run='unchecked', start=t + 10, round_=1, position=1)
    folder.defender([(-60, 1000, 'on')])
    assert schedule.state().runs[('cell', 0)][0]['void'] == ['bridge-log']


def test_a_reported_run_is_never_void_whatever_its_samples(tmp_path, monkeypatch):
    schedule, folder = typed_schedule(tmp_path, monkeypatch)
    folder.run(REPORTED[0], run='rep', start=10, kind='reported', arm_extra={'bridge_log_ok': False})
    folder.defender([(-60, 1000, 'on')])
    assert schedule.state().runs[('reported', 0)][0]['void'] is None


def test_the_typed_cell_s_pooled_record_carries_the_veto_and_the_reported_records_their_ids(tmp_path, monkeypatch):
    schedule, folder = typed_schedule(tmp_path, monkeypatch)
    t = folder.floor(1, 0)
    t = folder.run(GATED, run='g1', start=t + 10, round_=1, position=1, arm_extra={'bridge_log_ok': True})
    t = folder.run(REPORTED[0], run='rep1', start=t + 10, kind='reported', arm_extra={'bridge_log_ok': True})
    t = folder.run(REPORTED[1], run='rep2', start=t + 10, kind='reported')
    folder.defender([(-60, t + 10, 'on')])
    found = schedule.records(schedule.state())
    pooled = found['p7-latency-opencode-all-plugins-typed-pooled--1.json']
    assert pooled.expected['veto_ms'] == 1000
    assert 'budget_ms' not in pooled.expected
    assert pooled.extra['run'] == 'pooled' and pooled.extra['noise_model'] is True
    assert 'p7-latency-opencode-all-plugins-typed--1.json' in found
    assert 'p7-latency-opencode-rule-alone-typed--1.json' in found
    assert 'p7-latency-claude-all-plugins-typed--1.json' in found
    assert not any(n.startswith(('p7-latency-opencode-rule-alone-typed-pooled', 'p7-latency-claude-all-plugins-typed-pooled'))
                   for n in found)
    for name, rec in found.items():
        assert record.validate(json.loads(json.dumps(rec.to_dict())), records_root=folder.records) == [], name


def test_a_pooled_record_of_another_arm_keeps_its_budget(tmp_path, monkeypatch):
    cell = {'harness': 'opencode', 'latency_cell': 'rule-alone', 'path': 'bridge'}
    schedule, folder = typed_schedule(tmp_path, monkeypatch, cells=(cell,))
    t = folder.floor(1, 0)
    t = folder.run(cell, run='b1', start=t + 10, round_=1, position=1)
    folder.defender([(-60, t + 10, 'on')])
    pooled = schedule.records(schedule.state())['p7-latency-opencode-rule-alone-bridge-pooled--1.json']
    assert pooled.expected['budget_ms'] == 250 and 'veto_ms' not in pooled.expected


def test_the_check_finds_the_runner_log_in_the_layout_the_typed_adapter_makes(tmp_path, monkeypatch):
    # The session's runner log lies in the launcher's home beside the test home, not in the test home: the check
    # reads the log the launch facts name, with the folders the typed adapter itself lays out.
    from types import SimpleNamespace

    from probes import homes
    from probes.paths import Session, typed

    folder, evidence = tmp_path / 'session', tmp_path / 'evidence'
    (folder / 'work').mkdir(parents=True)
    evidence.mkdir()
    test_home = homes.TestHome(folder / 'home').create()

    def roots(self, where, names):
        made = []
        for name, version in LISTED:
            root = where / 'plugins' / name
            (root / '.claude-plugin').mkdir(parents=True)
            (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}),
                                                                  encoding='utf-8')
            made.append(root)
        return made

    monkeypatch.setattr(typed.Typed, '_roots', roots)
    monkeypatch.setattr(typed_setup, 'test_policy', lambda path, **kwargs: path)
    adapter = typed.Typed()
    adapter.settings = SimpleNamespace(python=Path('C:/Users/me/python.exe'), craft_collection=tmp_path)
    session = Session(harness='opencode', cell='shell-main', folder=folder, test_home=test_home.dir,
                      workdir=folder / 'work', shim=tmp_path / 'shim', stub_url='http://127.0.0.1:1',
                      binary=tmp_path / 'opencode.exe', env={}, argv_tail=['run', 'x'], evidence=evidence)
    home = adapter.all_plugins_home(session)
    spec = typed.read_spec(home)

    def session_ran(child, **kwargs):
        write_log(Path(spec['data_folder']) / typed_setup.LOG, full_call('c0'))
        return 0, 1.0

    monkeypatch.setattr(homes, 'run_process', session_ran)
    launch = adapter.launch(session, home)
    assert Path(launch.facts['bridge_log']).is_absolute()
    out = latency.typed_marks(samples(['c0']), launch.facts, session.test_home, harness='opencode', arm='typed',
                              side='arm', kept=None)
    assert out[0]['bridge_log_ok'] is True and out[0]['excluded'] is False, out[0]
