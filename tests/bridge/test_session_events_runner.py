"""The runner's session events: SessionStart by source, Stop, PostToolBatch, the contexts each event's entries give
(prompt, session start, post call, Stop), the prompt's origin and command line, and the narrowed prompt mark."""

from __future__ import annotations

import hashlib
import json

import pytest

from tests.bridge import helpers
from tests.bridge.helpers import Bridge, after_event, envelope, prompt_event, shell_event

SESSION_TYPES = {'PreToolUse': ['shell'], 'PostToolUse': ['shell'], 'UserPromptSubmit': [], 'SessionStart': [],
                 'Stop': [], 'PostToolBatch': []}
JSON_CONTEXT = json.dumps({'hookSpecificOutput': {'hookEventName': 'X', 'additionalContext': 'json context'}})
BLOCK = json.dumps({'decision': 'block', 'reason': 'keep going, the block says'})


def every_event_plugin(folder):
    hooks = {
        'SessionStart': [
            {'matcher': 'startup|resume', 'hooks': [helpers.recording('start_open', '--stdout', 'plain start\r\n')]},
            {'matcher': 'compact', 'hooks': [helpers.recording('start_compact', '--stdout', JSON_CONTEXT)]},
            {'matcher': '', 'hooks': [helpers.recording('start_any')]},
        ],
        'Stop': [{'hooks': [helpers.recording('stopper', '--stdout', BLOCK)]}],
        'PostToolBatch': [{'hooks': [helpers.recording('batcher', '--stdout', JSON_CONTEXT)]}],
        'UserPromptSubmit': [{'hooks': [helpers.recording('prompter', '--stdout', 'plain prompt context\n')]}],
        'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate_pre')]}],
        'PostToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('poster', '--stdout', JSON_CONTEXT)]}],
    }
    return helpers.make_plugin(folder, 'events', hooks)


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    root = every_event_plugin(tmp_path / 'roots')
    return Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))


def start_envelope(bridge: Bridge, source: str, detail: str, *, session: str = 'ses_root') -> dict:
    data = envelope(prompt_event('hello', session=session), bridge.work)
    data.update(source=source, session_start_detail=detail, start_folder=str(bridge.work / 'started'),
                route='prompt')
    return data


def payload_of(bridge: Bridge, script: str) -> dict:
    return bridge.recorded('events', script)[-1]['payload']


def runner_line(bridge: Bridge, command: str) -> dict:
    return [line for line in bridge.log() if line['command'] == command][-1]


# ---- the plan


def test_the_plan_carries_session_start_stop_and_post_tool_batch_entries(bridge):
    plan = bridge.plan()
    events = {e['entry']: e['event'] for e in plan['entries']}
    assert events['events/start_open-session-start'] == 'SessionStart'
    assert events['events/stopper-stop'] == 'Stop'
    assert events['events/batcher-post-tool-batch'] == 'PostToolBatch'
    assert not [loss for loss in plan['losses'] if 'does not run' in loss['why']]
    for entry in plan['entries']:
        if entry['event'] in ('SessionStart', 'Stop', 'PostToolBatch'):
            assert entry['types'] == []


# ---- SessionStart


def test_session_start_runs_the_entries_whose_matcher_names_the_source(bridge):
    bridge.run('session-start', envelope_data=start_envelope(bridge, 'startup', 'new'))
    assert len(bridge.recorded('events', 'start_open')) == 1
    assert len(bridge.recorded('events', 'start_any')) == 1
    assert bridge.recorded('events', 'start_compact') == []
    bridge.run('session-start', envelope_data=start_envelope(bridge, 'compact', 'compaction'))
    assert len(bridge.recorded('events', 'start_compact')) == 1
    assert len(bridge.recorded('events', 'start_open')) == 1
    assert len(bridge.recorded('events', 'start_any')) == 2


