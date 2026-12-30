"""The parity package's tables and converter, apart from any run: the class of each hook entry, how every Claude Code
event the entries use becomes the opencode hooks and events that carry it, how each side's ending is read for an
output, and how what the plugin delivered is found for one entry."""

from __future__ import annotations

import hashlib
import json

import pytest

from toolframe.bridge import entries, parity
from toolframe.bridge.parity import classes, convert, reading

SESSION = 'ses_fixture'
FOLDER = 'C:/w/repo'


def raw(data: object) -> bytes:
    return json.dumps(data).encode('utf-8')


# ---- the classes


def test_the_table_names_the_sixteen_entries_three_of_them_written_losses():
    assert len(classes.ENTRIES) == 13
    assert len(classes.LOSSES) == 3
    assert set(classes.LOSSES) == {'session-workflow/feedback_nudge-session-start',
                                   'session-workflow/feedback_nudge-prompt',
                                   'session-workflow/panel-session-start'}
    assert not set(classes.LOSSES) & set(classes.ENTRIES)
    assert all(reason for reason in classes.LOSSES.values())


def test_every_hook_entry_of_the_pinned_clone_has_a_class_or_a_written_loss(craft):
    roots = [root for root in sorted((craft / 'plugins').iterdir()) if (root / 'hooks' / 'hooks.json').is_file()]
    held = {entry.id for root in roots for entry in entries.read_plugin(root).entries}
    assert held == set(classes.ENTRIES) | set(classes.LOSSES)


def test_the_counts_by_first_class_are_three_decision_five_output_five_state_and_four_checks():
    first = [spec.classes[0] for spec in classes.ENTRIES.values()]
    assert (first.count('decision'), first.count('output'), first.count('state')) == (3, 5, 5)
    checks = sorted(spec.acceptance_check for spec in classes.ENTRIES.values() if spec.acceptance_check)
    assert checks == ['anchor-reinjection', 'dispatch-hint', 'final-block-advice', 'ruff-after-write']


def test_each_entry_s_classes_are_drawn_from_the_three_in_the_table_s_order():
    order = ('decision', 'output', 'state')
    for entry, spec in classes.ENTRIES.items():
        assert spec.classes, entry
        assert list(spec.classes) == sorted(spec.classes, key=order.index), entry
    assert classes.ENTRIES['session-workflow/anchor_inject-post'].classes == ('output', 'state')


def test_only_the_owner_gate_s_prompt_entry_marks_the_session():
    marked = [entry for entry, spec in classes.ENTRIES.items() if spec.marks_session]
    assert marked == ['session-workflow/owner_acts_gate-prompt']


def test_wave_one_holds_phase_one_s_five_entries():
    wave_one = [entry for entry, spec in classes.ENTRIES.items() if spec.wave == 1]
    assert sorted(wave_one) == sorted(['engineering-discipline/uv_enforce-pre', 'session-workflow/series_guard-pre',
                                       'session-workflow/series_guard-post', 'session-workflow/owner_acts_gate-pre',
                                       'session-workflow/owner_acts_gate-prompt'])


def test_a_session_start_stop_or_batch_entry_names_no_types():
    for entry, spec in classes.ENTRIES.items():
        if spec.event in ('SessionStart', 'Stop', 'PostToolBatch', 'UserPromptSubmit'):
            assert spec.types == (), entry
        else:
            assert spec.types, entry
    assert classes.ENTRIES['session-workflow/owner_acts_gate-pre'].types == ('shell', 'file.modify')


def test_the_package_keeps_phase_one_s_names():
    assert list(parity.TARGETS) == list(classes.ENTRIES)
    for name in ('main', 'classify', 'direct_decision', 'ending_decision', 'direct_clean', 'ending_clean',
                 'enforcement_problems', 'to_event', 'judge', 'LISTED_ROWS', 'SKIPS', 'COUNTS'):
        assert hasattr(parity, name), name


# ---- the converter


def hooks_of(actions: list[dict]) -> list[str]:
    return [action.get('hook') or action['op'] for action in actions if action['op'] != 'session']


