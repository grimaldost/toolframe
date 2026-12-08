"""The parity replay's own rules, apart from any run: how a recorded call is classed, how each side's ending is read
as a decision, how a Claude Code call becomes an opencode event, and how a record is judged."""

from __future__ import annotations

import json

import pytest

from toolframe.bridge import parity, payload

SESSION = 'ses_fixture'


def raw(data: object) -> bytes:
    return json.dumps(data).encode('utf-8')


def pre(tool: str = 'Bash', command: str = 'gh pr create', **extra) -> dict:
    return {'session_id': SESSION, 'hook_event_name': 'PreToolUse', 'cwd': 'C:/w/repo', 'tool_name': tool,
            'tool_input': {'command': command}, **extra}


# ---- classing a recorded call


@pytest.mark.parametrize('data', [b'{not json', b'[1, 2]', b'"text"', b'7', b'null'])
def test_a_payload_that_is_not_a_json_object_is_skipped_as_unreadable(data):
    assert parity.classify(data) == 'skip_unreadable'


@pytest.mark.parametrize('session', [None, 7, ['s']])
def test_a_payload_with_no_string_session_id_is_skipped_as_no_session(session):
    data = pre()
    if session is None:
        del data['session_id']
    else:
        data['session_id'] = session
    assert parity.classify(raw(data)) == 'skip_no_session'


@pytest.mark.parametrize('tool', ['Edit', 'Write', 'MultiEdit', 'NotebookEdit'])
def test_a_call_to_a_file_tool_is_skipped_as_a_file_tool(tool):
    assert parity.classify(raw(pre(tool))) == 'skip_file_tool'


@pytest.mark.parametrize('tool', ['shell', 'bash', 'Read', 'mcp__x__y', 7])
def test_a_call_naming_no_shell_or_file_tool_of_claude_code_is_skipped_as_foreign(tool):
    assert parity.classify(raw(pre(tool))) == 'skip_foreign_tool'


def test_a_result_carrying_a_background_task_id_is_skipped_as_background():
    data = pre(hook_event_name='PostToolUse', tool_response={'stdout': '', 'backgroundTaskId': 'b1'})
    assert parity.classify(raw(data)) == 'skip_background'


@pytest.mark.parametrize('data', [
    pre(), pre('PowerShell'),
    pre(hook_event_name='PostToolUse', tool_response={'stdout': 'x'}),
    pre(hook_event_name='PostToolUse', tool_response='failed'),
    {'session_id': SESSION, 'hook_event_name': 'UserPromptSubmit', 'cwd': 'C:/w', 'prompt': 'go on'},
])
def test_shell_calls_their_results_and_prompts_are_replayed(data):
    assert parity.classify(raw(data)) == 'replay'


@pytest.mark.parametrize('event', [None, 'Stop', 'SessionStart'])
def test_a_call_of_no_replayed_event_is_in_no_class_and_named_unhandled(event):
    data = pre()
    if event is None:
        del data['hook_event_name']
    else:
        data['hook_event_name'] = event
    assert parity.classify(raw(data)) == 'unhandled'


# ---- reading each side's ending as a decision


@pytest.mark.parametrize(('code', 'stdout', 'expected'), [
    (2, b'', 'deny'),
    (0, b'', 'no-opinion'),
    (0, b'not json', 'no-opinion'),
    (0, raw({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'r'}}), 'deny'),
    (0, raw({'hookSpecificOutput': {'permissionDecision': 'ask'}}), 'deny'),
    (0, raw({'hookSpecificOutput': {'permissionDecision': 'allow'}}), 'no-opinion'),
    (0, raw({'decision': 'block', 'reason': 'r'}), 'deny'),
    (1, b'', 'failure'),
    (None, b'', 'failure'),
])
def test_the_direct_side_s_ending_is_read_as_claude_code_reads_it(code, stdout, expected):
    assert parity.direct_decision(code, stdout) == expected


@pytest.mark.parametrize(('ending', 'expected'), [
    ('deny', 'deny'), ('ask', 'deny'), ('no-opinion', 'no-opinion'), ('failure', 'failure'),
])
def test_an_opencode_entry_s_logged_ending_is_read_as_a_decision(ending, expected):
    assert parity.ending_decision({'entry': 'p/x-pre', 'ending': ending, 'exit_code': 0, 'reason': ''}) == expected


def test_a_direct_result_or_prompt_run_is_clean_only_with_exit_0_and_empty_stdout():
    assert parity.direct_clean(0, b'')
    assert not parity.direct_clean(0, b'{}')
    assert not parity.direct_clean(1, b'')
    assert not parity.direct_clean(2, b'')


def test_a_logged_result_or_prompt_ending_is_clean_only_with_exit_0_no_opinion_and_no_reason():
    good = {'entry': 'p/x-post', 'ending': 'no-opinion', 'exit_code': 0, 'reason': ''}
    assert parity.ending_clean(good)
    assert not parity.ending_clean({**good, 'reason': 'exit 0 with stdout that is not JSON'})
    assert not parity.ending_clean({**good, 'exit_code': 1, 'ending': 'failure'})
    assert not parity.ending_clean({**good, 'ending': 'deny', 'exit_code': 2})
    assert not parity.ending_clean(None)


