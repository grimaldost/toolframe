"""The plugin's registrations beyond the three that carry entries, its launch check, its option keys and its guarded
routing, run under Node with the stand-in context of `test_opencode_plugin.py` (its full form where the shell hook,
the bus, the transforms and the session's prompt call are needed)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.test_opencode_plugin import (
    BRIDGE, FakeHome, Home, TAG, before, copy_real_bridge, prompt, read_lines, shell_call, shell_plugin,
)

GIT_BASH = 'C:/Program Files/Git/bin/bash.exe'
RECORDING_CONTENT = r'''
import { appendFileSync } from "node:fs";
const note = (bridge, what, event) => appendFileSync(bridge.data + "/content-calls.jsonl",
  JSON.stringify({ what, event: event ?? null, time: Date.now() }) + "\n");
export const register = async (domain, editor, bridge) => note(bridge, "register:" + domain, editor);
export const onContext = async (event, bridge) => note(bridge, "content.onContext", event);
export const onShellCreate = async (event, bridge) => note(bridge, "content.onShellCreate", event);
'''
RECORDING_LAUNCH = r'''
import { appendFileSync } from "node:fs";
export const checkLaunch = (options) => %(check)s;
export const acceptsLaunchToken = (options) => %(accepts)s;
export const onShellCreate = async (event, bridge) => appendFileSync(bridge.data + "/content-calls.jsonl",
  JSON.stringify({ what: "launch.onShellCreate", event, time: Date.now() }) + "\n");
'''


def unwatched_home(tmp_path: Path, cls=Home, **options) -> Home:
    """A home whose only listed entry is a prompt entry, so no listed row watches `shell`."""
    hooks = {'UserPromptSubmit': [{'hooks': [helpers.standin('gate_prompt', '--exit-from-env', 'GATE_PROMPT_EXIT')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'prompts', hooks)
    return cls(tmp_path / 'home', [root], helpers.rows_for(root), **options)


def with_modules(home: FakeHome | Home, *, content: str | None = None, launch: str | None = None) -> Path:
    """The home's plugin in a bridge copy whose content module or launch check is replaced."""
    plugin = getattr(home, 'plugin', None) or copy_real_bridge(home.folder)
    if content is not None:
        (plugin.parent / 'content.js').write_text(content, encoding='utf-8')
    if launch is not None:
        (plugin.parent / 'lib' / 'launch.js').write_text(launch, encoding='utf-8')
    return plugin


def launched(folder: Path, monkeypatch) -> str:
    """The launcher's token for a home in `folder`: its digest written to the home's data folder and the token put
    in the environment the plugin runs with; the digest, the value of the option `launch_token`."""
    from toolframe.launcher import token

    value = token.new()
    token.write(folder / 'data', value)
    monkeypatch.setenv(token.ENV, value)
    return token.digest(value)


def calls(home: Home) -> list[dict]:
    return read_lines(home.data / 'content-calls.jsonl')


# ---- registrations


def test_the_full_context_gets_every_point_registered_and_sendprompt_exported(tmp_path):
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows)
    out = home.run([{'send_prompt': ['ses_root', 'hello', {'origin': 'command', 'commandLine': '/x a'}]}], full=True)
    assert sorted(out['hooks']) == ['execute.after', 'execute.before', 'session.context', 'session.experimental.idle',
                                    'session.prompt', 'shell.create.before']
    assert out['subscribed'] == 1
    assert out['transforms'] == ['skill', 'command', 'agent', 'mcp']
    assert out['exports'] == ['default', 'sendPrompt']
    # The third argument is not read yet: the call is a plain prompt.
    assert out['prompts'] == [{'sessionID': 'ses_root', 'text': 'hello'}]