def test_a_shell_call_becomes_execute_before_and_its_result_execute_after():
    pre = {'session_id': SESSION, 'hook_event_name': 'PreToolUse', 'cwd': FOLDER, 'tool_name': 'Bash',
           'tool_input': {'command': 'ls'}}
    converted = convert.to_actions(pre, call_id='c1', agent_folder=FOLDER)
    assert hooks_of(converted.actions) == ['execute.before']
    assert converted.actions[0]['event']['tool'] == 'shell'
    post = dict(pre, hook_event_name='PostToolUse', tool_response={'stdout': 'x'})
    converted = convert.to_actions(post, call_id='c2', agent_folder=FOLDER)
    assert hooks_of(converted.actions) == ['execute.after']
    assert converted.actions[0]['event']['result']['output']['exit'] == 0


def test_write_and_edit_become_opencode_s_write_and_edit_with_their_fields():
    write = {'session_id': SESSION, 'hook_event_name': 'PreToolUse', 'cwd': FOLDER, 'tool_name': 'Write',
             'tool_input': {'file_path': 'C:/w/repo/a.py', 'content': 'x = 1\n'}}
    event = convert.to_actions(write, call_id='c1', agent_folder=FOLDER).actions[0]['event']
    assert (event['tool'], event['input']) == ('write', {'path': 'C:/w/repo/a.py', 'content': 'x = 1\n'})
    edit = dict(write, tool_name='Edit', tool_input={'file_path': 'a.py', 'old_string': 'x', 'new_string': 'y',
                                                     'replace_all': True})
    event = convert.to_actions(edit, call_id='c2', agent_folder=FOLDER).actions[0]['event']
    assert (event['tool'], event['input']) == ('edit', {'path': 'a.py', 'oldString': 'x', 'newString': 'y',
                                                        'replaceAll': True})


def test_a_multi_edit_becomes_a_patch_with_one_update_file():
    multi = {'session_id': SESSION, 'hook_event_name': 'PreToolUse', 'cwd': FOLDER, 'tool_name': 'MultiEdit',
             'tool_input': {'file_path': 'C:/w/repo/a.py',
                            'edits': [{'old_string': 'a', 'new_string': 'b'}, {'old_string': 'c', 'new_string': 'd'}]}}
    event = convert.to_actions(multi, call_id='c1', agent_folder=FOLDER).actions[0]['event']
    assert event['tool'] == 'patch'
    text = event['input']['patchText']
    lines = text.splitlines()
    assert lines[0] == '*** Begin Patch' and lines[-1] == '*** End Patch'
    assert [line for line in lines if line.startswith('*** Update File:')] == ['*** Update File: C:/w/repo/a.py']
    assert sum(line.startswith('*** ') for line in lines) == 3
    assert '-a' in lines and '+b' in lines and '-c' in lines and '+d' in lines


def test_a_file_tool_result_becomes_a_completed_execute_after_and_an_error_text_a_failed_one():
    post = {'session_id': SESSION, 'hook_event_name': 'PostToolUse', 'cwd': FOLDER, 'tool_name': 'Write',
            'tool_input': {'file_path': 'a.py', 'content': ''}, 'tool_response': {'filePath': 'a.py'}}
    event = convert.to_actions(post, call_id='c1', agent_folder=FOLDER).actions[0]['event']
    assert event['status'] == 'completed'
    assert event['result']['output']['target'] == 'C:/w/repo/a.py'
    failed = dict(post, tool_response='Unable to write a.py')
    event = convert.to_actions(failed, call_id='c2', agent_folder=FOLDER).actions[0]['event']
    assert event['status'] == 'error' and event['error']['message'] == 'Unable to write a.py'


def test_a_prompt_becomes_the_prompt_hook_in_the_quote_pair():
    data = {'session_id': SESSION, 'hook_event_name': 'UserPromptSubmit', 'cwd': FOLDER, 'prompt': 'go'}
    converted = convert.to_actions(data, call_id='m1', agent_folder=FOLDER)
    assert hooks_of(converted.actions) == ['session.prompt']
    assert converted.actions[-1]['event']['prompt']['text'] == '"go"'
    assert not converted.fresh