# ---- a Claude Code call as opencode delivers it


def envelope_of(event: dict, agent_folder: str) -> dict:
    return {'event': event, 'agent_folder': agent_folder, 'harness_version': '2.2.5',
            'harness_version_source': 'test', 'shell_inputs': {'config_shell': None, 'env_shell': ''},
            'root_session_id': event['sessionID'], 'root_lookup': 'not-needed'}


SHELL = {'profile': 'shell', 'command_field': 'command'}


@pytest.mark.parametrize('tool', ['Bash', 'PowerShell'])
def test_a_shell_call_becomes_a_shell_event_whose_payload_keeps_its_command_and_folder(tool):
    hook, event = parity.to_event(pre(tool, 'gh pr create --fill'), call_id='call_7', agent_folder='C:/w/repo')
    assert hook == 'execute.before'
    assert event['tool'] == 'shell' and event['id'] == 'call_7' and event['sessionID'] == SESSION
    assert event['input'] == {'command': 'gh pr create --fill'}
    built = payload.pre_tool_use(envelope_of(event, 'C:/w/repo'), typed=SHELL, shell='unknown', adapter=None)
    assert built['tool_input'] == {'command': 'gh pr create --fill'}
    assert built['cwd'] == 'C:/w/repo' and built['session_id'] == SESSION
    assert built['tool_profile'] == {'name': 'shell', 'input': {'command': 'gh pr create --fill'}}


def test_a_call_in_another_folder_than_the_session_s_carries_it_as_workdir():
    hook, event = parity.to_event(pre(cwd='C:/w/other'), call_id='call_8', agent_folder='C:/w/repo')
    assert event['input'] == {'command': 'gh pr create', 'workdir': 'C:/w/other'}
    built = payload.pre_tool_use(envelope_of(event, 'C:/w/repo'), typed=SHELL, shell='unknown', adapter=None)
    assert built['cwd'] == 'C:/w/other'


def test_a_call_with_no_folder_runs_in_the_session_s_folder():
    data = pre()
    del data['cwd']
    _, event = parity.to_event(data, call_id='call_9', agent_folder='C:/w/repo')
    assert event['input'] == {'command': 'gh pr create'}


def test_a_completed_result_becomes_execute_after_with_exit_0_and_its_stdout():
    data = pre(hook_event_name='PostToolUse', tool_response={'stdout': 'https://github.com/o/r/pull/1\n',
                                                             'stderr': '', 'interrupted': False})
    hook, event = parity.to_event(data, call_id='call_1', agent_folder='C:/w/repo')
    assert hook == 'execute.after' and event['status'] == 'completed'
    built = payload.post_tool_use(envelope_of(event, 'C:/w/repo'), typed=SHELL, shell='unknown', adapter=None)
    assert built['tool_response'] == {'stdout': 'https://github.com/o/r/pull/1\n'}
    assert built['tool_profile']['result'] == {'output': 'https://github.com/o/r/pull/1\n', 'exit_code': 0}


def test_an_empty_stdout_arrives_as_opencode_writes_an_empty_output():
    data = pre(hook_event_name='PostToolUse', tool_response={'stdout': ''})
    _, event = parity.to_event(data, call_id='call_1', agent_folder='C:/w/repo')
    built = payload.post_tool_use(envelope_of(event, 'C:/w/repo'), typed=SHELL, shell='unknown', adapter=None)
    assert built['tool_response'] == {'stdout': '(no output)'}


def test_a_failed_result_given_as_text_arrives_as_that_text_with_a_nonzero_exit():
    data = pre(hook_event_name='PostToolUse', tool_response='Exit code 1\nboom')
    _, event = parity.to_event(data, call_id='call_1', agent_folder='C:/w/repo')
    built = payload.post_tool_use(envelope_of(event, 'C:/w/repo'), typed=SHELL, shell='unknown', adapter=None)
    assert built['tool_response'] == 'Exit code 1\nboom'
    assert built['tool_profile']['result']['exit_code'] != 0


@pytest.mark.parametrize('text', ['go on', '"quoted already"', ''])
def test_a_prompt_becomes_the_prompt_event_in_the_quote_pair_opencode_adds(text):
    data = {'session_id': SESSION, 'hook_event_name': 'UserPromptSubmit', 'cwd': 'C:/w', 'prompt': text}
    hook, event = parity.to_event(data, call_id='msg_3', agent_folder='C:/w')
    assert hook == 'session.prompt'
    assert event['messageID'] == 'msg_3' and event['sessionID'] == SESSION
    assert event['prompt']['text'] == f'"{text}"'
    built = payload.user_prompt_submit(envelope_of(event, 'C:/w'), adapter=None)
    assert built['prompt'] == text


# ---- judging a record


def pre_call(command: str, direct: str, opencode: str) -> dict:
    return {'command': command, 'direct': direct, 'opencode': opencode}


