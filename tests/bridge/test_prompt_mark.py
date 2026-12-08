"""The `prompt not recorded` mark: written before the prompt entries run, cleared only by a clean run."""

from __future__ import annotations

import json
import subprocess
import time

import pytest

from tests.bridge.helpers import Bridge, envelope, make_plugin, prompt_event, recording, rows_for, shell_event

TAG = '[toolframe bridge]'
NOT_RECORDED = '[toolframe bridge] prompt not recorded'


def gate_bridge(tmp_path, *prompt_args: str, pre_args: tuple = ('--exit', '2', '--stderr', 'entry says no'),
                **options) -> Bridge:
    hooks = {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [recording('gate', *pre_args)]}],
             'UserPromptSubmit': [{'hooks': [recording('words', *prompt_args)]}]}
    root = make_plugin(tmp_path / 'roots', 'gates', hooks)
    return Bridge(tmp_path, [root], rows_for(root), **options)


def test_a_clean_prompt_run_leaves_no_mark_and_reports_clean(tmp_path):
    bridge = gate_bridge(tmp_path, pre_args=())
    answer = bridge.prompt('"Update the plugin a@b."')
    assert answer['clean'] is True
    assert [e['ending'] for e in answer['entries']] == ['no-opinion']
    assert not bridge.mark('ses_root').exists()
    assert bridge.pre('claude plugin update a@b')['decision'] == 'none'