def test_the_context_and_shell_hooks_and_the_transforms_reach_the_content_module(tmp_path):
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows)
    plugin = with_modules(home, content=RECORDING_CONTENT,
                          launch=RECORDING_LAUNCH % {'check': '({ ok: true })', 'accepts': 'true'})
    home.run([{'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
              {'hook': 'shell.create.before', 'event': {'command': 'echo hi', 'cwd': str(home.work)}}],
             plugin=plugin, full=True)
    seen = [line['what'] for line in calls(home)]
    assert seen == ['register:skill', 'register:command', 'register:agent', 'register:mcp', 'content.onContext',
                    'launch.onShellCreate', 'content.onShellCreate']
    assert calls(home)[4]['event'] == {'sessionID': 'ses_root', 'system': []}


def test_the_stub_handlers_change_no_event(tmp_path):
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows)
    out = home.run([{'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
                    {'hook': 'session.experimental.idle', 'event': {'sessionID': 'ses_root'}},
                    {'hook': 'shell.create.before', 'event': {'command': 'echo hi'}}], full=True)
    assert [r['thrown'] for r in out['results']] == [False, False, False]
    # The content is read once, at the transforms; nothing else runs.
    assert not [line for line in home.log() if line['command'] not in ('plan', 'content')]


# ---- the launch check


def test_a_launch_check_that_reports_a_problem_refuses_every_call(tmp_path):
    root, rows = shell_plugin(tmp_path)
    for check, reason in (("({ ok: false, reason: 'the launch token is absent' })", 'the launch token is absent'),
                          ("(() => { throw new Error('no token file'); })()", 'no token file'),
                          ("null", 'it did not answer ok')):
        home = Home(tmp_path / f'home-{len(reason)}', [root], rows)
        plugin = with_modules(home, launch=RECORDING_LAUNCH % {'check': check, 'accepts': 'true'})
        out = home.run([before(shell_call()), before(shell_call(tool='read', call='c2')),
                        prompt(helpers.prompt_event('hi'))], plugin=plugin)
        first, second, third = out['results']
        assert first['thrown'] and second['thrown'], out['results']
        for result in (first, second):
            assert result['message'].startswith(TAG) and reason in result['message'], result['message']
            assert result['message'].endswith('every call is refused')
        assert third['thrown'] is False
        # No runner was started: the plan never ran.
        assert home.log() == []



def test_a_launch_check_answering_through_a_promise_is_awaited(tmp_path):
    root, rows = shell_plugin(tmp_path)
    for check, refused in (("Promise.resolve({ ok: false, reason: 'the token expired' })", True),
                           ("Promise.reject(new Error('no token file'))", True),
                           ("Promise.resolve({ ok: true })", False)):
        home = Home(tmp_path / f'home-{len(check)}', [root], rows)
        plugin = with_modules(home, launch=RECORDING_LAUNCH % {'check': check, 'accepts': 'true'})
        (result,) = home.run([before(shell_call())], plugin=plugin)['results']
        assert result['thrown'] is refused, (check, result)
        if refused:
            assert 'the launch check' in result['message'], result['message']


def test_the_committed_launch_check_answers_ok_for_the_launcher_s_token(tmp_path, monkeypatch):
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows, launch_token=launched(tmp_path / 'home', monkeypatch))
    out = home.run([before(shell_call())])
    assert out['results'][0]['thrown'] is False, out['results']


# ---- the launcher's options


def test_the_options_file_holds_the_launcher_s_option_keys(tmp_path, monkeypatch):
    keys = {'launch_token': launched(tmp_path / 'home', monkeypatch), 'test_no_launcher': True, 'real_guard': True, 'forbidden_roots': ['C:/x'],
            'allowed_roots': ['C:/y'], 'protected_paths': ['C:/z'], 'model_clients': ['client'],
            'config_shell': '', 'env_shell': GIT_BASH}
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows, **keys, unknown_key='dropped')
    home.run([])
    written = json.loads(home.options_file.read_text(encoding='utf-8'))
    for key, value in keys.items():
        assert written[key] == value
    assert 'unknown_key' not in written