@pytest.mark.parametrize(('source', 'history'), [('startup', False), ('resume', True)])
def test_startup_and_resume_become_a_new_process_s_prompt_hook_with_the_matching_history(source, history):
    data = {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': FOLDER, 'source': source}
    converted = convert.to_actions(data, call_id='m1', agent_folder=FOLDER)
    assert converted.fresh
    assert hooks_of(converted.actions) == ['session.prompt']
    state = next(action for action in converted.actions if action['op'] == 'session')
    assert bool(state['messages']) is history
    assert state['directory'] == FOLDER


def test_a_compaction_reaches_the_plugin_through_session_compaction_ended_then_a_context_hook():
    data = {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': FOLDER, 'source': 'compact'}
    converted = convert.to_actions(data, call_id='m1', agent_folder=FOLDER)
    assert not converted.fresh
    assert hooks_of(converted.actions) == ['bus', 'context']
    bus = converted.actions[0]['event']
    assert bus['type'] == 'session.compaction.ended' and bus['data']['sessionID'] == SESSION


def test_a_stop_becomes_idle_with_the_last_assistant_message_in_the_session_s_context():
    data = {'session_id': SESSION, 'hook_event_name': 'Stop', 'cwd': FOLDER, 'last_assistant_message': 'done.',
            'background_tasks': []}
    converted = convert.to_actions(data, call_id='m1', agent_folder=FOLDER)
    assert hooks_of(converted.actions) == ['session.experimental.idle']
    state = next(action for action in converted.actions if action['op'] == 'session')
    assert state['messages'][-1] == {'type': 'assistant', 'content': [{'type': 'text', 'text': 'done.'}],
                                     'finish': 'stop'}
    assert converted.actions[-1]['event'] == {'sessionID': SESSION, 'background': []}


def test_a_batch_becomes_a_step_of_execute_after_events_sharing_its_message_then_a_context_hook():
    data = {'session_id': SESSION, 'hook_event_name': 'PostToolBatch', 'cwd': FOLDER, 'tool_calls': [
        {'tool_name': 'Write', 'tool_input': {'file_path': 'a.py', 'content': ''}, 'tool_use_id': 't1',
         'tool_response': 'File created'},
        {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_use_id': 't2', 'tool_response': 'a.py'}]}
    converted = convert.to_actions(data, call_id='m1', agent_folder=FOLDER)
    assert hooks_of(converted.actions) == ['execute.after', 'execute.after', 'context']
    events = [action['event'] for action in converted.actions if action.get('hook') == 'execute.after']
    assert [event['tool'] for event in events] == ['write', 'shell']
    assert len({event['messageID'] for event in events}) == 1
    assert len({event['id'] for event in events}) == 2


def test_the_converter_covers_every_event_of_the_listed_entries():
    events = {spec.event for spec in classes.ENTRIES.values()}
    assert events == set(convert.EVENTS)
    samples = {
        'PreToolUse': {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}},
        'PostToolUse': {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_response': {'stdout': ''}},
        'UserPromptSubmit': {'prompt': 'go'},
        'SessionStart': {'source': 'startup'},
        'Stop': {'last_assistant_message': 'x'},
        'PostToolBatch': {'tool_calls': [{'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}]},
    }
    for event in convert.EVENTS:
        data = {'session_id': SESSION, 'hook_event_name': event, 'cwd': FOLDER, **samples[event]}
        assert parity.classify(raw(data)) == 'replay', event
        assert convert.to_actions(data, call_id='x', agent_folder=FOLDER).actions, event


def test_a_session_start_of_an_unknown_source_is_unhandled():
    data = {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': FOLDER, 'source': 'other'}
    assert parity.classify(raw(data)) == 'unhandled'


# ---- reading an ending for its output, by its event's rule, and the delivered text


@pytest.mark.parametrize(('event', 'code', 'stdout', 'expected'), [
    ('UserPromptSubmit', 0, b'', 'none'),
    ('UserPromptSubmit', 0, b'plain text\n', 'context:plain text'),
    ('UserPromptSubmit', 0, json.dumps({'hookSpecificOutput': {'additionalContext': 'c'}}).encode(), 'context:c'),
    ('UserPromptSubmit', 0, b'{"other": 1}', 'none'),
    ('UserPromptSubmit', 1, b'', 'failure'),
    ('SessionStart', 0, b'start text', 'context:start text'),
    ('PostToolUse', 0, b'plain text', 'none'),
    ('PostToolUse', 0, json.dumps({'hookSpecificOutput': {'additionalContext': 'w'}}).encode(), 'context:w'),
    ('PostToolUse', 0, json.dumps({'decision': 'block', 'reason': 'r'}).encode(), 'context:r'),
    ('Stop', 0, json.dumps({'decision': 'block', 'reason': 'go on'}).encode(), 'context:go on'),
    ('Stop', 0, json.dumps({'hookSpecificOutput': {'additionalContext': 'advice'}}).encode(), 'context:advice'),
    ('Stop', 0, b'', 'none'),
    ('Stop', 0, b'plain', 'none'),
])
def test_a_direct_ending_is_read_for_its_output_by_its_event(event, code, stdout, expected):
    assert reading.direct_output(event, code, stdout, b'') == expected


def test_a_stop_exit_2_asks_to_continue_with_its_stderr():
    assert reading.direct_output('Stop', 2, b'', b'keep going\n') == 'context:keep going'


def capture(**parts) -> dict:
    base = {'prompts': [], 'instructions': [], 'synthetic': [], 'system': [], 'sent': []}
    base.update(parts)
    return base


def key(entry: str, *source: str) -> str:
    return '.'.join(['toolframe', entry.replace('/', '.'), hashlib.sha256(entry.encode()).hexdigest()[:8], *source])


def test_a_prompt_context_is_found_in_the_entry_s_block_of_the_prompt_text():
    text = ('"go"\n\n<hook-context entry="p/a-prompt">first</hook-context>\n'
            '<hook-context entry="p/b-prompt">two\nlines</hook-context>')
    found = capture(prompts=[{'before': '"go"', 'after': text}])
    assert reading.delivered('p/a-prompt', 'UserPromptSubmit', found, ['p/a-prompt', 'p/b-prompt']) == 'context:first'
    assert reading.delivered('p/b-prompt', 'UserPromptSubmit', found, ['p/a-prompt', 'p/b-prompt']) == \
        'context:two\nlines'
    assert reading.delivered('p/c-prompt', 'UserPromptSubmit', found, ['p/c-prompt']) == 'none'


def test_a_session_start_context_is_found_in_the_entry_s_instruction_entry():
    found = capture(instructions=[{'sessionID': SESSION, 'key': key('p/a-session-start', 'startup'), 'value': 'v'}])
    assert reading.delivered('p/a-session-start', 'SessionStart', found, ['p/a-session-start'], 'startup') == 'context:v'
    assert reading.delivered('p/a-session-start', 'SessionStart', found, ['p/a-session-start'], 'resume') == 'none'
    assert reading.delivered('p/b-session-start', 'SessionStart', found, ['p/b-session-start'], 'startup') == 'none'


def test_a_stop_continuation_is_found_in_a_synthetic_message():
    found = capture(synthetic=[{'sessionID': SESSION, 'text': 'go on'}])
    assert reading.delivered('p/a-stop', 'Stop', found, ['p/a-stop']) == 'context:go on'
    assert reading.delivered('p/a-stop', 'Stop', capture(), ['p/a-stop']) == 'none'


def test_a_post_context_is_found_in_an_instruction_entry_or_a_synthetic_block():
    put = capture(instructions=[{'sessionID': SESSION, 'key': key('p/a-post'), 'value': 'w'}])
    assert reading.delivered('p/a-post', 'PostToolUse', put, ['p/a-post']) == 'context:w'
    block = capture(synthetic=[{'sessionID': SESSION, 'text': '<hook-context entry="p/a-post">w</hook-context>'}])
    assert reading.delivered('p/a-post', 'PostToolUse', block, ['p/a-post']) == 'context:w'
