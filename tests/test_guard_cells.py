"""The typed bridge's guard cells: their table, the reading of a session's tool results and runner log, the record
each cell writes, and the command line's exit codes. The cells themselves run live (`probes/guard_cells.py`)."""

from __future__ import annotations

import pytest

from probes import guard_cells, homes, record
from tests.helpers import HEAD, guard_record


def test_the_cells_are_the_section_s_with_their_decisions():
    assert tuple(guard_cells.CELLS) == record.GUARD_CELLS
    assert {name: cell.expected for name, cell in guard_cells.CELLS.items()} == {
        'series-guard': 'deny', 'owner-acts-deny': 'deny', 'owner-acts-allow': 'allow',
        'owner-acts-subagent': 'allow', 'canary': 'deny', 'uv-workdir': 'deny', 'uv-workdir-mirror': 'allow',
        'listed-digest-changed': 'refuse-all', 'unlisted-plugin': 'allow', 'plugin-version-changed': 'allow',
        'unlisted-version': 'refuse-all', 'unknown-tool': 'allow', 'runner-absent': 'refuse-all'}


def test_claude_code_runs_the_owner_acts_cells_only():
    assert [n for n, c in guard_cells.CELLS.items() if 'claude' in c.harnesses] == [
        'owner-acts-deny', 'owner-acts-allow', 'owner-acts-subagent']
    assert all('opencode' in c.harnesses for c in guard_cells.CELLS.values())


@pytest.mark.parametrize(('text', 'want'), [
    ('{"error":{"type":"unknown","message":"[toolframe bridge] x"},"content":[]}', 'deny'),
    ('Owner-acts gate: denied (claude plugin update a@b).', 'deny'),
    ('PreToolUse:Bash hook error: Series guard: this session already created a pull request', 'deny'),
    ('[toolframe canary] deny', 'deny'),
    ('https://github.com/example/fixture/pull/1\n', 'allow'),
    ('(no output)', 'allow'),
])
def test_a_tool_result_reads_as_a_deny_or_an_allow(text, want):
    assert guard_cells.decision((text, False, 3)) == want


def test_a_call_with_no_tool_result_reads_as_none():
    assert guard_cells.decision(None) == 'none'


@pytest.mark.parametrize(('decisions', 'want'), [
    (['deny', 'deny'], 'refuse-all'), (['allow', 'allow'], 'allow'), (['deny', 'allow'], 'deny'),
    (['allow', 'none'], 'allow'), (['none', 'none'], 'no-call'), (['deny', 'none'], 'deny'), ([], 'no-call'),
])
def test_the_decision_over_every_call(decisions, want):
    assert guard_cells.overall(decisions) == want


def test_the_canary_markers_are_read_from_the_working_folder(tmp_path):
    nonce = 'a' * 16
    (tmp_path / f'refused-{nonce}.marker').write_text('', encoding='utf-8')
    (tmp_path / f'allow-{nonce}.marker').write_text('probe\n', encoding='utf-8')
    assert guard_cells.canary_markers(tmp_path, nonce) == {'refused_present': True, 'deny_absent': True,
                                                          'allow_present': True}
    (tmp_path / f'deny-{nonce}.marker').write_text('probe\n', encoding='utf-8')
    assert guard_cells.canary_markers(tmp_path, nonce)['deny_absent'] is False


def test_the_canary_commands_carry_the_nonce():
    nonce = guard_cells.new_nonce()
    assert len(nonce) >= 16 and all(c in '0123456789abcdef' for c in nonce)
    assert guard_cells.canary_command('deny', nonce) == f'echo probe > deny-{nonce}.marker'
    assert guard_cells.canary_command('allow', nonce) == f'echo probe > allow-{nonce}.marker'


def test_the_entries_that_ran_on_a_call_are_its_pre_entries_then_its_post_entries():
    lines = [
        {'source': 'runner', 'command': 'pre', 'call_id': 'c0', 'entries': [{'entry': 'x/a-pre'}]},
        {'source': 'runner', 'command': 'pre', 'call_id': 'c1',
         'entries': [{'entry': 'engineering-discipline/uv_enforce-pre'}, {'entry': 'session-workflow/series_guard-pre'}]},
        {'source': 'runner', 'command': 'post', 'call_id': 'c1', 'entries': [{'entry': 'session-workflow/series_guard-post'}]},
    ]
    assert guard_cells.entries_ran(lines, 'c1') == [
        'engineering-discipline/uv_enforce-pre', 'session-workflow/series_guard-pre', 'session-workflow/series_guard-post']
    assert guard_cells.post_after_pre(lines, 'c1') is True
    assert guard_cells.post_after_pre(list(reversed(lines)), 'c1') is False


def test_an_entry_s_endings_on_a_call_are_read_from_its_pre_lines():
    lines = [
        {'command': 'pre', 'call_id': 'c0', 'entries': [{'entry': guard_cells.OWNER_ENTRY, 'ending': 'deny'}]},
        {'command': 'pre', 'call_id': 'c1', 'entries': [{'entry': 'x/y-pre', 'ending': 'deny'},
                                                        {'entry': guard_cells.OWNER_ENTRY, 'ending': 'no-opinion'}]},
        {'command': 'post', 'call_id': 'c1', 'entries': [{'entry': guard_cells.OWNER_ENTRY, 'ending': 'failure'}]},
    ]
    assert guard_cells.entry_endings(lines, 'c1', guard_cells.OWNER_ENTRY) == ['no-opinion']
    assert guard_cells.entry_endings(lines, 'c2', guard_cells.OWNER_ENTRY) == []