def test_the_session_start_payload_carries_the_source_the_agent_folder_and_the_start_fields(bridge):
    bridge.run('session-start', envelope_data=start_envelope(bridge, 'resume', 'fork', session='ses_x'))
    got = payload_of(bridge, 'start_open')
    assert got['hook_event_name'] == 'SessionStart'
    assert got['source'] == 'resume'
    assert got['session_id'] == 'ses_x'
    assert got['cwd'] == str(bridge.work)
    assert 'transcript_path' not in got
    ext = got['toolframe']
    assert ext['start_folder'] == str(bridge.work / 'started')
    assert ext['session_start_detail'] == 'fork'
    assert ext['route'] == 'prompt'
    assert ext['prompt_origin'] is None


def test_session_start_contexts_are_read_from_json_and_from_plain_stdout(bridge):
    answer = bridge.run('session-start', envelope_data=start_envelope(bridge, 'startup', 'new'))[0]
    contexts = {e['entry']: e['context'] for e in answer['entries']}
    assert contexts['events/start_open-session-start'] == 'plain start'
    assert contexts['events/start_any-session-start'] is None
    answer = bridge.run('session-start', envelope_data=start_envelope(bridge, 'compact', 'compaction'))[0]
    contexts = {e['entry']: e['context'] for e in answer['entries']}
    assert contexts['events/start_compact-session-start'] == 'json context'


def test_a_context_is_logged_by_its_length_and_sha256_never_its_text(bridge):
    bridge.run('session-start', envelope_data=start_envelope(bridge, 'startup', 'new'))
    line = runner_line(bridge, 'session-start')
    text = json.dumps(line)
    assert 'plain start' not in text
    (ending,) = [e for e in line['entries'] if e['entry'] == 'events/start_open-session-start']
    assert ending['context'] == {'length': len('plain start'),
                                 'sha256': hashlib.sha256('plain start'.encode('utf-8')).hexdigest()}