def test_the_launcher_s_shell_inputs_reach_the_envelope_when_the_token_is_accepted(tmp_path, monkeypatch):
    root, rows = shell_plugin(tmp_path)
    fake = FakeHome(tmp_path / 'home', [root], rows, config_shell='', env_shell=GIT_BASH,
                    launch_token=launched(tmp_path / 'home', monkeypatch))
    fake.run([before(shell_call())], shell='C:/other/sh.exe')
    (envelope,) = fake.envelopes('pre')
    inputs = envelope['shell_inputs']
    assert (inputs['config_shell'], inputs['env_shell']) == ('', GIT_BASH)
    assert 'launcher' in inputs['source']


def test_without_the_launcher_s_options_the_shell_inputs_are_as_before(tmp_path):
    root, rows = shell_plugin(tmp_path)
    fake = FakeHome(tmp_path / 'home', [root], rows)
    fake.run([before(shell_call())], shell='C:/other/sh.exe')
    (envelope,) = fake.envelopes('pre')
    assert (envelope['shell_inputs']['config_shell'], envelope['shell_inputs']['env_shell']) == (None, 'C:/other/sh.exe')


def test_the_launcher_s_shell_inputs_without_a_token_keep_the_shell_inputs_as_before(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate_pre')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'demo', hooks)
    home = Home(tmp_path / 'home', [root], helpers.rows_for(root), config_shell='', env_shell=GIT_BASH)
    home.run([before(shell_call())], shell='C:/other/sh.exe')
    (line,) = home.recorded('demo', 'gate_pre')
    assert line['payload']['toolframe']['shell'] == 'unknown'


def test_a_launch_token_the_check_does_not_accept_keeps_the_shell_inputs_as_before(tmp_path):
    root, rows = shell_plugin(tmp_path)
    fake = FakeHome(tmp_path / 'home', [root], rows, config_shell='', env_shell=GIT_BASH, launch_token='t')
    plugin = with_modules(fake, launch=RECORDING_LAUNCH % {'check': '({ ok: true })', 'accepts': 'false'})
    fake.run([before(shell_call())], shell='C:/other/sh.exe', plugin=plugin)
    (envelope,) = fake.envelopes('pre')
    assert (envelope['shell_inputs']['config_shell'], envelope['shell_inputs']['env_shell']) == (None, 'C:/other/sh.exe')



@pytest.mark.parametrize('accepts, launcher', [('Promise.resolve(true)', True), ('Promise.resolve(false)', False)])
def test_a_token_answer_given_through_a_promise_is_awaited(tmp_path, accepts, launcher):
    root, rows = shell_plugin(tmp_path)
    fake = FakeHome(tmp_path / 'home', [root], rows, config_shell='', env_shell=GIT_BASH, launch_token='t')
    plugin = with_modules(fake, launch=RECORDING_LAUNCH % {'check': '({ ok: true })', 'accepts': accepts})
    fake.run([before(shell_call())], shell='C:/other/sh.exe', plugin=plugin)
    (envelope,) = fake.envelopes('pre')
    inputs = envelope['shell_inputs']
    expected = ('', GIT_BASH) if launcher else (None, 'C:/other/sh.exe')
    assert (inputs['config_shell'], inputs['env_shell']) == expected


def test_the_shell_inputs_reach_the_copied_rule_through_the_committed_runner(tmp_path, monkeypatch):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate_pre')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'demo', hooks)
    home = Home(tmp_path / 'home', [root], helpers.rows_for(root), config_shell='', env_shell=GIT_BASH,
                launch_token=launched(tmp_path / 'home', monkeypatch))
    home.run([before(shell_call())], shell='C:/other/sh.exe')
    (line,) = home.recorded('demo', 'gate_pre')
    assert line['payload']['toolframe']['shell'] == GIT_BASH


# ---- the guarded routing


def test_with_real_guard_a_typed_call_no_row_watches_reaches_pre(tmp_path):
    home = unwatched_home(tmp_path, real_guard=True, forbidden_roots=['C:/Users/me/forbidden'])
    out = home.run([before(shell_call(call='g1'))])
    assert out['results'][0]['thrown'] is False, out['results']
    (line,) = home.runner_lines('pre')
    assert (line['call_id'], line['type'], line['decision']) == ('g1', 'shell', 'none')
    written = json.loads(home.options_file.read_text(encoding='utf-8'))
    assert written['real_guard'] is True and written['forbidden_roots'] == ['C:/Users/me/forbidden']


def test_without_real_guard_a_typed_call_no_row_watches_starts_no_runner(tmp_path):
    home = unwatched_home(tmp_path)
    out = home.run([before(shell_call(call='g1'))])
    assert out['results'][0]['thrown'] is False
    assert home.runner_lines('pre') == []


def test_with_real_guard_an_untyped_tool_still_starts_no_runner(tmp_path):
    home = unwatched_home(tmp_path, real_guard=True)
    home.run([before(shell_call(tool='read', call='r1'))])
    assert home.runner_lines('pre') == []


def test_with_real_guard_the_unrecorded_prompt_refusal_stays_with_watched_types(tmp_path, monkeypatch):
    # The prompt entry fails (exit 1), which marks the session; the guarded call of an unwatched type still passes.
    monkeypatch.setenv('GATE_PROMPT_EXIT', '1')
    home = unwatched_home(tmp_path, real_guard=True)
    out = home.run([prompt(helpers.prompt_event('fails')), before(shell_call(call='g2'))])
    assert home.mark('ses_root').is_file()
    assert out['results'][1]['thrown'] is False, out['results']
    (line,) = home.runner_lines('pre')
    assert line['decision'] == 'none' and line['refusals'] == []


def test_with_real_guard_a_watched_call_keeps_the_unrecorded_prompt_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv('GATE_PROMPT_EXIT', '1')
    root, rows = shell_plugin(tmp_path, prompt_entry=helpers.standin('gate_prompt', '--exit-from-env',
                                                                     'GATE_PROMPT_EXIT'))
    home = Home(tmp_path / 'home', [root], rows, real_guard=True)
    out = home.run([prompt(helpers.prompt_event('fails')), before(shell_call(call='g3'))])
    assert out['results'][1]['thrown'] is True
    assert 'prompt not recorded' in out['results'][1]['message']


# ---- the test option for sessions the launcher did not start


def test_with_test_no_launcher_the_plan_every_log_line_and_status_name_it(tmp_path):
    root, rows = shell_plugin(tmp_path, post=helpers.recording('gate_post'),
                              prompt_entry=helpers.recording('gate_prompt'))
    home = Home(tmp_path / 'home', [root], rows, test_no_launcher=True)
    home.run([prompt(helpers.prompt_event('hi')), before(shell_call()), before(shell_call(tool='made_up', call='u')),
              {'hook': 'execute.after', 'event': helpers.after_event('echo hi')}])
    lines = home.log()
    assert {line['command'] for line in lines} >= {'plan', 'prompt', 'pre', 'post', 'unknown-tool'}
    assert all(line['test_options'].get('test_no_launcher') is True for line in lines), lines
    bridge = helpers.Bridge(tmp_path / 'status', [root], rows, test_no_launcher=True)
    bridge.data.joinpath('last-plan.json').write_text(json.dumps({'harness_version': '2.2.5'}), encoding='utf-8')
    assert 'test option: test_no_launcher = true' in bridge.status()


def test_without_test_no_launcher_no_log_line_names_it(tmp_path, monkeypatch):
    root, rows = shell_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows, launch_token=launched(tmp_path / 'home', monkeypatch))
    home.run([before(shell_call())])
    lines = home.log()
    assert lines and all('test_no_launcher' not in line['test_options'] for line in lines), lines


# ---- the processes the plugin starts


def test_every_interpreter_the_plugin_starts_runs_isolated_and_writes_no_bytecode():
    source = (BRIDGE / 'opencode' / 'lib' / 'runner_call.js').read_text(encoding='utf-8')
    assert 'export const PYTHON_FLAGS = ["-I", "-B"];' in source
    starts = re.findall(r'runProcess\([^,]+, \[([^\]]*)\]', source)
    assert starts and all(args.startswith('...PYTHON_FLAGS') for args in starts), starts
    assert 'runProcess' not in (BRIDGE / 'opencode' / 'index.js').read_text(encoding='utf-8')