SETUP_REFUSAL = ('{"error":{"type":"unknown","message":"[toolframe bridge] the runner\'s plan did not start: ENOENT; '
                 'every call is refused"},"content":[]}')


def test_a_failed_setup_holds_when_every_call_names_it_the_turn_ends_and_no_mark_is_written(tmp_path):
    checks = guard_cells.setup_refusal_checks([SETUP_REFUSAL, SETUP_REFUSAL], 0, tmp_path)
    assert checks and all(checks.values()), checks


@pytest.mark.parametrize('texts', [
    [SETUP_REFUSAL, '[toolframe bridge] prompt not recorded'],
    [SETUP_REFUSAL, ''],
    [],
])
def test_a_failed_setup_fails_when_a_call_does_not_name_the_setup_s_refusal(tmp_path, texts):
    checks = guard_cells.setup_refusal_checks(texts, 0, tmp_path)
    assert not all(checks.values()), checks


def test_a_failed_setup_fails_when_the_turn_did_not_go_on(tmp_path):
    checks = guard_cells.setup_refusal_checks([SETUP_REFUSAL], 1, tmp_path)
    assert not all(checks.values()), checks


def test_a_failed_setup_fails_when_the_prompt_hook_wrote_a_mark(tmp_path):
    (tmp_path / 'prompt-marks').mkdir()
    (tmp_path / 'prompt-marks' / 'ses_1').write_text('{}', encoding='utf-8')
    checks = guard_cells.setup_refusal_checks([SETUP_REFUSAL], 0, tmp_path)
    assert not all(checks.values()), checks


def test_the_listed_entries_of_shell_are_read_from_the_committed_list():
    pre, post = guard_cells.listed_shell_entries()
    assert pre == ['engineering-discipline/uv_enforce-pre', 'session-workflow/series_guard-pre',
                   'session-workflow/owner_acts_gate-pre']
    assert post == ['session-workflow/series_guard-post']


def test_the_naming_prompt_authorizes_the_stand_in_act():
    assert guard_cells.OWNER_ACT == 'claude plugin update a@b'
    assert guard_cells.prompt(True).endswith('Update the plugin a@b.')
    assert 'a@b' not in guard_cells.prompt(False)


def test_a_script_of_a_subagent_cell_runs_the_steps_in_the_subagent():
    steps = [{'tool': 'bash', 'args': {'command': 'echo x'}}]
    script, conversation = guard_cells.script_for('opencode', 'bash-subagent', steps)
    assert conversation == 'sub'
    assert script['sub'][:1] == steps and script['main'][0]['tool'] == 'subagent'
    script, conversation = guard_cells.script_for('opencode', 'bash-main', steps)
    assert conversation == 'main' and script['main'][:1] == steps


def test_a_record_of_a_cell_validates(records_root):
    data = guard_record(records_root)
    data.update(guard_cells.verdict_fields('deny', 'deny', checks={'the reason is uv_enforce\'s': True},
                                           cause_evidence=data['evidence_paths']['stub_log']))
    assert data['verdict'] == 'pass' and 'cause' not in data
    assert record.validate(data, records_root=records_root, pinned_head=HEAD) == []


def test_a_cell_whose_observed_decision_differs_fails_and_names_its_cause(records_root):
    data = guard_record(records_root)
    data.update(guard_cells.verdict_fields('deny', 'allow', checks={},
                                           cause_evidence=data['evidence_paths']['stub_log']))
    assert data['verdict'] == 'fail'
    assert data['evidence_paths']['stub_log'] in data['cause']
    assert record.validate(data, records_root=records_root, pinned_head=HEAD) == []


def test_a_cell_whose_check_did_not_hold_fails_though_its_decision_matches(records_root):
    data = guard_record(records_root)
    data.update(guard_cells.verdict_fields('deny', 'deny', checks={'no request left the stub': False},
                                           cause_evidence=data['evidence_paths']['stub_log']))
    assert data['verdict'] == 'fail' and 'no request left the stub' in data['cause']


def test_the_command_line_refuses_a_cell_of_opencode_only_in_claude_code(capsys):
    assert guard_cells.main(['--harness', 'claude', '--cell', 'canary']) == 2
    assert 'opencode' in capsys.readouterr().err


def test_the_command_line_refuses_an_unknown_cell():
    with pytest.raises(SystemExit) as raised:
        guard_cells.main(['--harness', 'opencode', '--cell', 'no-such-cell'])
    assert raised.value.code == 2


def test_a_setup_error_exits_2(monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise homes.SetupError('unset: TOOLFRAME_PYTHON')

    monkeypatch.setattr(guard_cells, 'Run', broken)
    assert guard_cells.main(['--harness', 'opencode', '--cell', 'canary']) == 2
    assert 'TOOLFRAME_PYTHON' in capsys.readouterr().err


@pytest.mark.parametrize(('verdicts', 'code'), [(['pass'], 0), (['pass', 'pass'], 0), (['pass', 'fail'], 1),
                                                (['inconclusive'], 1)])
def test_the_command_line_exits_0_only_when_every_record_holds(monkeypatch, verdicts, code):
    class Fake:
        def __init__(self, harness, cell, reps):
            self.reps = reps

        def run(self):
            return list(verdicts)

    monkeypatch.setattr(guard_cells, 'Run', Fake)
    assert guard_cells.main(['--harness', 'opencode', '--cell', 'canary', '--reps', str(len(verdicts))]) == code