@pytest.mark.parametrize('event, args, text', [
    ('Stop', ('--stdout', json.dumps({'decision': 'block', 'reason': 'secret stop reason'})), 'secret stop reason'),
    ('Stop', ('--stderr', 'secret stop stderr\n', '--exit', '2'), 'secret stop stderr'),
    ('PostToolUse', ('--stdout', json.dumps({'decision': 'block', 'reason': 'secret post reason'})),
     'secret post reason'),
])
def test_a_block_s_reason_is_logged_by_its_length_and_sha256_never_its_text(tmp_path, event, args, text):
    group = {'matcher': 'Bash'} if event == 'PostToolUse' else {}
    root = helpers.make_plugin(tmp_path / 'roots', 'blocks', {event: [{**group, 'hooks': [
        helpers.recording('b', *args)]}]})
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    if event == 'Stop':
        bridge.run('stop', envelope_data=stop_envelope(bridge))
    else:
        bridge.post('echo hi')
    line = runner_line(bridge, 'stop' if event == 'Stop' else 'post')
    assert text not in json.dumps(line)
    (ending,) = line['entries']
    assert ending['reason'] == {'length': len(text), 'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


@pytest.mark.parametrize('event', ['PostToolUse', 'Stop'])
def test_a_failure_s_reason_is_logged_as_its_text(tmp_path, event):
    # Only a reason that repeats what the ending hands on is kept by its digest; a failure's reason is the cause
    # `status` shows, so it stays text.
    group = {'matcher': 'Bash'} if event == 'PostToolUse' else {}
    root = helpers.make_plugin(tmp_path / 'roots', 'fails', {event: [{**group, 'hooks': [
        helpers.recording('f', '--stderr', 'it broke\n', '--exit', '1')]}]})
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    if event == 'Stop':
        bridge.run('stop', envelope_data=stop_envelope(bridge))
    else:
        bridge.post('echo hi')
    (ending,) = runner_line(bridge, 'stop' if event == 'Stop' else 'post')['entries']
    assert ending['ending'] == 'failure', ending
    assert isinstance(ending['reason'], str) and ending['reason'].startswith('exited 1'), ending


def test_a_failed_session_start_entry_gives_no_context_and_refuses_nothing(tmp_path):
    hooks = {'SessionStart': [{'hooks': [helpers.recording('broken', '--stdout', 'text', '--exit', '1')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'broken', hooks)
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    data = envelope(prompt_event('hi'), bridge.work)
    data.update(source='startup', session_start_detail='new', start_folder=str(bridge.work), route='prompt')
    answer = bridge.run('session-start', envelope_data=data)[0]
    (ending,) = answer['entries']
    assert ending['ending'] == 'failure' and ending['context'] is None
    assert not bridge.mark('ses_root').exists()


# ---- Stop


def stop_envelope(bridge: Bridge, *, active: bool = False, last: str = 'the last answer') -> dict:
    data = envelope({'sessionID': 'ses_root', 'background': [{'id': 'b1'}]}, bridge.work)
    data.update(stop_hook_active=active, last_assistant_message=last, route='experimental.idle')
    return data


def test_the_stop_payload_carries_the_last_message_the_background_list_and_stop_hook_active(bridge):
    bridge.run('stop', envelope_data=stop_envelope(bridge, active=True))
    got = payload_of(bridge, 'stopper')
    assert got['hook_event_name'] == 'Stop'
    assert got['stop_hook_active'] is True
    assert got['last_assistant_message'] == 'the last answer'
    assert got['background_tasks'] == [{'id': 'b1'}]
    assert got['cwd'] == str(bridge.work)
    assert got['toolframe']['route'] == 'experimental.idle'


@pytest.mark.parametrize('args, cont, context', [
    (('--stdout', BLOCK), 'keep going, the block says', None),
    (('--stderr', 'stop reason on stderr\r\n', '--exit', '2'), 'stop reason on stderr', None),
    (('--stdout', json.dumps({'hookSpecificOutput': {'hookEventName': 'Stop', 'additionalContext': 'advice'}})),
     None, 'advice'),
    (('--stdout', 'plain text is not read at Stop'), None, None),
])
def test_a_stop_ending_asks_to_continue_on_a_block_or_exit_2_and_gives_a_context_for_additional_context(
        tmp_path, args, cont, context):
    root = helpers.make_plugin(tmp_path / 'roots', 'stops', {'Stop': [{'hooks': [helpers.recording('s', *args)]}]})
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    answer = bridge.run('stop', envelope_data=stop_envelope(bridge))[0]
    (ending,) = answer['entries']
    assert ending['continue'] == cont
    assert ending['context'] == context


# ---- PostToolBatch


def test_the_batch_payload_lists_every_call_of_the_step_in_order_with_text_responses_and_refusals(bridge):
    ran = after_event('echo one', output='one\n', call='call_a')
    refused = shell_event('echo two', call='call_b')
    data = envelope({'sessionID': 'ses_root', 'messageID': 'msg_1'}, bridge.work)
    data.update(route='context', calls=[
        {'before': shell_event('echo one', call='call_a'), 'after': ran, 'refused': None},
        {'before': refused, 'after': None, 'refused': '[toolframe bridge] refused for the test'},
    ])
    answer = bridge.run('batch', envelope_data=data)[0]
    assert [e['entry'] for e in answer['entries']] == ['events/batcher-post-tool-batch']
    got = payload_of(bridge, 'batcher')
    assert got['hook_event_name'] == 'PostToolBatch'
    calls = got['tool_calls']
    assert [c['tool_use_id'] for c in calls] == ['call_a', 'call_b']
    assert calls[0]['tool_name'] == 'shell' and calls[0]['tool_input'] == {'command': 'echo one'}
    assert calls[0]['tool_response'] == 'one\n'
    assert calls[0]['tool_profile']['name'] == 'shell'
    assert calls[1]['tool_response'] == '[toolframe bridge] refused for the test'
    assert got['toolframe']['route'] == 'context'
    # PostToolBatch honours no output: its context is logged, never handed on.
    assert answer.get('contexts', []) == []



def batch_outcomes(bridge: Bridge, calls: list[dict]) -> list[str]:
    """The `call_outcomes` of the batch payload the runner builds for one step of `calls`."""
    data = envelope({'sessionID': 'ses_root', 'messageID': 'msg_1'}, bridge.work)
    data.update(route='context', calls=calls)
    bridge.run('batch', envelope_data=data)
    got = payload_of(bridge, 'batcher')
    assert len(got['toolframe']['call_outcomes']) == len(got['tool_calls'])
    return got['toolframe']['call_outcomes']


def test_a_call_that_completed_is_ok_in_the_batch_outcomes(bridge):
    calls = [{'before': shell_event('echo one', call='call_a'),
              'after': after_event('echo one', output='one\n', call='call_a'), 'refused': None}]
    assert batch_outcomes(bridge, calls) == ['ok']


def test_a_call_the_adapter_refused_is_refused_in_the_batch_outcomes(bridge):
    calls = [{'before': shell_event('echo two', call='call_b'), 'after': None,
              'refused': '[toolframe bridge] refused for the test'}]
    assert batch_outcomes(bridge, calls) == ['refused']


def test_a_call_that_ended_with_an_error_is_error_even_when_its_message_reads_like_success(bridge):
    failed = after_event('echo three', exit_code=None, output='one\n', call='call_c')
    calls = [{'before': shell_event('echo three', call='call_c'), 'after': failed, 'refused': None}]
    assert batch_outcomes(bridge, calls) == ['error']


def test_a_call_that_started_and_never_ended_is_interrupted_in_the_batch_outcomes(bridge):
    calls = [{'before': shell_event('echo four', call='call_d'), 'after': None, 'refused': None}]
    assert batch_outcomes(bridge, calls) == ['interrupted']


def test_a_call_whose_recorded_state_is_neither_completed_nor_error_is_unknown(bridge):
    running = shell_event('echo five', call='call_e')
    running['status'] = 'running'
    no_status = shell_event('echo six', call='call_f')
    calls = [{'before': shell_event('echo five', call='call_e'), 'after': running, 'refused': None},
             {'before': shell_event('echo six', call='call_f'), 'after': no_status, 'refused': None}]
    assert batch_outcomes(bridge, calls) == ['unknown', 'unknown']


def test_a_refused_call_whose_refusal_text_reads_like_success_is_still_refused(bridge):
    ran = after_event('echo one', output='Wrote file successfully.', call='call_a')
    calls = [{'before': shell_event('echo one', call='call_a'), 'after': ran, 'refused': None},
             {'before': shell_event('echo two', call='call_b'), 'after': None,
              'refused': 'Wrote file successfully.'}]
    assert batch_outcomes(bridge, calls) == ['ok', 'refused']


def test_the_outcomes_follow_the_order_of_the_calls(bridge):
    calls = [{'before': shell_event('a', call='call_1'), 'after': None, 'refused': 'no'},
             {'before': shell_event('b', call='call_2'), 'after': after_event('b', call='call_2'), 'refused': None},
             {'before': shell_event('c', call='call_3'), 'after': after_event('c', exit_code=None, call='call_3'),
              'refused': None}]
    assert batch_outcomes(bridge, calls) == ['refused', 'ok', 'error']

# ---- UserPromptSubmit


def test_a_prompt_entry_s_plain_stdout_and_json_context_are_contexts(bridge):
    answer = bridge.run('prompt', envelope_data=envelope(prompt_event('hi'), bridge.work))[0]
    assert {e['entry']: e['context'] for e in answer['entries']} == {'events/prompter-prompt': 'plain prompt context'}


def test_a_prompt_s_origin_is_null_when_the_envelope_names_none_and_follows_the_envelope(bridge):
    bridge.run('prompt', envelope_data=envelope(prompt_event('"typed"'), bridge.work))
    got = payload_of(bridge, 'prompter')
    assert got['prompt'] == 'typed'
    assert got['toolframe']['prompt_origin'] is None
    data = envelope(prompt_event('typed in the session'), bridge.work)
    data['prompt_origin'] = 'plugin'
    bridge.run('prompt', envelope_data=data)
    assert payload_of(bridge, 'prompter')['toolframe']['prompt_origin'] == 'plugin'
    for owner in ('harness', 'command'):
        data['prompt_origin'] = owner
        bridge.run('prompt', envelope_data=data)
        assert payload_of(bridge, 'prompter')['toolframe']['prompt_origin'] is None
    data = envelope(prompt_event('sent by the adapter'), bridge.work)
    data['prompt_origin'] = 'adapter'
    bridge.run('prompt', envelope_data=data)
    assert payload_of(bridge, 'prompter')['toolframe']['prompt_origin'] == 'adapter'


def test_a_command_s_prompt_is_its_command_line_not_the_expanded_template(bridge):
    data = envelope(prompt_event('The expanded template of the command.'), bridge.work)
    data.update(prompt_origin='plugin', command_line='/demo:run alpha "beta gamma"')
    bridge.run('prompt', envelope_data=data)
    got = payload_of(bridge, 'prompter')
    assert got['prompt'] == '/demo:run alpha "beta gamma"'
    assert got['toolframe']['prompt_origin'] == 'plugin'


def marks_plugin(tmp_path, marks: bool):
    hooks = {'UserPromptSubmit': [{'hooks': [helpers.standin('fails', '--exit', '1')]}],
             'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'marks', hooks)
    rows = helpers.rows_for(root)
    for row in rows:
        if row['event'] == 'UserPromptSubmit':
            row['marks_session'] = marks
    return Bridge(tmp_path / 'b', [root], rows)


def test_a_failing_prompt_entry_whose_row_marks_the_session_leaves_the_mark(tmp_path):
    bridge = marks_plugin(tmp_path, True)
    answer = bridge.prompt('hi')
    assert answer['clean'] is False and bridge.mark('ses_root').exists()


def test_a_failing_prompt_entry_whose_row_does_not_mark_the_session_is_logged_and_refuses_nothing(tmp_path):
    bridge = marks_plugin(tmp_path, False)
    answer = bridge.prompt('hi')
    assert answer['clean'] is True and not bridge.mark('ses_root').exists()
    assert answer['entries'][0]['ending'] == 'failure'
    assert bridge.pre('echo hi')['decision'] == 'none'


# ---- PostToolUse


@pytest.mark.parametrize('args, context', [
    (('--stdout', JSON_CONTEXT), 'json context'),
    (('--stdout', BLOCK), 'keep going, the block says'),
    (('--stdout', 'plain stdout is not context after a call'), None),
])
def test_a_post_entry_s_context_is_its_json_context_or_its_block_reason_never_plain_stdout(tmp_path, args, context):
    root = helpers.make_plugin(tmp_path / 'roots', 'posts',
                               {'PostToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('p', *args)]}]})
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    answer = bridge.post('echo hi')
    assert [e['context'] for e in answer['entries']] == [context]


# A context holding a lone surrogate (a JSON escape no UTF-8 text can carry) cannot be hashed, so the handler raises.
LONE_SURROGATE = '{"hookSpecificOutput": {"hookEventName": "X", "additionalContext": "\\ud83d"}}'


@pytest.mark.parametrize('event', ['PostToolUse', 'Stop'])
def test_a_runner_that_fails_inside_a_command_writes_a_log_line_with_its_error(tmp_path, event):
    group = {'matcher': 'Bash'} if event == 'PostToolUse' else {}
    root = helpers.make_plugin(tmp_path / 'roots', 'odd', {event: [{**group, 'hooks': [
        helpers.recording('o', '--stdout', LONE_SURROGATE)]}]})
    bridge = Bridge(tmp_path / 'b', [root], helpers.rows_for(root, SESSION_TYPES))
    command = 'post' if event == 'PostToolUse' else 'stop'
    answer = bridge.post('echo hi') if command == 'post' else bridge.run('stop', envelope_data=stop_envelope(bridge))[0]
    assert answer == {'entries': [], 'clean': False}
    assert len(bridge.recorded('odd', 'o')) == 1  # the entry ran, so the failure came after it
    line = runner_line(bridge, command)
    assert line['refusals'] == ['failure']
    assert 'UnicodeEncodeError' in line['error']


# ---- the extension object


def test_a_pre_payload_names_its_route_and_leaves_the_session_fields_null(bridge):
    bridge.pre('echo hi')
    ext = payload_of(bridge, 'gate_pre')['toolframe']
    assert ext['route'] == 'execute.before'
    assert ext['prompt_origin'] is None and ext['start_folder'] is None and ext['session_start_detail'] is None
    assert ext['call_outcomes'] is None
