"""The latency harness: its statistics, the samples it reads from a session, and the sample log a resumed run reads."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from probes import latency, record

# ---- statistics


def test_the_p95_is_the_nearest_rank_95th_percentile():
    values = list(range(1, 101))
    assert latency.nearest_rank(values, 0.95) == 95
    assert latency.nearest_rank(values, 0.5) == 50
    assert latency.nearest_rank([3.0], 0.95) == 3.0
    assert latency.nearest_rank(list(range(1, 22)), 0.95) == 20  # ceil(0.95 * 21) = 20


def test_the_bootstrap_resamples_each_set_independently_with_the_seeded_choices():
    arm = [float(x) for x in range(100, 140)]
    ref = [float(x) for x in range(10, 50)]
    low, high = latency.bootstrap_interval(arm, ref, seed=7, resamples=200)
    rng = random.Random(7)
    diffs = []
    for _ in range(200):
        a = rng.choices(arm, k=len(arm))
        r = rng.choices(ref, k=len(ref))
        diffs.append(latency.nearest_rank(a, 0.95) - latency.nearest_rank(r, 0.95))
    diffs.sort()
    assert (low, high) == (latency.nearest_rank(diffs, 0.025), latency.nearest_rank(diffs, 0.975))
    assert low <= 90 <= high


def test_added_latency_is_the_arm_minus_the_reference():
    arm = [100.0] * 40
    ref = [30.0] * 40
    added = latency.added(arm, ref, seed=1, resamples=50)
    assert added == {'p50': 70.0, 'p95': 70.0, 'ci95': [70.0, 70.0]}


# ---- the samples of one session


def anthropic_log(results: list[str], errors=()) -> tuple[list[dict], dict]:
    """A log of one main-agent session: request n answers with call i, request n+1 carries its result."""
    log, timing = [], {}
    t = 1000.0
    for i in range(len(results) + 1):
        messages = [{'role': 'user', 'content': '[toolframe-conv:main] go'}]
        for j in range(i):
            messages.append({'role': 'assistant', 'content': [{'type': 'tool_use', 'id': f'toolu_tf_main_{j}'}]})
            messages.append({'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': f'toolu_tf_main_{j}',
                                                          'content': results[j], 'is_error': j in errors}]})
        reply = {'tool': 'Bash', 'args': {}, 'id': f'toolu_tf_main_{i}'} if i < len(results) else {'text': 'done'}
        n = i + 1
        log.append({'kind': 'POST', 'path': '/v1/messages', 'n': n, 'conversation': 'main', 'reply': reply,
                    'body': {'messages': messages, 'tools': [{'name': 'Bash'}]}})
        timing[n] = {'recv': t, 'sent': t + 0.001}
        t += 0.5 + 0.1 * i
    return log, timing


def test_a_sample_spans_from_the_reply_carrying_the_call_to_the_request_carrying_its_result():
    log, timing = anthropic_log(['toolframe-probe'] * 8)
    samples = latency.session_samples(log, timing, 'anthropic', 'main', 8)
    assert [s['cold'] for s in samples] == [True] + [False] * 7
    assert samples[0]['ms'] == pytest.approx((timing[2]['recv'] - timing[1]['sent']) * 1000)
    assert samples[3]['ms'] == pytest.approx((timing[5]['recv'] - timing[4]['sent']) * 1000)
    assert not any(s['excluded'] for s in samples)
    assert samples[0]['start'].endswith('+00:00')


def test_a_sample_whose_call_was_not_answered_by_the_probe_command_is_excluded():
    log, timing = anthropic_log(['toolframe-probe', 'blocked by a hook'] + ['toolframe-probe'] * 6, errors=(5,))
    samples = latency.session_samples(log, timing, 'anthropic', 'main', 8)
    assert [s['excluded'] for s in samples] == [False, True, False, False, False, True, False, False]


def test_a_session_that_did_not_answer_every_call_leaves_no_sample():
    log, timing = anthropic_log(['toolframe-probe'] * 5)
    assert latency.session_samples(log, timing, 'anthropic', 'main', 8) is None


# ---- the sample log


def line(run='r1', reference=False, cold=False, session='s1', ms=10.0, excluded=False, sha='a' * 40, **extra):
    data = {'toolframe_sha': sha, 'start': '2026-11-29T10:00:00+00:00', 'ms': ms, 'cold': cold,
            'reference': reference, 'session': session, 'run': run, 'harness': 'claude', 'latency_cell': 'rule-alone',
            'arm': 'plugin', 'loaded': 'probes/plugins/cc-frame-venv', 'excluded': excluded}
    data.update(extra)
    return data


def session_lines(session: str, reference: bool, run='r1', sha='a' * 40) -> list[dict]:
    return [line(run=run, reference=reference, cold=i == 0, session=session, sha=sha) for i in range(8)]


def test_the_alternation_starts_with_the_arm_and_resumes_with_the_side_it_needs():
    assert latency.next_side([], 'r1') == 'arm'
    lines = session_lines('a1', False)
    assert latency.next_side(lines, 'r1') == 'reference'
    lines += session_lines('b1', True)
    assert latency.next_side(lines, 'r1') == 'arm'


def test_a_run_is_done_when_each_side_has_its_counted_samples():
    lines = []
    for k in range(3):
        lines += session_lines(f'a{k}', False) + session_lines(f'b{k}', True)
    assert latency.done(lines, 'r1', warm=21, cold=3)
    assert not latency.done(lines, 'r1', warm=22, cold=3)
    lines[1]['excluded'] = True
    assert not latency.done(lines, 'r1', warm=21, cold=3)


def test_a_resume_keeps_only_the_lines_of_the_head_s_code(tmp_path):
    log = tmp_path / 'samples.jsonl'
    old, new = session_lines('a1', False, sha='b' * 40), session_lines('a2', False, sha='c' * 40)
    latency.append_session(log, old)
    latency.append_session(log, new)
    kept = latency.kept_lines(log, matches=lambda sha: sha == 'c' * 40)
    assert [x['session'] for x in kept] == ['a2'] * 8


def test_the_log_is_appended_one_whole_session_at_a_time(tmp_path):
    log = tmp_path / 'samples.jsonl'
    latency.append_session(log, session_lines('a1', False))
    latency.append_session(log, session_lines('b1', True))
    rows = [json.loads(x) for x in log.read_text(encoding='utf-8').splitlines()]
    assert len(rows) == 16 and rows[8]['session'] == 'b1'


def test_the_group_fields_count_samples_leave_excluded_ones_out_and_add_over_the_reference():
    lines = []
    for k in range(4):
        arm = session_lines(f'a{k}', False)
        ref = session_lines(f'b{k}', True)
        for item in arm:
            item['ms'] = 110.0 if item['cold'] else 50.0
        for item in ref:
            item['ms'] = 100.0 if item['cold'] else 20.0
        lines += arm + ref
    lines[3]['excluded'] = True
    fields = latency.group_fields(lines, seed=3, resamples=50, windows=[])
    assert fields['counts'] == {'arm': {'warm': 27, 'cold': 4}, 'reference': {'warm': 28, 'cold': 4}}
    assert fields['excluded'] == 1
    assert fields['added_ms']['warm'] == {'p50': 30.0, 'p95': 30.0, 'ci95': [30.0, 30.0]}
    assert fields['added_ms']['cold']['p95'] == 10.0
    assert fields['seed'] == 3 and fields['windows'] == []
    assert fields['max_cold_ms'] == 110.0


def test_a_window_that_overlaps_a_sample_is_named():
    lines = session_lines('a1', False) + session_lines('b1', True)
    windows = [{'start': '2026-11-29T09:59:00+00:00', 'end': '2026-11-29T10:00:00.005+00:00'},
               {'start': '2026-11-29T11:00:00+00:00', 'end': '2026-11-29T11:01:00+00:00'}]
    fields = latency.group_fields(lines, seed=1, resamples=10, windows=windows)
    assert fields['overlaps'] == [windows[0]]


def test_the_latency_record_carries_the_contract_s_fields(tmp_path):
    root = tmp_path / 'records'
    log = root / 'pr03' / 'latency' / 'r1.jsonl'
    lines = []
    for k in range(2):
        lines += session_lines(f'a{k}', False) + session_lines(f'b{k}', True)
    latency.append_session(log, lines)
    data = latency.record_data(
        lines, log=log, records=root, seed=5, resamples=20, windows=[], warm=14, cold=2, prefix='p3',
        harness='claude', version='2.1.316', binary='C:/Users/me/bin/claude-2.1.316.exe',
        invocation='C:/Users/me/bin/claude-2.1.316.exe -p x ' + record.permission_setting('claude'),
        sha='a' * 40, craft='833b568', extra={'form': 'venv-exec', 'path': 'frame'})
    for name in ('latency_cell', 'arm', 'loaded', 'run', 'seed', 'counts', 'excluded', 'added_ms', 'windows'):
        assert name in data
    assert data['evidence_paths'] == {'sample_log': 'pr03/latency/r1.jsonl'}
    assert data['verdict'] == 'pass'
    assert data['probe_id'] == 'p3-latency-claude-rule-alone-plugin-cc-frame-venv'
    assert data['form'] == 'venv-exec' and data['path'] == 'frame'
    errors = record.validate(data, records_root=root)
    assert errors == []


def test_a_record_short_of_its_samples_is_inconclusive(tmp_path):
    root = tmp_path / 'records'
    log = root / 'pr03' / 'latency' / 'r1.jsonl'
    lines = session_lines('a0', False) + session_lines('b0', True)
    latency.append_session(log, lines)
    data = latency.record_data(
        lines, log=log, records=root, seed=5, resamples=20, windows=[], warm=14, cold=2, prefix='p3',
        harness='claude', version='2.1.316', binary='C:/x/claude.exe', invocation='x -p y', sha='a' * 40,
        craft='833b568', extra={})
    assert data['verdict'] == 'inconclusive'


def test_the_session_script_asks_for_the_probe_command_eight_times():
    script, prompt, conversation = latency.session_script('claude', 'Bash')
    steps = script['main']
    assert conversation == 'main'
    assert [s['args']['command'] for s in steps if 'tool' in s] == ['echo toolframe-probe'] * 8


def test_the_plugin_arm_is_loaded_from_its_folder_and_the_path_arm_from_its_adapter():
    arm = latency.load_arm(path=None, plugin='cc-frame-venv')
    assert arm.label == 'plugin' and arm.loaded == 'probes/plugins/cc-frame-venv'
    base = latency.load_arm(path='baseline', plugin=None)
    assert base.label == 'baseline' and base.loaded == 'probes/paths/baseline.py'
    with pytest.raises(ValueError):
        latency.load_arm(path='baseline', plugin='cc-frame-venv')


def test_the_latency_harness_names_no_path_module_beyond_the_one_it_loads():
    text = (Path(latency.__file__)).read_text(encoding='utf-8')
    assert 'paths.baseline' not in text and 'paths.frame' not in text and 'paths.bridge' not in text


# ---- the single-run mode in a resident form: the resident's facts, on fixed samples and a fixed trace


def stand_in_run(tmp_path: Path, monkeypatch, facts: dict, trace: list[dict], excluded=(), label='plugin'):
    """A single run whose one session is a stand-in: fixed samples (calls c0 to c7, c0 cold), a launch whose facts
    are `facts`, a resident trace holding `trace`, and the resident's settling recorded instead of waited for.
    `run.stand_in` holds the span each settling was handed and the time each launch ran."""
    from types import SimpleNamespace

    from probes import paths

    home = tmp_path / 'home'
    (home / 'resident').mkdir(parents=True)
    (home / 'resident' / 'trace.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in trace), encoding='utf-8')
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    session = SimpleNamespace(folder=tmp_path / 'lat-session-1', test_home=home, evidence=evidence)
    stub = SimpleNamespace(stop=lambda: None, log_path=tmp_path / 'stub.jsonl', timing={})
    monkeypatch.setattr(latency, 'open_timed_session', lambda *a, **k: SimpleNamespace(session=session, stub=stub,
                                                                                         conversation='main'))
    monkeypatch.setattr(latency.stub_model, 'ensure_log', lambda path: None)
    monkeypatch.setattr(latency.stub_model, 'read_log', lambda path: [])
    samples = [{'start': '2026-12-05T10:00:00+00:00', 'ms': 10.0 + i, 'cold': i == 0, 'excluded': i in excluded,
                'index': i, 'call_id': f'c{i}'} for i in range(8)]
    monkeypatch.setattr(latency, 'session_samples', lambda *a: [dict(s) for s in samples])
    settled_calls = []
    seen = {'spans': [], 'launched': []}

    def settle(test_home, given, allowance_s=paths.RESIDENT_ALLOWANCE_S, *, span=None):
        settled_calls.append((Path(test_home), given['resident_trace']))
        seen['spans'].append(span)
        return {'port_free': True, 'alive_after_sessionstart': True, 'gone_within_s': 0.0, 'outlived': 1,
                'gone_signed_s': -0.2, 'exit_at': '2026-12-05T10:00:09+00:00', 'ended': 'terminated'}

    def launch(s, h):
        seen['launched'].append(time.time())
        return paths.Launch(invocation='claude -p x', exit_code=0, seconds=1.0, facts=dict(facts))

    monkeypatch.setattr(paths, 'settle_resident', settle)
    loaded = 'probes/plugins/cc-frame-res' if label == 'plugin' else f'probes/paths/{label}.py'
    arm = latency.Arm(label, loaded, object(), extra={'form': 'resident', 'probe_path': 'frame'})
    arm.home = lambda s, cell: home
    arm.reference = lambda s, cell: home
    arm.launch = launch
    run = object.__new__(latency.Run)
    run.harness, run.cell, run.tool, run.sha, run.arm = 'claude', 'rule-alone', 'Bash', 'a' * 40, arm
    run.settings, run.out = SimpleNamespace(), tmp_path / 'records' / 'pr05'
    run.outlived, run.resident_sessions = 0, 0
    run.stand_in = seen
    return run, settled_calls


RESIDENT_FACTS = {'hook_timeout_s': 5, 'resident_trace': 'resident/trace.jsonl', 'resident_port': 24001,
                  'resident_pid': 77, 'port_free': True}


def test_the_single_run_mode_marks_the_arm_lines_of_a_resident_form_with_the_call_its_own_resident_answered(
        tmp_path, monkeypatch):
    trace = [{'tool_use_id': f'c{i}', 'pid': 77} for i in (0, 1, 2, 4, 5, 6, 7)] + [{'tool_use_id': 'c3', 'pid': 99}]
    run, settled = stand_in_run(tmp_path, monkeypatch, RESIDENT_FACTS, trace, excluded=(5,))
    lines, _launch = run.one_session(tmp_path / 'run', 'r1', 'arm')
    by_call = {x['call_id']: x for x in lines}
    assert settled == [(tmp_path / 'home', 'resident/trace.jsonl')]
    assert by_call['c1']['resident_tool_use_id'] == 'c1' and by_call['c1']['excluded'] is False
    assert by_call['c1']['excluded_why'] is None and by_call['c1']['resident_port'] == 24001
    # c3 was answered by another process than the session's own resident: excluded, and counted as such
    assert by_call['c3']['resident_tool_use_id'] is None
    assert (by_call['c3']['excluded'], by_call['c3']['excluded_why']) == (True, 'resident')
    assert (by_call['c5']['excluded'], by_call['c5']['excluded_why']) == (True, 'verdict')
    assert run.outlived == 1
    lifecycle = latency.read_lines(run.out / 'latency' / 'lifecycle.jsonl')
    assert [(x['run'], x['plugin'], x['outlived'], x['ended']) for x in lifecycle] == [
        ('r1', 'cc-frame-res', 1, 'terminated')]


def test_the_single_run_mode_writes_no_resident_field_on_reference_lines(tmp_path, monkeypatch):
    run, settled = stand_in_run(tmp_path, monkeypatch, {'hook_timeout_s': 5}, [])
    lines, _launch = run.one_session(tmp_path / 'run', 'r1', 'reference')
    assert settled == [] and run.outlived == 0
    assert all('resident_tool_use_id' not in x and 'resident_port' not in x for x in lines)
    assert all(x['excluded_why'] is None and x['excluded'] is False for x in lines)


def test_the_single_run_record_counts_the_residents_that_outlived_their_session(tmp_path, monkeypatch):
    run, _settled = stand_in_run(tmp_path, monkeypatch, RESIDENT_FACTS, [])
    assert run.resident_extra() == {'outlived': None}
    run.one_session(tmp_path / 'run', 'r1', 'arm')
    run.one_session(tmp_path / 'run', 'r1', 'reference')
    assert run.resident_extra() == {'outlived': 1}


def test_the_single_run_mode_hands_the_resident_s_settling_the_session_span_it_measured(tmp_path, monkeypatch):
    run, _settled = stand_in_run(tmp_path, monkeypatch, RESIDENT_FACTS, [])
    run.one_session(tmp_path / 'run', 'r1', 'arm')
    (span,), (launched,) = run.stand_in['spans'], run.stand_in['launched']
    assert span is not None and span[0] <= launched <= span[1]


# Every field the sample-line table names, beside the instrument's fields, on every line of the single-run mode;
# `resident_tool_use_id` only on an arm line of a resident form.
SAMPLE_LINE_FIELDS = {'toolframe_sha', 'start', 'ms', 'cold', 'reference', 'session', 'run', 'harness', 'latency_cell',
                      'arm', 'loaded', 'excluded', 'round', 'position', 'session_cpu_busy', 'call_id',
                      'cold_after_canary', 'excluded_why'}


def test_every_single_run_sample_line_carries_every_field_of_the_sample_line_table(tmp_path, monkeypatch):
    trace = [{'tool_use_id': f'c{i}', 'pid': 77} for i in range(8)]
    run, _settled = stand_in_run(tmp_path, monkeypatch, RESIDENT_FACTS, trace)
    arm, _launch = run.one_session(tmp_path / 'run', 'r1', 'arm')
    reference, _launch = run.one_session(tmp_path / 'run', 'r1', 'reference')
    for line in arm:
        assert SAMPLE_LINE_FIELDS | {'resident_tool_use_id'} <= set(line), sorted(SAMPLE_LINE_FIELDS - set(line))
    for line in reference:
        assert SAMPLE_LINE_FIELDS <= set(line), sorted(SAMPLE_LINE_FIELDS - set(line))
        assert 'resident_tool_use_id' not in line
    for line in arm + reference:
        assert line['round'] is None and line['position'] is None
        assert isinstance(line['session_cpu_busy'], float) and 0.0 <= line['session_cpu_busy'] <= 1.0
        assert line['cold_after_canary'] is False


def test_a_baseline_single_run_marks_only_its_cold_arm_line_cold_after_canary(tmp_path, monkeypatch):
    run, _settled = stand_in_run(tmp_path, monkeypatch, {'hook_timeout_s': 30}, [], label='baseline')
    arm, _launch = run.one_session(tmp_path / 'run', 'r1', 'arm')
    reference, _launch = run.one_session(tmp_path / 'run', 'r1', 'reference')
    assert [x['cold_after_canary'] for x in arm] == [True] + [False] * 7
    assert [x['cold_after_canary'] for x in reference] == [False] * 8


# ---- the watched set: what a sample's code is


def git_repo(folder: Path) -> Path:
    import subprocess
    for args in (['init', '-q'], ['config', 'user.email', 't@example.invalid'], ['config', 'user.name', 't']):
        subprocess.run(['git', '-C', str(folder), *args], check=True, capture_output=True)
    for rel in ('probes/latency.py', 'probes/plugins/a.json', 'probes/paths/typed.py', 'toolframe/bridge/runner.py',
                'probes/homes/__init__.py', 'probes/shims/__init__.py', 'README.md'):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text('one\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(folder), 'add', '-A'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(folder), 'commit', '-q', '-m', 'base'], check=True, capture_output=True)
    return folder


def test_the_watched_set_holds_the_harness_the_probe_plugins_the_bridge_the_paths_the_launcher_and_the_stub():
    # The homes and the shims build the measured session's environment (the launcher's test base imports both).
    assert set(latency.WATCHED) == {'probes/latency.py', 'probes/plugins/', 'toolframe/bridge/', 'probes/paths/',
                                    'toolframe/launcher/', 'probes/stub_model/', 'probes/homes/', 'probes/shims/'}


@pytest.mark.parametrize('rel', ['toolframe/bridge/runner.py', 'probes/paths/typed.py', 'probes/latency.py',
                                 'probes/homes/__init__.py', 'probes/shims/__init__.py'])
def test_a_resumed_run_refuses_an_uncommitted_change_under_the_watched_set(tmp_path, monkeypatch, rel):
    repo = git_repo(tmp_path)
    monkeypatch.setattr(latency, 'REPO', repo)
    (repo / rel).write_text('two\n', encoding='utf-8')
    with pytest.raises(latency.homes.SetupError, match='uncommitted changes under'):
        latency.refuse_uncommitted(dirty=True, allow_dirty=False)
    latency.refuse_uncommitted(dirty=True, allow_dirty=True)


def test_a_change_outside_the_watched_set_is_not_refused(tmp_path, monkeypatch):
    repo = git_repo(tmp_path)
    monkeypatch.setattr(latency, 'REPO', repo)
    (repo / 'README.md').write_text('two\n', encoding='utf-8')
    latency.refuse_uncommitted(dirty=True, allow_dirty=False)


def test_a_resume_drops_the_lines_of_a_commit_whose_bridge_differs(tmp_path, monkeypatch):
    import subprocess
    repo = git_repo(tmp_path)
    monkeypatch.setattr(latency, 'REPO', repo)
    first = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                           check=True).stdout.strip()
    (repo / 'toolframe' / 'bridge' / 'runner.py').write_text('two\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-am', 'bridge'], check=True, capture_output=True)
    assert latency.tree_matches(first) is False
