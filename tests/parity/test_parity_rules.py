"""The parity replay's own rules, apart from any run: how a recorded call is classed, how each side's ending is read
as a decision, how a Claude Code call becomes an opencode event, and how a record is judged."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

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


@pytest.mark.parametrize('tool', ['Edit', 'Write', 'MultiEdit'])
def test_a_call_to_a_file_tool_the_type_table_does_not_type_is_skipped_as_a_file_tool(tool):
    assert parity.classify(raw(pre(tool))) == 'skip_file_tool'


@pytest.mark.parametrize(('tool', 'typed'), [('Write', 'write'), ('Edit', 'edit'), ('MultiEdit', 'patch')])
def test_a_call_to_a_file_tool_the_type_table_types_is_replayed(tool, typed):
    data = dict(pre(tool), tool_input={'file_path': 'C:/w/repo/a.txt', 'content': 'x'})
    assert parity.classify(raw(data), typed={typed}) == 'replay'
    assert parity.classify(raw(data), typed={'shell'}) == 'skip_file_tool'


@pytest.mark.parametrize('path', [42, None, ['a.txt'], {'p': 'a.txt'}, 'missing'])
@pytest.mark.parametrize(('tool', 'typed'), [('Write', 'write'), ('Edit', 'edit'), ('MultiEdit', 'patch')])
def test_a_typed_file_call_whose_path_is_not_a_string_is_skipped_as_an_unreadable_path(tool, typed, path):
    given = {'content': 'x'} if path == 'missing' else {'file_path': path, 'content': 'x'}
    data = dict(pre(tool), tool_input=given)
    assert parity.classify(raw(data), typed={typed}) == 'skip_unreadable_path'
    assert parity.classify(raw(data), typed={'shell'}) == 'skip_file_tool'


@pytest.mark.parametrize('typed', [set(), {'write', 'edit', 'patch'}])
def test_a_notebook_edit_is_skipped_in_its_own_class(typed):
    assert parity.classify(raw(pre('NotebookEdit')), typed=typed) == 'skip_notebook'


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


def test_a_session_start_with_the_clear_source_is_skipped_in_its_own_class():
    data = {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': 'C:/w', 'source': 'clear'}
    assert parity.classify(raw(data)) == 'skip_clear'


@pytest.mark.parametrize('data', [
    {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': 'C:/w', 'source': 'startup'},
    {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': 'C:/w', 'source': 'resume'},
    {'session_id': SESSION, 'hook_event_name': 'SessionStart', 'cwd': 'C:/w', 'source': 'compact'},
    {'session_id': SESSION, 'hook_event_name': 'Stop', 'cwd': 'C:/w', 'last_assistant_message': 'done'},
    {'session_id': SESSION, 'hook_event_name': 'PostToolBatch', 'cwd': 'C:/w',
     'tool_calls': [{'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}]},
])
def test_the_session_events_the_entries_use_are_replayed(data):
    assert parity.classify(raw(data)) == 'replay'


@pytest.mark.parametrize('event', [None, 'SubagentStop', 'PreCompact', 'SessionEnd'])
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


def pre_call(command: str, direct: str, opencode: str, tool: str = 'Bash', **exits) -> dict:
    return {'command': command, 'tool': tool, 'direct': direct, 'opencode': opencode, **exits}


ROW = {'entry': 'session-workflow/series_guard-pre', 'command': 'cd x; gh pr create', 'tool': 'Bash',
       'direction': 'opencode allows', 'reason': 'The bash reading finds no create.'}


def judge(calls, *, entry='session-workflow/series_guard-pre', listed=(ROW,), pinned=None, pre_passed=True,
          skips=None):
    return parity.judge(entry, calls, skips or {}, listed_rows=list(listed), pinned=pinned, pre_passed=pre_passed)


def test_equal_decisions_pass_and_are_counted():
    calls = [pre_call('a', 'deny', 'deny'), pre_call('b', 'no-opinion', 'no-opinion'),
             pre_call('cd x; gh pr create', 'deny', 'no-opinion')]
    result = judge(calls, skips={'skip_unreadable': 3})
    assert result['verdict'] == 'pass', result['problems']
    assert result['counts'] == {'calls': 3, 'equal': 2, 'listed': 1, 'skip_file_tool': 0, 'skip_unreadable': 3,
                                'skip_no_session': 0, 'skip_background': 0, 'skip_foreign_tool': 0,
                                'skip_notebook': 0, 'skip_clear': 0, 'skip_unreadable_path': 0}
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


def test_a_result_or_prompt_entry_fails_when_no_pre_tool_use_record_of_its_plugin_was_judged():
    calls = [pre_call('gh pr create', 'clean', 'clean')]
    result = judge(calls, entry=POST, listed=(), pre_passed=None)
    assert result['verdict'] == 'fail'
    assert any('no PreToolUse record of the plugin judged' in problem for problem in result['problems']), \
        result['problems']


# ---- the channel of a deny


def test_a_direct_json_deny_against_an_opencode_exit_2_deny_is_a_difference():
    result = judge([pre_call('a', 'deny', 'deny', direct_exit=0, opencode_exit=2)], listed=())
    assert result['verdict'] == 'fail'
    assert any('channel' in problem for problem in result['problems']), result['problems']


def test_a_deny_on_the_same_channel_on_both_sides_is_equal():
    calls = [pre_call('a', 'deny', 'deny', direct_exit=0, opencode_exit=0),
             pre_call('b', 'deny', 'deny', direct_exit=2, opencode_exit=2)]
    result = judge(calls, listed=())
    assert result['verdict'] == 'pass', result['problems']
    assert result['counts']['equal'] == 2


def test_a_channel_difference_is_not_absorbed_by_a_listed_row():
    row = {**ROW, 'direction': 'opencode allows'}
    calls = [pre_call('cd x; gh pr create', 'deny', 'deny', direct_exit=0, opencode_exit=2),
             pre_call('cd x; gh pr create', 'deny', 'no-opinion', direct_exit=0, opencode_exit=0)]
    result = judge(calls, listed=(row,))
    assert result['verdict'] == 'fail'
    assert result['counts']['listed'] == 1


# ---- the adapter's enforcing layer: the runner's combined decision and the plugin's throw


def line(*endings, decision='none', refusals=()) -> dict:
    return {'source': 'runner', 'command': 'pre', 'call_id': 'call_1', 'entries': list(endings),
            'decision': decision, 'refusals': list(refusals)}


def ending(kind: str, reason: str = '', entry: str = 'p/x-pre', code: int | None = 0) -> dict:
    return {'entry': entry, 'ending': kind, 'exit_code': code, 'cause': None, 'ms': 5, 'reason': reason}


def outcome(thrown: bool, message: str | None = None) -> dict:
    return {'thrown': thrown, 'message': message, 'ms': 5}


def test_a_line_whose_deny_ending_the_plugin_threw_with_is_consistent():
    deny = line(ending('deny', 'the gate says no'), ending('no-opinion', entry='q/y-pre'), decision='deny')
    assert parity.enforcement_problems('PreToolUse', deny, outcome(True, 'the gate says no')) == []
    allow = line(ending('no-opinion'), ending('no-opinion', entry='q/y-pre'))
    assert parity.enforcement_problems('PreToolUse', allow, outcome(False)) == []


@pytest.mark.parametrize('kind', ['deny', 'ask', 'failure'])
def test_a_line_with_a_denying_ending_and_decision_none_is_a_problem(kind):
    problems = parity.enforcement_problems('PreToolUse', line(ending(kind, 'r')), outcome(False))
    assert any('decision' in problem for problem in problems), problems


def test_a_line_with_refusals_and_decision_none_is_a_problem():
    problems = parity.enforcement_problems('PreToolUse', line(ending('no-opinion'), refusals=['mark']), outcome(False))
    assert any('decision' in problem for problem in problems), problems


def test_a_line_with_refusals_and_no_denying_ending_may_decide_deny():
    refused = line(ending('no-opinion'), decision='deny', refusals=['mark'])
    assert parity.enforcement_problems('PreToolUse', refused, outcome(True, '[toolframe bridge] mark')) == []


def test_a_line_that_decides_deny_with_no_denying_ending_or_refusal_is_a_problem():
    problems = parity.enforcement_problems('PreToolUse', line(ending('no-opinion'), decision='deny'),
                                           outcome(True, 'x'))
    assert any('decision' in problem for problem in problems), problems


def test_a_deny_the_plugin_did_not_throw_on_is_a_problem():
    problems = parity.enforcement_problems('PreToolUse', line(ending('deny', 'no'), decision='deny'), outcome(False))
    assert any('did not throw' in problem for problem in problems), problems


def test_a_throw_on_a_call_the_runner_did_not_deny_is_a_problem():
    problems = parity.enforcement_problems('PreToolUse', line(ending('no-opinion')), outcome(True, 'boom'))
    assert any('threw' in problem for problem in problems), problems


def test_a_thrown_message_that_lacks_a_denying_entry_s_reason_is_a_problem():
    denied = line(ending('deny', 'first reason'), ending('deny', 'second reason', entry='q/y-pre'), decision='deny')
    problems = parity.enforcement_problems('PreToolUse', denied, outcome(True, 'first reason'))
    assert any('second reason' in problem for problem in problems), problems


def test_a_pre_tool_use_call_with_no_runner_log_line_is_a_problem():
    assert parity.enforcement_problems('PreToolUse', None, outcome(True, 'x'))


@pytest.mark.parametrize('event', ['PostToolUse', 'UserPromptSubmit'])
def test_a_result_or_prompt_hook_that_threw_is_a_problem_and_one_that_did_not_is_not(event):
    assert parity.enforcement_problems(event, None, outcome(False)) == []
    problems = parity.enforcement_problems(event, None, outcome(True, 'boom'))
    assert any('threw' in problem for problem in problems), problems


# ---- the listed rows


def test_the_series_row_s_command_sent_as_bash_in_the_same_direction_is_an_unlisted_difference():
    row = next(r for r in parity.LISTED_ROWS if r['entry'] == 'session-workflow/series_guard-pre')
    as_bash = pre_call(row['command'], 'deny', 'no-opinion', tool='Bash')
    result = judge([as_bash], listed=parity.LISTED_ROWS)
    assert result['verdict'] == 'fail'
    assert result['counts']['listed'] == 0
    assert any('not listed' in problem for problem in result['problems']), result['problems']


def test_every_listed_row_names_a_listed_entry_a_tool_a_direction_and_a_reason():
    assert parity.LISTED_ROWS
    for row in parity.LISTED_ROWS:
        assert row['entry'] in parity.TARGETS, row
        assert row['tool'] in ('Bash', 'PowerShell'), row
        assert row['direction'] in ('opencode allows', 'opencode denies'), row
        assert isinstance(row['command'], str) and row['command'], row
        assert row['reason'].strip() and row['reason'].isascii(), row


# ---- the loss rows: a written loss, matched by entry, both decisions and the opencode reason

OWNER = 'session-workflow/owner_acts_gate-pre'
PLUGIN_ORIGIN = ('Owner-acts gate: denied (edit CLAUDE.md). This is a governance file, an act only the owner '
                 'authorizes, and no owner prompt is on record: the latest prompt came with the prompt origin '
                 '"plugin", and only a prompt whose origin is exactly `harness` or `command` is read as the owner\'s.')
PLUGIN_ORIGIN_ENV = ('Owner-acts gate: denied (setx FOO 1). This is a user environment variable, an act only the '
                     'owner authorizes, and no owner prompt is on record: the latest prompt came with the prompt '
                     'origin "plugin", and only a prompt whose origin is exactly `harness` or `command` is read as the '
                     'owner\'s.')
OTHER_DENY = ('Owner-acts gate: denied (edit CLAUDE.md). This is a governance file, an act only the owner authorizes, '
              'and no sentence of the owner\'s latest prompt names it with an act verb.')


def owner_judge(calls, *, listed=(), losses=None):
    return parity.judge(OWNER, calls, {}, listed_rows=list(listed),
                        loss_rows=list(parity.LOSS_ROWS if losses is None else losses), pinned=None, pre_passed=True)


def loss_call(command: str, reason: object, direct: str = 'no-opinion', opencode: str = 'deny') -> dict:
    return {**pre_call(command, direct, opencode), 'opencode_reason': reason}


def test_the_one_loss_row_names_the_owner_gate_both_decisions_the_gate_s_sentence_and_a_plain_reason():
    assert len(parity.LOSS_ROWS) == 1
    row = parity.LOSS_ROWS[0]
    assert row['entry'] == OWNER and row['entry'] in parity.TARGETS
    assert set(row['direct']) == {'allow', 'no-opinion'}
    assert row['opencode'] == 'deny'
    assert row['reason_contains'] is parity.PLUGIN_ORIGIN_REFUSAL
    assert parity.PLUGIN_ORIGIN_REFUSAL == 'the latest prompt came with the prompt origin "plugin"'
    assert 'nothing typed authorizes a governed write' in row['reason']
    assert 'by hand' in row['reason'] and row['reason'].isascii()


def test_the_matched_sentence_is_the_owner_gate_s_own_refusal_in_the_pinned_craft_tree():
    """The loss row's sentence, read from the owner-acts gate itself: the refusal it gives when a prompt's origin is
    `plugin`, as the bridge sends every prompt on opencode."""
    root = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not root:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the owner-acts gate is read from that clone')
    plugin = Path(root) / 'plugins' / 'session-workflow'
    version = json.loads((plugin / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))['version']
    hooks = plugin / 'hooks'
    spec = importlib.util.spec_from_file_location('_parity_owner_acts_gate_source', hooks / 'owner_acts_gate.py')
    gate = importlib.util.module_from_spec(spec)
    saved_path, saved_bytecode = list(sys.path), sys.dont_write_bytecode
    sys.path.insert(0, str(hooks))  # the gate imports its sibling modules
    sys.dont_write_bytecode = True  # nothing written into the clone's hook folder
    sys.modules[spec.name] = gate  # its dataclasses look their module up by name
    try:
        spec.loader.exec_module(gate)
    finally:
        sys.path[:], sys.dont_write_bytecode = saved_path, saved_bytecode
        sys.modules.pop(spec.name, None)
    refusal = gate.deny_reason([], gate.origin_shown({'toolframe': {'prompt_origin': 'plugin'}}))
    assert parity.PLUGIN_ORIGIN_REFUSAL in refusal, (
        f'session-workflow {version}\'s owner-acts gate no longer refuses a prompt of origin plugin with '
        f'{parity.PLUGIN_ORIGIN_REFUSAL!r}, so the owner-acts loss row matches no opencode deny and the replay fails '
        f'on each one; read the new wording and change PLUGIN_ORIGIN_REFUSAL to it. The gate now says: {refusal!r}')


def test_a_deny_with_the_plugin_origin_sentence_is_listed_with_its_command_and_its_own_refusal():
    calls = [pre_call('a', 'deny', 'deny'), loss_call('<tmp>/claude-home/CLAUDE.md', PLUGIN_ORIGIN),
             loss_call('setx FOO 1', PLUGIN_ORIGIN_ENV)]
    result = owner_judge(calls)
    assert result['verdict'] == 'pass', result['problems']
    assert (result['counts']['calls'], result['counts']['equal'], result['counts']['listed']) == (3, 1, 2)
    reason = parity.LOSS_ROWS[0]['reason']
    assert result['listed_rows'] == [
        {'command': '<tmp>/claude-home/CLAUDE.md', 'direction': 'opencode denies',
         'reason': reason + parity.REFUSAL_GIVEN + PLUGIN_ORIGIN},
        {'command': 'setx FOO 1', 'direction': 'opencode denies',
         'reason': reason + parity.REFUSAL_GIVEN + PLUGIN_ORIGIN_ENV},
    ]
    assert all(set(row) == {'command', 'direction', 'reason'} for row in result['listed_rows'])


@pytest.mark.parametrize('reason', [OTHER_DENY, '', None, {'length': 3, 'sha256': 'x'},
                                    'the latest prompt came with the prompt origin "command"'])
def test_a_deny_with_any_other_reason_is_a_difference_not_listed(reason):
    result = owner_judge([loss_call('setx FOO 1', PLUGIN_ORIGIN), loss_call('setx BAR 1', reason)])
    assert result['verdict'] == 'fail'
    assert result['counts']['listed'] == 1
    assert any('setx BAR 1' in problem and 'not listed' in problem for problem in result['problems'])


@pytest.mark.parametrize(('direct', 'opencode'), [('deny', 'no-opinion'), ('no-opinion', 'no-opinion')])
def test_a_loss_row_covers_only_its_own_decisions(direct, opencode):
    result = owner_judge([loss_call('setx FOO 1', PLUGIN_ORIGIN),
                          loss_call('setx BAR 1', PLUGIN_ORIGIN, direct=direct, opencode=opencode)])
    if direct == opencode:
        assert result['verdict'] == 'pass', result['problems']
        assert result['counts']['listed'] == 1 and result['counts']['equal'] == 1
    else:
        assert result['verdict'] == 'fail'
        assert any('setx BAR 1' in problem and 'not listed' in problem for problem in result['problems'])


def test_a_loss_row_of_another_entry_does_not_list_this_entry_s_difference():
    result = parity.judge('session-workflow/series_guard-pre', [loss_call('gh pr create', PLUGIN_ORIGIN)], {},
                          listed_rows=[], loss_rows=list(parity.LOSS_ROWS), pinned=None, pre_passed=True)
    assert result['verdict'] == 'fail'
    assert result['counts']['listed'] == 0


def test_a_loss_row_that_matches_no_call_fails_the_record():
    result = owner_judge([pre_call('a', 'deny', 'deny'), pre_call('b', 'no-opinion', 'no-opinion')])
    assert result['verdict'] == 'fail'
    assert any('loss row' in problem and 'matched no call' in problem for problem in result['problems']), \
        result['problems']


def test_two_replays_whose_temporary_folders_differ_write_the_same_listed_rows(tmp_path):
    from types import SimpleNamespace

    from toolframe.bridge.parity import engine

    base = tmp_path / 'Temp'
    scrub = engine._Scrub([(tmp_path / 'run', '<run>'), (base, '<tmp>')])
    heredoc = next(r for r in parity.LISTED_ROWS if r['entry'] == OWNER)
    plugin = SimpleNamespace(name='session-workflow', version='0.33.0', digest='d')

    def listed_rows(name: str) -> list[dict]:
        path = str(base / name / 'claude-home' / 'CLAUDE.md')
        refusal = f'Owner-acts gate: denied (edit {path}). {PLUGIN_ORIGIN}'
        calls = [loss_call(heredoc['command'], PLUGIN_ORIGIN), loss_call(path, refusal)]
        run = SimpleNamespace(corpora=[SimpleNamespace(name='owner_acts_gate', entries=(OWNER,))],
                              elapsed={'owner_acts_gate': 1.0}, judged=set(), targets={OWNER: parity.ENTRIES[OWNER]},
                              selected=[OWNER], plugins={plugin.name: plugin}, skips={}, calls={OWNER: calls},
                              problems={}, enforcement={}, plan_version='2.2.5', run_id='r')
        record = engine.judge_records(run, tmp_path, 'digest', 'sha', {}, '', scrub)[OWNER]
        assert record['verdict'] == 'pass', record.get('problems')
        return record['listed_rows']

    first, second = listed_rows('tmpvbkjdzop'), listed_rows('tmp3lngml_6')
    assert first == second
    stable = str(Path('<tmp>') / '<scratch>' / 'claude-home' / 'CLAUDE.md')
    assert first[1]['command'] == stable
    assert f'denied (edit {stable})' in first[1]['reason'] and 'tmpvbkjdzop' not in first[1]['reason']
    assert first[0] == {k: heredoc[k] for k in ('command', 'direction', 'reason')}


def test_only_a_randomly_named_temporary_folder_under_the_placeholder_gets_the_stable_name():
    from toolframe.bridge.parity.engine import stable_temp

    assert stable_temp('<tmp>\\tmpau7p0xwo\\claude-home\\CLAUDE.md') == '<tmp>\\<scratch>\\claude-home\\CLAUDE.md'
    assert stable_temp('<tmp>/tmpzn207ejn/claude-home') == '<tmp>/<scratch>/claude-home'
    for kept in ('<tmp>\\tmpau7p0xwo1\\x', '<tmp>\\keepme01\\x', 'C:\\w\\tmpau7p0xwo\\x', '<tmp>\\tmpAU7P0XWO\\x'):
        assert stable_temp(kept) == kept


def test_the_exact_command_rows_still_list_beside_a_loss_row():
    heredoc = next(r for r in parity.LISTED_ROWS if r['entry'] == OWNER)
    # The exact row is tried first, even when the opencode reason also holds the plugin-origin sentence.
    calls = [loss_call(heredoc['command'], PLUGIN_ORIGIN), loss_call('setx FOO 1', PLUGIN_ORIGIN)]
    result = owner_judge(calls, listed=parity.LISTED_ROWS)
    assert result['verdict'] == 'pass', result['problems']
    assert result['counts']['listed'] == 2
    assert result['listed_rows'] == [
        {k: heredoc[k] for k in ('command', 'direction', 'reason')},
        {'command': 'setx FOO 1', 'direction': 'opencode denies',
         'reason': parity.LOSS_ROWS[0]['reason'] + parity.REFUSAL_GIVEN + PLUGIN_ORIGIN},
    ]
    stale = owner_judge([loss_call('setx FOO 1', PLUGIN_ORIGIN)], listed=parity.LISTED_ROWS)
    assert stale['verdict'] == 'fail'
    assert any('no longer differs' in problem for problem in stale['problems'])


def test_the_first_wave_targets_are_phase_one_s_five_entries_and_their_types():
    first = {entry: types for entry, types in parity.TARGETS.items() if parity.ENTRIES[entry].wave == 1}
    assert first == {
        'engineering-discipline/uv_enforce-pre': ['shell'],
        'session-workflow/series_guard-pre': ['shell'],
        'session-workflow/series_guard-post': ['shell'],
        'session-workflow/owner_acts_gate-pre': ['shell', 'file.modify'],
        'session-workflow/owner_acts_gate-prompt': [],
    }


# ---- a state entry judged through its fixture, or through its named acceptance check


def test_a_state_entry_with_no_peer_in_its_fixture_passes_through_its_acceptance_check_s_live_record():
    calls = [pre_call('x', 'clean', 'clean')]
    result = parity.judge('engineering-discipline/ruff_format-post-tool-batch', calls, {}, listed_rows=[],
                          pinned=None, pre_passed=None, classes=('state',),
                          acceptance=('ruff-after-write', 't2-guard-opencode-ruff-after-write--1.json'))
    assert result['verdict'] == 'pass', result['problems']


def test_a_state_entry_with_no_peer_in_its_fixture_fails_when_its_acceptance_check_cites_no_live_record():
    calls = [pre_call('x', 'clean', 'clean')]
    result = parity.judge('engineering-discipline/ruff_format-post-tool-batch', calls, {}, listed_rows=[],
                          pinned=None, pre_passed=None, classes=('state',), acceptance=('ruff-after-write', None))
    assert result['verdict'] == 'fail'
    assert any('ruff-after-write' in problem for problem in result['problems']), result['problems']


def test_an_output_and_state_entry_fails_when_a_peer_of_its_fixture_fails():
    calls = [pre_call('x', 'none', 'none')]
    result = parity.judge('session-workflow/anchor_inject-post', calls, {}, listed_rows=[], pinned=None,
                          pre_passed=False, classes=('output', 'state'))
    assert result['verdict'] == 'fail'
    assert any('did not pass' in problem for problem in result['problems']), result['problems']


def test_a_state_entry_s_peers_are_the_deciding_and_output_entries_of_its_own_corpus_judged_in_the_run():
    from toolframe.bridge.parity import drivers, engine
    judged = {'session-workflow/owner_acts_gate-pre': 'fail', 'session-workflow/series_guard-pre': 'pass'}
    peers = engine.state_peers('session-workflow/series_guard-post', drivers.CORPORA, {'series', 'owner'}, judged,
                               parity.ENTRIES)
    assert peers == ['pass']
    assert engine.state_peers('session-workflow/series_guard-post', drivers.CORPORA, {'owner'}, judged,
                              parity.ENTRIES) == []
    assert engine.state_peers('engineering-discipline/ruff_format-post-tool-batch', drivers.CORPORA, {'ruff', 'uv'},
                              {'engineering-discipline/uv_enforce-pre': 'pass'}, parity.ENTRIES) == []


# ---- a typed file call sent to an entry whose matcher does not cover its tool


@pytest.mark.parametrize(('matcher', 'tool', 'covered'), [
    ('Bash|PowerShell', 'Write', False), ('Bash|PowerShell', 'Bash', True), ('Write|Edit|MultiEdit', 'Write', True),
    ('Write|Edit', 'MultiEdit', False), ('', 'Write', True), (None, 'Edit', True), ('Bash', 'BashOutput', False),
])
def test_an_entry_s_matcher_covers_a_tool_as_claude_code_matches_it(matcher, tool, covered):
    from toolframe.bridge import entries

    assert entries.matcher_covers(matcher, tool) == (covered, None)


class _Entry:
    def __init__(self, entry_id: str, matcher: str) -> None:
        self.id, self.matcher, self.event = entry_id, matcher, 'PreToolUse'


class _Plugin:
    def __init__(self, name: str, entries) -> None:
        self.name, self.entries = name, list(entries)


def _run_with(entry_id: str, matcher: str):
    from toolframe.bridge import entries
    from toolframe.bridge.parity import engine

    run = engine.Run.__new__(engine.Run)
    run.entries_module = entries
    plugin = entry_id.split('/')[0]
    run.plugins = {plugin: _Plugin(plugin, [_Entry(entry_id, matcher)])}
    run.typed = {'write': 'file', 'edit': 'file', 'patch': 'file'}
    run.targets = {entry_id: object()}
    run.recorded, run.skips, run.problems = {}, {}, {}
    run.replayed = []
    run.replay_payload = lambda corpus, key, payload, env, directs, left=None: run.replayed.append(payload)
    return run


# The call of craft-collection's test_series_guard.py::test_a_non_shell_tool_is_ignored.
NON_SHELL_WRITE = {'session_id': 'series-guard-test-0001', 'hook_event_name': 'PreToolUse', 'cwd': 'C:/w',
                   'tool_name': 'Write', 'tool_input': {'file_path': 'x.md', 'content': 'gh pr create -R o/r'}}


def _corpus(script: str):
    from toolframe.bridge.parity import drivers

    return drivers.Corpus(script, 'session-workflow', f'hooks/test_{script}.py', (f'session-workflow/{script}-pre',),
                          'main', script=script)


def test_a_typed_write_sent_to_an_entry_matching_only_shell_tools_is_skipped_as_foreign_and_not_judged():
    run = _run_with('session-workflow/series_guard-pre', 'Bash|PowerShell')
    run.replay_call(_corpus('series_guard'), ('t',), raw(NON_SHELL_WRITE), {}, 0, b'', b'')
    assert run.skips['series_guard']['skip_foreign_tool'] == 1
    assert run.replayed == []
    assert run.problems.get('series_guard', []) == []


def test_a_typed_write_sent_to_an_entry_whose_matcher_covers_it_is_replayed():
    run = _run_with('session-workflow/owner_acts_gate-pre', 'Bash|PowerShell|Write|Edit|MultiEdit')
    run.replay_call(_corpus('owner_acts_gate'), ('t',), raw(NON_SHELL_WRITE), {}, 0, b'', b'')
    assert run.skips['owner_acts_gate']['skip_foreign_tool'] == 0
    assert run.replayed == [NON_SHELL_WRITE]


# ---- a new plugin version or hooks digest: its counts beside the previous record's

def test_at_a_new_release_replayed_calls_that_drop_fail_unless_the_change_is_accepted():
    calls = [pre_call('a', 'deny', 'deny')]
    previous = {**judge(calls, listed=())['counts'], 'calls': 136}
    dropped = parity.judge('session-workflow/series_guard-pre', calls, {}, listed_rows=[], pinned=None,
                           pre_passed=True, previous=previous)
    assert dropped['verdict'] == 'fail'
    assert any('136' in problem and 'previous record' in problem for problem in dropped['problems'])
    accepted = parity.judge('session-workflow/series_guard-pre', calls, {}, listed_rows=[], pinned=None,
                            pre_passed=True, previous=previous, accept_change=True)
    assert accepted['verdict'] == 'pass', accepted['problems']


def test_at_a_new_release_a_skip_class_that_grows_fails():
    calls = [pre_call('a', 'deny', 'deny')]
    previous = judge(calls, listed=())['counts']
    grown = parity.judge('session-workflow/series_guard-pre', calls, {'skip_unreadable_path': 135}, listed_rows=[],
                         pinned=None, pre_passed=True, previous=previous)
    assert grown['verdict'] == 'fail'
    assert any('skip_unreadable_path' in problem for problem in grown['problems'])


def test_at_a_new_release_listed_calls_that_rise_fail_unless_the_change_is_accepted():
    """Every governed write on opencode ends in the same refusal, so a new difference could fall into the loss row
    unseen: one listed call more than the previous record fails until the change is read and accepted."""
    from toolframe.bridge.parity.judging import shrunk

    calls = [pre_call('a', 'deny', 'deny'), loss_call('setx FOO 1', PLUGIN_ORIGIN),
             loss_call('setx BAR 1', PLUGIN_ORIGIN)]
    previous = {**owner_judge(calls)['counts'], 'listed': 1, 'equal': 2}
    assert shrunk(owner_judge(calls)['counts'], previous), 'a rise in listed calls is not flagged'
    risen = parity.judge(OWNER, calls, {}, listed_rows=[], loss_rows=list(parity.LOSS_ROWS), pinned=None,
                         pre_passed=True, previous=previous)
    assert risen['verdict'] == 'fail'
    assert any('listed' in problem and 'from 1' in problem and '--accept-count-change' in problem
               for problem in risen['problems']), risen['problems']
    accepted = parity.judge(OWNER, calls, {}, listed_rows=[], loss_rows=list(parity.LOSS_ROWS), pinned=None,
                            pre_passed=True, previous=previous, accept_change=True)
    assert accepted['verdict'] == 'pass', accepted['problems']
    held = parity.judge(OWNER, calls, {}, listed_rows=[], loss_rows=list(parity.LOSS_ROWS), pinned=None,
                        pre_passed=True, previous={**previous, 'listed': 2, 'equal': 1})
    assert held['verdict'] == 'pass', held['problems']


def test_at_a_new_release_counts_that_grow_or_hold_pass():
    calls = [pre_call('a', 'deny', 'deny'), pre_call('b', 'no-opinion', 'no-opinion')]
    previous = {**judge(calls, listed=())['counts'], 'calls': 1, 'equal': 1}
    assert parity.judge('session-workflow/series_guard-pre', calls, {}, listed_rows=[], pinned=None, pre_passed=True,
                        previous=previous)['verdict'] == 'pass'


def test_the_previous_record_is_read_only_when_the_version_or_digest_changed(tmp_path):
    from types import SimpleNamespace

    from toolframe.bridge.parity import engine

    folder = tmp_path / 'allowed' / 'parity'
    folder.mkdir(parents=True)
    counts = {'calls': 3}
    (folder / 'p--e-pre.json').write_text(json.dumps({'plugin_version': '1.0.0', 'hooks_digest': 'd1',
                                                      'counts': counts}), encoding='utf-8')
    same = SimpleNamespace(version='1.0.0', digest='d1')
    bumped = SimpleNamespace(version='1.1.0', digest='d2')
    assert engine.previous_counts(tmp_path, 'p--e-pre.json', same) is None
    assert engine.previous_counts(tmp_path, 'p--e-pre.json', bumped) == counts
    assert engine.previous_counts(tmp_path, 'absent.json', bumped) is None


# ---- a matcher read as Claude Code reads it

@pytest.mark.parametrize(('matcher', 'tool', 'covers'), [
    (None, 'Bash', True), ('', 'Bash', True), ('*', 'Edit', True),
    ('Bash', 'Bash', True), ('Bash', 'Bash2', False), ('Edit|Write', 'Write', True), ('Edit|Write', 'MultiEdit', False),
    ('Edit, Write', 'Write', True), ('Edit , Write', 'Edit', True), ('code-reviewer', 'code-reviewer', True),
    ('Edit.*', 'MultiEdit', True), ('Edit.*', 'NotebookEdit', True), ('^Multi', 'MultiEdit', True),
    ('^Edit$', 'MultiEdit', False), ('mcp__memory__.*', 'mcp__memory__read', True),
    ('mcp__memory__.*', 'mcp__other__read', False),
])
def test_a_matcher_covers_a_tool_as_claude_code_matches_it(matcher, tool, covers):
    from toolframe.bridge import entries

    assert entries.matcher_covers(matcher, tool) == (covers, None)


@pytest.mark.parametrize('matcher', ['(?<n>Edit)', '[^]', r'\p{L}+', '(unclosed'])
def test_a_matcher_the_adapter_cannot_read_is_a_refusal_with_its_reason_never_an_exception(matcher):
    from toolframe.bridge import entries

    covered, problem = entries.matcher_covers(matcher, 'Edit')
    assert covered is False and matcher in problem


@pytest.mark.parametrize('matcher', ['(?<n>Write)', '(unclosed'])
def test_a_typed_write_sent_to_an_entry_whose_matcher_cannot_be_read_is_a_problem_of_the_replay(matcher):
    run = _run_with('session-workflow/owner_acts_gate-pre', matcher)
    run.replay_call(_corpus('owner_acts_gate'), ('t',), raw(NON_SHELL_WRITE), {}, 0, b'', b'')
    assert run.replayed == []
    assert any(matcher in problem for problem in run.problems['owner_acts_gate']), run.problems


def test_a_session_entry_whose_matcher_cannot_be_read_is_a_problem_of_the_replay_not_an_exception():
    from toolframe.bridge import entries
    from toolframe.bridge.parity import engine

    run = engine.Run.__new__(engine.Run)
    run.entries_module = entries
    entry = _Entry('session-workflow/anchor-session-start', '(?<n>startup)')
    entry.event = 'SessionStart'
    problems: list = []
    assert run._matches(entry, {'hook_event_name': 'SessionStart', 'source': 'startup'}, problems) is False
    assert any('(?<n>startup)' in problem for problem in problems), problems


@pytest.mark.parametrize(('matcher', 'source', 'covers'), [('startup, resume', 'resume', True),
                                                            ('^start', 'startup', True),
                                                            ('compact|resume', 'startup', False)])
def test_the_replay_matches_a_session_entry_by_the_adapter_s_own_matcher_function(matcher, source, covers):
    from toolframe.bridge import entries
    from toolframe.bridge.parity import engine

    run = engine.Run.__new__(engine.Run)
    run.entries_module = entries
    entry = _Entry('session-workflow/anchor-session-start', matcher)
    entry.event = 'SessionStart'
    assert run._matches(entry, {'hook_event_name': 'SessionStart', 'source': source}, []) is covers


def test_a_replay_at_a_new_release_judges_its_counts_against_the_committed_record(tmp_path):
    from types import SimpleNamespace

    from toolframe.bridge.parity import engine

    entry = 'engineering-discipline/uv_enforce-pre'
    folder = tmp_path / 'allowed' / 'parity'
    folder.mkdir(parents=True)
    calls = [pre_call('a', 'deny', 'deny')]
    previous = {**judge(calls, entry=entry, listed=())['counts'], 'calls': 136}
    (folder / engine.record_name(entry)).write_text(json.dumps({'plugin_version': '1.0.0', 'hooks_digest': 'd1',
                                                                'counts': previous}), encoding='utf-8')
    plugin = SimpleNamespace(name='engineering-discipline', version='1.1.0', digest='d2')
    run = SimpleNamespace(corpora=[SimpleNamespace(name='uv', entries=(entry,))], elapsed={'uv': 1.0}, judged=set(),
                          targets={entry: parity.ENTRIES[entry]}, selected=[entry],
                          plugins={plugin.name: plugin}, skips={}, calls={entry: calls}, problems={}, enforcement={},
                          plan_version='2.2.5', run_id='r', uv_slice=(1, 1))
    records = engine.judge_records(run, tmp_path, 'digest', 'sha', {}, '', lambda text: text)
    assert records[entry]['verdict'] == 'fail', records
    assert any('136' in problem and 'previous record' in problem for problem in records[entry]['problems'])
    accepted = engine.judge_records(run, tmp_path, 'digest', 'sha', {}, '', lambda text: text, accept_change=True)
    assert accepted[entry]['verdict'] == 'pass', accepted
    assert accepted[entry]['accepted_count_change'] == {'previous_counts': previous}
