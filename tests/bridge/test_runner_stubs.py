"""The runner's commands for the events the adapter does not carry yet (`session-start`, `stop`, `batch`) answer with
no entries and say so in the log, and the plan writes those events' entries as losses, listed or not."""

from __future__ import annotations

import pytest

from tests.bridge import helpers
from tests.bridge.helpers import Bridge, envelope, prompt_event, shell_event

EVENTS = {'session-start': 'SessionStart', 'stop': 'Stop', 'batch': 'PostToolBatch'}


def plugin_of_every_event(folder):
    hooks = {
        'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate_pre')]}],
        'SessionStart': [{'matcher': 'startup|resume', 'hooks': [helpers.recording('starter')]}],
        'Stop': [{'hooks': [helpers.recording('stopper')]}],
        'PostToolBatch': [{'hooks': [helpers.recording('batcher')]}],
    }
    return helpers.make_plugin(folder, 'events', hooks)


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    root = plugin_of_every_event(tmp_path / 'roots')
    types = {'PreToolUse': ['shell'], 'SessionStart': [], 'Stop': [], 'PostToolBatch': []}
    return Bridge(tmp_path / 'b', [root], helpers.rows_for(root, types))


def test_the_plan_writes_listed_entries_of_uncarried_events_as_losses(bridge):
    plan = bridge.plan()
    assert plan['ok'] is True
    assert [e['entry'] for e in plan['entries']] == ['events/gate_pre-pre']
    losses = {loss['entry']: loss['why'] for loss in plan['losses']}
    assert set(losses) == {'events/starter-session-start', 'events/stopper-stop', 'events/batcher-post-tool-batch'}
    for entry, why in losses.items():
        assert 'does not run' in why and 'yet' in why, why


@pytest.mark.parametrize('command', sorted(EVENTS))
def test_each_uncarried_command_answers_no_entries_and_says_so_in_its_log_line(bridge, command):
    answer = bridge.run(command, envelope_data=envelope(prompt_event('hi'), bridge.work))[0]
    assert answer['entries'] == [] and answer['clean'] is True
    assert EVENTS[command] in answer['note']
    (line,) = [line for line in bridge.log() if line['command'] == command]
    assert line['entries'] == [] and EVENTS[command] in line['note']
    assert {loss['entry'] for loss in line['losses']} >= {'events/starter-session-start'}
    for script in ('starter', 'stopper', 'batcher'):
        assert bridge.recorded('events', script) == []


def test_an_uncarried_command_with_a_broken_envelope_still_answers(bridge):
    answer = bridge.run('stop', envelope_data={'event': 'not an object'})[0]
    assert answer['entries'] == []


def test_the_carried_events_run_as_before_beside_them(bridge):
    answer = bridge.run('pre', envelope_data=envelope(shell_event('echo hi'), bridge.work))[0]
    assert answer['decision'] == 'none'
    assert len(bridge.recorded('events', 'gate_pre')) == 1