def test_a_failed_prompt_entry_marks_the_session_and_refuses_its_watched_calls(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit', '1')
    answer = bridge.prompt('"words"')
    assert answer['clean'] is False
    mark = bridge.mark('ses_root')
    assert mark.is_file()
    content = json.loads(mark.read_text(encoding='utf-8'))
    assert set(content) == {'time', 'cause'}
    refused = bridge.pre('echo x')
    assert refused['decision'] == 'deny'
    assert 'mark' in refused['refusals']
    assert any(r.startswith(NOT_RECORDED) for r in refused['reasons'])
    # The listed entries still ran, and their own reasons stand beside the mark's.
    assert 'entry says no' in refused['reasons']
    assert len(bridge.recorded('gates', 'gate')) == 1


def test_a_prompt_entry_that_exits_2_marks_the_session_too(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit', '2', '--stderr', 'uv: no interpreter', pre_args=())
    bridge.prompt('"words"')
    assert bridge.mark('ses_root').is_file()
    refused = bridge.pre('echo x')
    assert refused['decision'] == 'deny' and refused['refusals'] == ['mark']
    assert [r for r in refused['reasons'] if r.startswith(NOT_RECORDED)]


def test_a_failed_prompt_entry_refuses_until_a_later_prompt_s_clean_run_clears_the_mark(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit-from-env', 'TOOLFRAME_TEST_PROMPT_EXIT', pre_args=())
    assert bridge.prompt('"first"', env_extra={'TOOLFRAME_TEST_PROMPT_EXIT': '1'})['clean'] is False
    assert bridge.mark('ses_root').is_file()
    assert bridge.pre('echo x')['decision'] == 'deny'
    assert bridge.prompt('"second"')['clean'] is True
    assert not bridge.mark('ses_root').exists()
    assert bridge.pre('echo x')['decision'] == 'none'


def test_the_mark_is_per_root_session(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit', '1', pre_args=())
    bridge.prompt('"words"', session='ses_one')
    assert bridge.pre('echo x', session='ses_two')['decision'] == 'none'
    assert bridge.pre('echo x', session='ses_one')['decision'] == 'deny'


def test_the_mark_s_file_name_replaces_characters_outside_the_safe_set(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit', '1', pre_args=())
    bridge.prompt('"words"', session='ses/a b:c')
    assert (bridge.data / 'prompt-marks' / 'ses_a_b_c').is_file()


@pytest.mark.parametrize('session', ['', '.', '..', '...'])
def test_a_watched_call_whose_root_id_names_no_mark_is_refused(tmp_path, session):
    bridge = gate_bridge(tmp_path, pre_args=())
    answer = bridge.pre('echo x', session=session)
    assert answer['decision'] == 'deny', answer
    assert 'failure' in answer['refusals']
    assert any(r.startswith(TAG) and 'mark' in r for r in answer['reasons']), answer


@pytest.mark.parametrize('session', ['', '.', '..'])
def test_a_prompt_whose_root_id_names_no_mark_is_refused(tmp_path, session):
    bridge = gate_bridge(tmp_path, pre_args=())
    answer = bridge.prompt('"words"', session=session)
    assert answer['clean'] is False
    assert answer['refusals'] == ['failure']
    assert answer['reasons'][0].startswith(TAG) and 'mark' in answer['reasons'][0], answer


def test_any_path_at_the_mark_s_name_counts_as_a_mark(tmp_path):
    bridge = gate_bridge(tmp_path, pre_args=())
    bridge.mark('ses_root').mkdir(parents=True)
    refused = bridge.pre('echo x')
    assert refused['decision'] == 'deny' and refused['refusals'] == ['mark'], refused
    assert any(r.startswith(NOT_RECORDED) for r in refused['reasons'])


def test_a_subagent_call_is_refused_by_its_root_session_s_mark(tmp_path):
    bridge = gate_bridge(tmp_path, '--exit', '1', pre_args=())
    bridge.prompt('"words"', session='ses_root')
    data = envelope(shell_event('echo x', session='ses_child'), bridge.work, root='ses_root', lookup='ok')
    assert bridge.run('pre', envelope_data=data)[0]['decision'] == 'deny'


def test_a_runner_killed_during_prompt_leaves_the_mark(tmp_path):
    bridge = gate_bridge(tmp_path, '--sleep', '6', pre_args=())
    process = subprocess.Popen(bridge.argv('prompt'), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding='utf-8')
    process.stdin.write(json.dumps(envelope(prompt_event('"words"'), bridge.work)))
    process.stdin.close()
    deadline = time.monotonic() + 30
    while not bridge.recorded('gates', 'words') and time.monotonic() < deadline:
        time.sleep(0.05)
    assert bridge.recorded('gates', 'words'), 'the prompt entry never started'
    process.kill()
    process.wait(timeout=30)
    process.stdout.close()
    process.stderr.close()
    assert bridge.mark('ses_root').is_file()


def test_the_prompt_payload_strips_opencode_s_quote_pair_and_carries_the_root_session(tmp_path):
    bridge = gate_bridge(tmp_path, pre_args=())
    bridge.run('prompt', envelope_data=envelope(prompt_event('"Update the plugin a@b."', message='msg_9'),
                                                bridge.work))
    [seen] = bridge.recorded('gates', 'words')
    payload = seen['payload']
    assert payload['hook_event_name'] == 'UserPromptSubmit'
    assert payload['prompt'] == 'Update the plugin a@b.'
    assert payload['session_id'] == 'ses_root'
    assert payload['cwd'] == str(bridge.work)
    [line] = [line for line in bridge.log() if line['command'] == 'prompt']
    assert line['call_id'] == 'msg_9'


BAD_PROMPT_EVENTS = {
    'event-null': None,
    'event-a-string': 'words',
    'prompt-missing': {'sessionID': 'ses_root', 'messageID': 'msg_p'},
    'text-missing': {'sessionID': 'ses_root', 'messageID': 'msg_p', 'prompt': {'files': []}},
    'text-a-number': {'sessionID': 'ses_root', 'messageID': 'msg_p', 'prompt': {'text': 3, 'files': []}},
    'text-a-list': {'sessionID': 'ses_root', 'messageID': 'msg_p', 'prompt': ['words']},
}


@pytest.mark.parametrize('shape', BAD_PROMPT_EVENTS)
def test_prompt_refuses_an_envelope_whose_prompt_text_cannot_be_read_and_marks_the_session(tmp_path, shape):
    bridge = gate_bridge(tmp_path, pre_args=())
    data = envelope(prompt_event('"words"'), bridge.work)
    data['event'] = BAD_PROMPT_EVENTS[shape]
    data['root_session_id'] = 'ses_root'
    answer = bridge.run('prompt', envelope_data=data)[0]
    assert answer['clean'] is False and answer['entries'] == [], answer
    assert answer['refusals'] == ['failure']
    assert answer['reasons'][0].startswith(f'{TAG} the envelope'), answer
    assert bridge.recorded('gates', 'words') == []
    assert bridge.mark('ses_root').is_file()


def test_a_prompt_without_the_quote_pair_is_kept_as_given(tmp_path):
    bridge = gate_bridge(tmp_path, pre_args=())
    bridge.prompt('plain words')
    [seen] = bridge.recorded('gates', 'words')
    assert seen['payload']['prompt'] == 'plain words'
