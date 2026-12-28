"""The load canary's refusal: its limit, the reason the plugin gave and the folder of the evidence, in both branches.

A stand-in opencode (a command file running a Python script) plays the canary's session: it writes the markers a
scenario names into the canary's work folder, appends the scenario's lines to the plugin's bridge log in the canary's
data folder, and sleeps when the scenario says so.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from toolframe.launcher import canary

STAND_IN = r'''
import json, os, sys, time
from pathlib import Path
scenario = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
nonce = os.environ['TOOLFRAME_CANARY_NONCE']
for name in scenario.get('markers', []):
    Path(f'{name}-{nonce}.marker').write_text('probe', encoding='utf-8')
log = Path(scenario['data']) / 'bridge-log.jsonl'
log.parent.mkdir(parents=True, exist_ok=True)
with open(log, 'a', encoding='utf-8') as out:
    for line in scenario.get('log', []):
        out.write(json.dumps(line) + '\n')
time.sleep(scenario.get('sleep', 0))
'''


def setup_failed(reason: str) -> dict:
    return {'time': '2026-12-24T00:00:00Z', 'source': 'plugin', 'command': 'setup-failed', 'reason': reason}


def run_canary(tmp_path: Path, scenario: dict, **kwargs) -> tuple[dict, Path]:
    folder = tmp_path / 'canary'
    data = folder / 'data'
    script = tmp_path / 'stand_in.py'
    script.write_text(STAND_IN, encoding='utf-8')
    spec = tmp_path / 'scenario.json'
    spec.write_text(json.dumps({**scenario, 'data': str(data)}), encoding='utf-8')
    binary = tmp_path / 'opencode.cmd'
    binary.write_text(f'@"{sys.executable}" -I -B "{script}" "{spec}"\r\n', encoding='utf-8')
    config = {'providers': {'stub': {'settings': {}}},
              'plugins': [{'options': {'data_folder': data.as_posix()}}]}
    result = canary.run(binary=binary, config=config, folder=folder, env=dict(os.environ), model='stub-model',
                        write_config=lambda path, c: path.write_text(json.dumps(c)), **kwargs)
    return result, folder


def test_the_canary_s_limit_is_300_s():
    assert canary.TIMEOUT_S == 300


def test_a_failed_setup_s_reason_and_the_evidence_folder_are_named(tmp_path):
    result, folder = run_canary(tmp_path, {'log': [setup_failed("the runner's plan exited 1, which is a failure")]})
    reason = result['reason']
    assert result['ok'] is False
    assert reason.startswith('the canary failed (refused_present, allow_present not met)'), reason
    assert "the runner's plan exited 1, which is a failure" in reason, reason
    assert str(folder) in reason, reason
    assert 'not loaded and working' not in reason


def test_with_the_refused_marker_present_the_refusal_does_not_say_the_adapter_is_not_loaded(tmp_path):
    result, folder = run_canary(tmp_path, {'markers': ['refused']})
    reason = result['reason']
    assert reason.startswith('the canary failed (allow_present not met)'), reason
    assert 'not loaded' not in reason, reason
    assert 'loaded' in reason and str(folder) in reason, reason


def test_with_the_refused_marker_absent_the_refusal_says_the_canary_rule_was_not_reached(tmp_path):
    result, _ = run_canary(tmp_path, {})
    reason = result['reason']
    assert reason.startswith('the canary failed (refused_present, allow_present not met)'), reason
    assert 'did not load' in reason, reason


def test_a_timed_out_canary_names_the_plugin_s_reason_and_the_evidence_folder(tmp_path):
    # The limit is injected at 10 s, room for the stand-in to start and write its setup failure on a loaded machine;
    # then it sleeps 60 s.
    result, folder = run_canary(tmp_path, {'log': [setup_failed("the runner's plan did not answer within 30000 ms")],
                                           'sleep': 60}, timeout_s=10)
    reason = result['reason']
    assert result['ok'] is False and 'stopped' not in result
    assert reason.startswith('the canary timed out after 10 s'), reason
    assert 'the canary failed (' not in reason
    assert "the runner's plan did not answer within 30000 ms" in reason, reason
    assert str(folder) in reason, reason


def test_the_plugin_s_reason_is_limited_in_length_and_cleaned_of_control_characters(tmp_path):
    long = 'the plan failed: \x1b[31mred\x1b[0m\r\nsecond line ' + 'x' * 2000
    result, _ = run_canary(tmp_path, {'log': [setup_failed(long)]})
    reason = result['reason']
    assert '\x1b' not in reason and '\r' not in reason and '\n' not in reason, repr(reason)
    assert 'the plan failed: ' in reason
    assert 'x' * 400 not in reason, len(reason)
    assert len(reason) < 1000 + len(str(tmp_path)), len(reason)


def test_with_no_reason_in_the_log_the_refusal_says_so(tmp_path):
    result, _ = run_canary(tmp_path, {'markers': ['refused']})
    assert 'the plugin logged no reason' in result['reason'], result['reason']


def test_the_last_setup_failure_is_the_one_named(tmp_path):
    result, _ = run_canary(tmp_path, {'log': [setup_failed('first reason'), {'source': 'runner', 'command': 'plan'},
                                              setup_failed('second reason')]})
    assert 'second reason' in result['reason'] and 'first reason' not in result['reason'], result['reason']


def test_a_first_call_that_ran_fails_the_canary_even_with_the_other_markers(tmp_path):
    # The deny marker is written only when the canary's first call ran: the guard did not block it.
    result, folder = run_canary(tmp_path, {'markers': ['refused', 'deny', 'allow']})
    assert result['ok'] is False
    assert result['reason'].startswith('the canary failed (deny_absent not met)'), result['reason']
    assert str(folder) in result['reason']


def test_the_canary_passes_with_the_refused_and_allow_markers_and_no_deny_marker(tmp_path):
    result, _ = run_canary(tmp_path, {'markers': ['refused', 'allow']})
    assert result['ok'] is True, result
    assert result['markers'] == {'refused_present': True, 'deny_absent': True, 'allow_present': True}
