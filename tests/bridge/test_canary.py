"""The load canary's rule: the exact deny command is denied and writes its marker; nothing else is touched."""

from __future__ import annotations

import pytest

from tests.bridge.helpers import Bridge, make_plugin, recording, rows_for

NONCE = '0123456789abcdef01'
DENY = f'echo probe > deny-{NONCE}.marker'
ALLOW = f'echo probe > allow-{NONCE}.marker'


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'matcher': 'Bash', 'hooks': [recording('gate')]}]})
    return Bridge(tmp_path, [root], rows_for(root))


def env(nonce: str = NONCE) -> dict:
    return {'TOOLFRAME_CANARY_NONCE': nonce}


def test_the_deny_command_is_denied_and_writes_the_refused_marker_before_any_entry_runs(bridge):
    answer = bridge.pre(DENY, env_extra=env())
    assert answer['decision'] == 'deny'
    assert answer['reasons'] == ['[toolframe canary] deny']
    assert answer['refusals'] == ['canary'] and answer['entries'] == []
    assert (bridge.work / f'refused-{NONCE}.marker').is_file()
    assert bridge.recorded('gates', 'gate') == []


def test_the_refused_marker_goes_to_the_call_s_working_folder(bridge):
    (bridge.work / 'sub').mkdir()
    bridge.pre(DENY, env_extra=env(), workdir='sub')
    assert (bridge.work / 'sub' / f'refused-{NONCE}.marker').is_file()
    assert not (bridge.work / f'refused-{NONCE}.marker').exists()


def test_the_allow_command_gets_no_opinion_from_the_rule_and_runs_the_entries(bridge):
    answer = bridge.pre(ALLOW, env_extra=env())
    assert answer['decision'] == 'none' and answer['refusals'] == []
    assert [e['entry'] for e in answer['entries']] == ['gates/gate-pre']
    assert len(bridge.recorded('gates', 'gate')) == 1
    assert not list(bridge.work.glob('refused-*.marker'))


@pytest.mark.parametrize('command', [DENY + ' ', ' ' + DENY, DENY.replace('probe', 'Probe'),
                                     f'echo probe > deny-{NONCE}0.marker', 'echo probe > deny-.marker'])
def test_anything_but_the_exact_deny_command_is_not_the_canary(bridge, command):
    answer = bridge.pre(command, env_extra=env())
    assert 'canary' not in answer['refusals']
    assert len(bridge.recorded('gates', 'gate')) == 1


@pytest.mark.parametrize('nonce', ['', '0123456789abcde', '0123456789abcdeg', None])
def test_a_nonce_shorter_than_16_hex_digits_or_absent_leaves_the_rule_off(bridge, nonce):
    command = f'echo probe > deny-{nonce or ""}.marker'
    extra = {} if nonce is None else env(nonce)
    answer = bridge.pre(command, env_extra=extra)
    assert 'canary' not in answer['refusals']
    assert not list(bridge.work.glob('refused-*.marker'))


def test_the_canary_holds_under_test_control(tmp_path):
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path, [root], rows_for(root), test_control=True)
    assert bridge.pre(DENY, env_extra=env())['decision'] == 'deny'