ROW = {'entry': 'session-workflow/series_guard-pre', 'command': 'cd x; gh pr create', 'direction': 'opencode allows',
       'reason': 'The bash reading finds no create.'}


def judge(calls, *, entry='session-workflow/series_guard-pre', listed=(ROW,), pinned=None, pre_passed=True,
          skips=None):
    return parity.judge(entry, calls, skips or {}, listed_rows=list(listed), pinned=pinned, pre_passed=pre_passed)


def test_equal_decisions_pass_and_are_counted():
    calls = [pre_call('a', 'deny', 'deny'), pre_call('b', 'no-opinion', 'no-opinion'),
             pre_call('cd x; gh pr create', 'deny', 'no-opinion')]
    result = judge(calls, skips={'skip_unreadable': 3})
    assert result['verdict'] == 'pass', result['problems']
    assert result['counts'] == {'calls': 3, 'equal': 2, 'listed': 1, 'skip_file_tool': 0, 'skip_unreadable': 3,
                                'skip_no_session': 0, 'skip_background': 0, 'skip_foreign_tool': 0}
    assert result['listed_rows'] == [{k: ROW[k] for k in ('command', 'direction', 'reason')}]


def test_a_difference_no_row_lists_fails():
    result = judge([pre_call('cd x; gh pr create', 'deny', 'no-opinion'), pre_call('other', 'no-opinion', 'deny')])
    assert result['verdict'] == 'fail'
    assert any('other' in problem and 'not listed' in problem for problem in result['problems'])


def test_a_difference_in_the_other_direction_than_its_row_fails():
    result = judge([pre_call('cd x; gh pr create', 'no-opinion', 'deny')])
    assert result['verdict'] == 'fail'


def test_a_listed_row_that_no_longer_differs_fails():
    result = judge([pre_call('cd x; gh pr create', 'deny', 'deny')])
    assert result['verdict'] == 'fail'
    assert any('no longer differs' in problem for problem in result['problems'])


def test_a_listed_row_of_another_entry_is_not_this_entry_s():
    result = judge([pre_call('a', 'deny', 'deny')], entry='session-workflow/owner_acts_gate-pre')
    assert result['verdict'] == 'pass', result['problems']
    assert result['listed_rows'] == []


@pytest.mark.parametrize(('direct', 'opencode'), [('failure', 'failure'), ('deny', 'failure'),
                                                  ('failure', 'no-opinion'), ('no-opinion', 'missing')])
def test_a_failure_or_a_missing_log_line_fails_even_when_both_sides_agree(direct, opencode):
    result = judge([pre_call('a', direct, opencode)], listed=())
    assert result['verdict'] == 'fail'


def test_counts_that_differ_from_the_first_passing_run_s_fail_and_equal_ones_pass():
    calls = [pre_call('a', 'deny', 'deny')]
    first = judge(calls, listed=())
    assert first['verdict'] == 'pass'
    assert judge(calls, listed=(), pinned=dict(first['counts']))['verdict'] == 'pass'
    moved = judge(calls, listed=(), pinned={**first['counts'], 'calls': 2})
    assert moved['verdict'] == 'fail'
    assert any('counts' in problem for problem in moved['problems'])


def test_a_record_with_no_replayed_call_fails():
    assert judge([], listed=())['verdict'] == 'fail'


POST = 'session-workflow/series_guard-post'


def test_a_result_or_prompt_entry_passes_when_both_sides_are_clean_and_the_plugin_s_pre_records_pass():
    calls = [pre_call('gh pr create', 'clean', 'clean')]
    assert judge(calls, entry=POST, listed=())['verdict'] == 'pass'


def test_a_result_or_prompt_entry_fails_when_a_side_is_not_clean():
    for direct, opencode in (('clean', 'unclean'), ('unclean', 'unclean'), ('clean', 'missing')):
        assert judge([pre_call('x', direct, opencode)], entry=POST, listed=())['verdict'] == 'fail'


def test_a_result_or_prompt_entry_fails_when_its_plugin_s_pre_records_fail():
    calls = [pre_call('gh pr create', 'clean', 'clean')]
    result = judge(calls, entry=POST, listed=(), pre_passed=False)
    assert result['verdict'] == 'fail'
    assert any('PreToolUse' in problem for problem in result['problems'])


# ---- the listed rows


def test_every_listed_row_names_a_listed_entry_a_direction_and_a_reason():
    assert parity.LISTED_ROWS
    for row in parity.LISTED_ROWS:
        assert row['entry'] in parity.TARGETS, row
        assert row['direction'] in ('opencode allows', 'opencode denies'), row
        assert isinstance(row['command'], str) and row['command'], row
        assert row['reason'].strip() and row['reason'].isascii(), row


def test_the_targets_are_the_five_entries_and_their_types():
    assert parity.TARGETS == {
        'engineering-discipline/uv_enforce-pre': ['shell'],
        'session-workflow/series_guard-pre': ['shell'],
        'session-workflow/series_guard-post': ['shell'],
        'session-workflow/owner_acts_gate-pre': ['shell'],
        'session-workflow/owner_acts_gate-prompt': [],
    }
