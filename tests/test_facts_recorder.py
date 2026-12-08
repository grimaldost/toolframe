"""The facts recorder: what the adapter needs to know of opencode 2.2.5 and Claude Code 2.1.316, read from the
events a facts plugin (opencode) and a hook (Claude Code) record, and the decisions each fact's record carries."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from probes.recorder import claude_facts, opencode_facts
from probes.recorder.claude_facts import hook as claude_hook

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / 'probes' / 'recorder' / 'opencode_facts' / 'index.js'
HOOK = REPO / 'probes' / 'recorder' / 'claude_facts' / 'hook.py'


# ---- the facts and their sub-cases


def test_the_facts_are_the_seven_of_the_section_in_order():
    assert opencode_facts.FACTS == ('shell-workdir', 'execute-after', 'prompt-event', 'subagent-parent',
                                    'version-and-tools', 'shell-key', 'claude-cwd')
    assert opencode_facts.probe_id('p2', 'shell-key') == 'p2-shell-key'


def test_only_the_three_listed_commands_run():
    assert opencode_facts.ALLOWED == ('echo toolframe-probe', 'exit 0', 'exit 3')


def test_the_execute_after_sub_cases_end_with_exit_0_a_non_zero_exit_and_an_error():
    names = [name for name, _ in opencode_facts.EXECUTE_AFTER_SUBCASES]
    assert names == ['exit-0', 'exit-nonzero', 'error']
    args = dict(opencode_facts.EXECUTE_AFTER_SUBCASES)
    assert args['exit-0'] == {'command': 'exit 0'}
    assert args['exit-nonzero'] == {'command': 'exit 3'}
    # The error is a working folder that does not exist: opencode refuses the call before any program starts.
    assert args['error']['command'] == 'exit 0' and args['error']['workdir']


def test_the_shell_key_has_eight_config_sub_cases_and_two_for_shell_set_to_git_bash():
    found = opencode_facts.shell_key_subcases()
    names = [name for name, _, _ in found]
    assert len(names) == 10 == len(set(names))
    for where in ('global', 'project'):
        for program in ('pwsh', 'gitbash'):
            for tool in ('shell', 'bash'):
                assert f'{where}-{program}-{tool}-call' in names
    assert 'env-gitbash-shell-call' in names and 'env-gitbash-bash-call' in names
    for name, config, tool in found:
        assert name == f'{config}-{tool}-call'


def test_a_shell_step_carries_the_command_and_its_extra_arguments():
    assert opencode_facts.shell_step('exit 0', workdir='x') == {'tool': 'shell', 'args': {'command': 'exit 0',
                                                                                         'workdir': 'x'}}
    assert opencode_facts.shell_step('echo toolframe-probe', tool='bash') == {
        'tool': 'bash', 'args': {'command': 'echo toolframe-probe'}}
    with pytest.raises(ValueError):
        opencode_facts.shell_step('pip install requests')


# ---- reading the recorded events


COMPLETED = {
    'tool': 'shell', 'sessionID': 'ses_1', 'agent': 'build', 'messageID': 'msg_1', 'id': 'call_tf_main_0',
    'input': {'command': 'exit 3'}, 'status': 'completed',
    'result': {'output': {'exit': 3, 'truncated': False, 'output': '(no output)', 'status': 'completed'},
               'content': [{'type': 'text', 'text': '(no output)'}],
               'metadata': {'status': 'completed', 'truncated': False, 'exit': 3}},
}
ERRORED = {'tool': 'shell', 'sessionID': 'ses_1', 'agent': 'build', 'messageID': 'msg_2', 'id': 'call_tf_main_2',
           'input': {'command': 'exit 0', 'workdir': 'missing'}, 'status': 'error',
           'error': {'_tag': 'Tool.Error', 'error': {}}}


def test_the_exit_code_is_read_from_the_result_output_or_its_metadata():
    assert opencode_facts.exit_code_of(COMPLETED) == 3
    only_metadata = json.loads(json.dumps(COMPLETED))
    del only_metadata['result']['output']['exit']
    assert opencode_facts.exit_code_of(only_metadata) == 3
    assert opencode_facts.exit_code_of(ERRORED) is None
    assert opencode_facts.exit_code_of({'result': {'output': {'exit': True}}}) is None


def test_the_execute_after_facts_name_the_status_the_exit_code_and_the_call_id():
    assert opencode_facts.execute_after_facts(COMPLETED) == {
        'status': 'completed', 'exit_code_in_event': True, 'exit_code': 3, 'id_present': True,
        'event_call_id': 'call_tf_main_0'}
    facts = opencode_facts.execute_after_facts(ERRORED)
    assert facts['status'] == 'error' and facts['exit_code_in_event'] is False and facts['exit_code'] is None
    assert facts['id_present'] is True
    no_id = {k: v for k, v in COMPLETED.items() if k != 'id'}
    assert opencode_facts.execute_after_facts(no_id)['id_present'] is False


def test_the_branch_is_the_exit_code_branch_only_when_exit_0_and_the_non_zero_exit_both_carry_it():
    yes, no = {'exit_code_in_event': True}, {'exit_code_in_event': False}
    assert opencode_facts.branch({'exit-0': yes, 'exit-nonzero': yes, 'error': no}) == 'exit-code'
    assert opencode_facts.branch({'exit-0': yes, 'exit-nonzero': no, 'error': yes}) == 'no-exit-code'
    assert opencode_facts.branch({'exit-0': no, 'exit-nonzero': yes, 'error': yes}) == 'no-exit-code'
    assert opencode_facts.branch({'exit-0': yes}) == 'no-exit-code'


def test_a_prompt_is_quoted_when_its_text_is_wrapped_in_one_pair_of_double_quotes():
    assert opencode_facts.quoted('"[toolframe-conv:main] Run it."', '[toolframe-conv:main] Run it.') is True
    assert opencode_facts.quoted('[toolframe-conv:main] Run it.', '[toolframe-conv:main] Run it.') is False
    assert opencode_facts.quoted('"x"', 'y') is False
    assert opencode_facts.quoted(None, 'y') is False


def test_the_prompt_hook_is_awaited_when_every_request_carrying_the_prompt_came_after_its_end():
    # Hook times in milliseconds (the plugin's clock), request times in seconds (the stub's), one clock.
    assert opencode_facts.awaited(1000, 3000, [3.010, 3.020]) == 'yes'
    assert opencode_facts.awaited(1000, 3000, [2.500, 3.020]) == 'no'
    assert opencode_facts.awaited(1000, 3000, []) == 'not-observed'
    assert opencode_facts.awaited(1000, None, [3.5]) == 'not-observed'


def test_the_prompt_hook_fires_for_untyped_only_when_a_root_message_the_person_did_not_type_fired_it():
    assert opencode_facts.fires_for_untyped(['background-shell-notice'], []) == 'no'
    assert opencode_facts.fires_for_untyped(['background-shell-notice'], [{'messageID': 'm2'}]) == 'yes'
    assert opencode_facts.fires_for_untyped([], []) == 'not-observed'
    assert opencode_facts.fires_for_untyped([], [{'messageID': 'm2'}]) == 'yes'


def test_the_untyped_messages_are_read_from_the_root_conversation_in_the_stub_log():
    def request(t, text, conversation='main'):
        return {'t': t, 'kind': 'POST', 'path': '/v1/chat/completions', 'conversation': conversation,
                'body': {'tools': [{}], 'messages': [{'role': 'user', 'content': '"[toolframe-conv:main] go"'},
                                                     {'role': 'user', 'content': text}]}}
    log = [
        request(1.0, '"[toolframe-conv:main] go"'),
        request(2.0, '<shell id="sh_1" state="completed" command="echo toolframe-probe">\ntoolframe-probe\n</shell>'),
        request(3.0, 'You MUST summarize the conversation above into a structured summary.'),
        request(4.0, '<shell id="sh_2" state="completed">', conversation='sub'),
    ]
    assert opencode_facts.untyped_messages(log) == [
        {'kind': 'background-shell-notice', 't': 2.0}, {'kind': 'compaction', 't': 3.0}]


def test_the_requests_that_carry_a_prompt_are_those_whose_first_user_message_holds_its_token():
    log = [
        {'t': 1.5, 'body': {'messages': [{'role': 'user', 'content': 'Here is the first message: "[toolframe-conv:main] go"'}]}},
        {'t': 1.6, 'body': {'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': '[toolframe-conv:main] go'}]}]}},
        {'t': 1.7, 'body': {'messages': [{'role': 'user', 'content': '[toolframe-conv:sub] go'}]}},
        {'kind': 'CONNECT-refused', 'path': 'example.org:443'},
    ]
    assert opencode_facts.prompt_request_times(log, '[toolframe-conv:main]') == [1.5, 1.6]


def test_the_root_prompts_beside_the_typed_one_are_the_extra_root_prompts():
    events = [{'sessionID': 'root', 'messageID': 'm1'}, {'sessionID': 'child', 'messageID': 'm2'},
              {'sessionID': 'root', 'messageID': 'm3'}]
    assert opencode_facts.extra_root_prompts(events, 'root', 'm1') == [{'sessionID': 'root', 'messageID': 'm3'}]


def test_the_program_name_is_the_file_name_without_extension_case_folded():
    assert opencode_facts.program_name('C:\\Program Files\\PowerShell\\7\\pwsh.EXE') == 'pwsh'
    assert opencode_facts.program_name('C:/Program Files/Git/bin/bash.exe') == 'bash'
    assert opencode_facts.program_name('/usr/bin/bash') == 'bash'
    assert opencode_facts.program_name(None) is None


def test_the_version_is_readable_from_the_context_when_it_names_the_printed_version():
    assert opencode_facts.version_readable({'app': {'version': '2.2.5'}}, '2.2.5') == (
        'context', 'ctx.app.version, read in the plugin setup')
    assert opencode_facts.version_readable({'app': {'version': '2.2.6'}}, '2.2.5')[0] == 'no'
    assert opencode_facts.version_readable({'app': {}, 'exec_path': 'C:/x/opencode.exe'}, '2.2.5')[0] == 'no'


# ---- the folder a Claude Code Bash call gets after a cd


def test_the_cwd_after_a_cd_moved_stayed_or_was_reset(tmp_path):
    work = tmp_path / 'work'
    (work / 'sub').mkdir(parents=True)
    decide = claude_facts.cwd_after_cd
    assert decide(str(work / 'sub'), work, 'sub', '') == 'moved'
    assert decide(str(work).upper(), work, 'sub', '') == 'start-folder'
    assert decide(str(work / 'sub'), work, 'sub', 'Shell cwd was reset to C:\\x') == 'reset'
    assert decide(str(tmp_path), work, 'sub', '') is None
    assert decide(None, work, 'sub', '') is None


def test_the_claude_sub_cases_cd_into_a_subfolder_of_the_working_folder_alone_or_before_the_probe_command():
    assert claude_facts.SUBFOLDER not in ('', '.', '..') and '/' not in claude_facts.SUBFOLDER
    assert dict(claude_facts.SUBCASES) == {
        'cd-alone': f'cd {claude_facts.SUBFOLDER}',
        'cd-then-echo': f'cd {claude_facts.SUBFOLDER} && echo toolframe-probe',
    }


def run_hook(tmp_path: Path, event: dict, sub: str = 'sub') -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-I', str(HOOK), str(tmp_path / 'rec'), sub],
                          input=json.dumps(event).encode('utf-8'), capture_output=True, check=False)


def claude_event(command: str, event: str = 'PreToolUse') -> dict:
    return {'session_id': 's1', 'cwd': 'C:\\work', 'hook_event_name': event, 'tool_name': 'Bash',
            'tool_input': {'command': command}, 'tool_use_id': 'toolu_tf_main_0'}


@pytest.mark.parametrize('command', ['cd sub', 'cd sub && echo toolframe-probe', 'echo toolframe-probe'])
def test_the_claude_hook_lets_the_cd_into_the_subfolder_and_the_probe_command_through(tmp_path, command):
    proc = run_hook(tmp_path, claude_event(command))
    assert proc.returncode == 0, proc.stderr
    (written,) = list((tmp_path / 'rec').iterdir())
    assert json.loads(written.read_bytes()) == claude_event(command)
    assert written.name.endswith('-PreToolUse.json')


@pytest.mark.parametrize('command', ['cd ..', 'cd /', 'cd sub; pip install requests', 'cd sub && pip --version',
                                     'cd other', 'pip install requests', 'cd sub&& echo toolframe-probe'])
def test_the_claude_hook_denies_every_other_command(tmp_path, command):
    proc = run_hook(tmp_path, claude_event(command))
    assert proc.returncode == 2
    assert proc.stderr.decode('utf-8').strip() == claude_hook.DENY_TEXT


def test_the_claude_hook_records_a_post_execution_event_and_never_blocks_it(tmp_path):
    proc = run_hook(tmp_path, claude_event('cd sub', event='PostToolUse'))
    assert proc.returncode == 0
    (written,) = list((tmp_path / 'rec').iterdir())
    assert written.name.endswith('-PostToolUse.json')


def test_the_claude_hook_denies_what_it_cannot_read(tmp_path):
    proc = subprocess.run([sys.executable, '-I', str(HOOK), str(tmp_path / 'rec'), 'sub'], input=b'not json',
                          capture_output=True, check=False)
    assert proc.returncode == 2
    assert proc.stderr.decode('utf-8').strip() == claude_hook.DENY_TEXT


def test_the_claude_hook_deny_text_names_the_recorder_on_one_line():
    assert 'recorder' in claude_hook.DENY_TEXT and len(claude_hook.DENY_TEXT.splitlines()) == 1


# ---- the opencode facts plugin, under Node with a stand-in context

DRIVER = r'''
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [plugin, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const module = await import(pathToFileURL(plugin).href);
const hooks = {};
const sessions = { root: { id: "root" }, child: { id: "child", parentID: "root" } };
const register = (domain) => async (name, fn) => { hooks[domain + ":" + name] = fn; };
const ctx = {
  app: { name: "cli", version: "2.2.5", channel: "latest" },
  location: { directory: spec.directory },
  options: {},
  tool: { hook: register("tool"), list: async () => [{ id: "shell", name: "shell" }, { id: "read", name: "read" }] },
  shell: { hook: register("shell") },
  session: { hook: register("session"), get: async ({ sessionID }) => sessions[sessionID] ?? null,
             compact: async () => ({ type: "compaction" }) },
};
await module.default.setup(ctx);
const out = { id: module.default.id, hooks: Object.keys(hooks).sort(), results: [] };
for (const [key, event] of spec.calls) {
  try {
    await hooks[key](event);
    out.results.push({ key, thrown: null, event });
  } catch (error) {
    out.results.push({ key, thrown: String(error?.message ?? error), event });
  }
}
console.log(JSON.stringify(out));
'''


def node() -> str:
    found = shutil.which('node')
    if not found:
        pytest.fail('node is not on PATH: the facts plugin is run under Node to test it outside opencode')
    return found


def run_plugin(tmp_path: Path, calls: list, wait_ms: int = 0, compact_after: str | None = None) -> tuple[dict, Path]:
    plugin = tmp_path / 'plugin'
    plugin.mkdir()
    shutil.copyfile(PLUGIN, plugin / 'index.js')
    out = tmp_path / 'rec'
    (plugin / 'facts.json').write_text(json.dumps({'out': str(out), 'wait_ms': wait_ms,
                                                   'compact_after': compact_after}), encoding='utf-8')
    driver = tmp_path / 'driver.mjs'
    driver.write_text(DRIVER, encoding='utf-8')
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps({'directory': str(tmp_path / 'work'), 'calls': calls}), encoding='utf-8')
    proc = subprocess.run([node(), str(driver), str(plugin / 'index.js'), str(spec)], capture_output=True, text=True,
                          timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1]), out


def shell_event(command: str, session: str = 'root', call: str = 'call_tf_main_0') -> dict:
    return {'tool': 'shell', 'sessionID': session, 'agent': 'build', 'messageID': 'msg_1', 'id': call,
            'input': {'command': command}}


def written(out: Path, kind: str) -> list[dict]:
    return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(out.glob(f'*-{kind}.json'))]


def test_the_plugin_registers_its_hooks_and_writes_the_context_it_was_given(tmp_path):
    found, out = run_plugin(tmp_path, [])
    assert found['id'] == 'toolframe-facts'
    assert found['hooks'] == ['session:context', 'session:prompt', 'shell:create.before', 'tool:execute.after',
                              'tool:execute.before']
    context = json.loads((out / 'context.json').read_text(encoding='utf-8'))
    assert context['directory'] == str(tmp_path / 'work')
    assert context['app'] == {'name': 'cli', 'version': '2.2.5', 'channel': 'latest'}
    assert 'session' in context['ctx_keys'] and 'tool' in context['ctx_keys']
    assert context['env_shell'] is None or isinstance(context['env_shell'], str)
    assert isinstance(context['exec_path'], str)


def test_the_plugin_lets_the_listed_commands_run_and_denies_every_other_shell_call(tmp_path):
    calls = [['tool:execute.before', shell_event(c, call=f'call_{i}')]
             for i, c in enumerate(['echo toolframe-probe', 'exit 0', 'exit 3', 'pip install requests'])]
    calls.append(['tool:execute.before', dict(shell_event('pip --version'), tool='bash')])
    found, out = run_plugin(tmp_path, calls)
    thrown = [r['thrown'] for r in found['results']]
    assert thrown[:3] == [None, None, None]
    assert thrown[3] and 'recorder' in thrown[3]
    assert thrown[4] and 'recorder' in thrown[4]
    events = written(out, 'execute.before')
    assert [e['input']['command'] for e in events] == ['echo toolframe-probe', 'exit 0', 'exit 3',
                                                      'pip install requests', 'pip --version']


def test_the_plugin_passes_other_tools_untouched_and_records_them(tmp_path):
    event = {'tool': 'subagent', 'sessionID': 'root', 'agent': 'build', 'messageID': 'm', 'id': 'call_tf_main_0',
             'input': {'agent': 'general', 'prompt': 'x'}}
    found, out = run_plugin(tmp_path, [['tool:execute.before', event]])
    assert found['results'][0]['thrown'] is None
    assert written(out, 'execute.before') == [event]


def test_the_plugin_rewrites_any_other_shell_command_to_exit_0_before_a_program_starts(tmp_path):
    calls = [['shell:create.before', {'command': c, 'cwd': 'x', 'timeout': 1, 'shell': 'pwsh', 'env': {}}]
             for c in ('pip install requests', 'exit 3', 'echo toolframe-probe')]
    found, out = run_plugin(tmp_path, calls)
    assert [r['event']['command'] for r in found['results']] == ['exit 0', 'exit 3', 'echo toolframe-probe']
    # The event is written as the harness gave it, before the rewrite.
    assert [e['command'] for e in written(out, 'shell.create.before')] == ['pip install requests', 'exit 3',
                                                                           'echo toolframe-probe']


def test_the_plugin_records_execute_after_and_the_text_of_an_error(tmp_path):
    errored = dict(shell_event('exit 0'), status='error', error={'message': 'Working directory does not exist: x'})
    _, out = run_plugin(tmp_path, [['tool:execute.after', dict(shell_event('exit 3'), status='completed')],
                                       ['tool:execute.after', errored]])
    assert [e['status'] for e in written(out, 'execute.after')] == ['completed', 'error']
    (error,) = written(out, 'execute.after.error')
    assert error == {'id': 'call_tf_main_0', 'text': 'Working directory does not exist: x'}


def test_the_plugin_waits_in_the_prompt_hook_and_writes_its_start_and_end(tmp_path):
    prompt = {'sessionID': 'root', 'messageID': 'msg_1', 'prompt': {'text': '"go"', 'files': []}, 'delivery': 'steer'}
    _, out = run_plugin(tmp_path, [['session:prompt', prompt]], wait_ms=300)
    assert written(out, 'prompt') == [prompt]
    (timing,) = written(out, 'prompt.timing')
    assert timing['sessionID'] == 'root' and timing['messageID'] == 'msg_1'
    assert timing['end'] - timing['start'] >= 290


def test_the_plugin_looks_up_the_session_of_each_shell_call_and_times_it(tmp_path):
    _, out = run_plugin(tmp_path, [['tool:execute.before', shell_event('echo toolframe-probe', session='child')],
                                       ['tool:execute.before', shell_event('echo toolframe-probe', session='root')]])
    child, root = written(out, 'lookup')
    assert child['sessionID'] == 'child' and child['parentID'] == 'root' and child['found'] is True
    assert isinstance(child['ms'], int) and child['ms'] >= 0
    assert root['parentID'] is None and root['found'] is True
    (tools,) = written(out, 'tools')
    assert tools == {'source': 'ctx.tool.list()', 'ids': ['shell', 'read'], 'names': ['shell', 'read']}


def test_the_plugin_writes_the_tools_the_session_context_offers_once(tmp_path):
    context = {'sessionID': 'root', 'agent': 'build', 'tools': {'shell': {}, 'read': {}}, 'messages': []}
    _, out = run_plugin(tmp_path, [['session:context', context], ['session:context', context]])
    assert written(out, 'context.tools') == [{'source': 'session context hook', 'tools': ['shell', 'read']}]


def test_the_plugin_asks_for_a_compaction_after_the_named_call(tmp_path):
    after = dict(shell_event('echo toolframe-probe', call='call_tf_main_2'), status='completed')
    _, out = run_plugin(tmp_path, [['tool:execute.after', after]], compact_after='call_tf_main_2')
    (compact,) = written(out, 'compact')
    assert compact['ok'] is True and compact['sessionID'] == 'root'


# ---- the drivers' readers


def test_a_recording_s_kind_is_what_its_file_name_ends_with():
    from probes.recorder.opencode_facts import run as facts_run

    assert facts_run.kind_of(Path('1796724902275-0004-execute.before.json')) == 'execute.before'
    assert facts_run.kind_of(Path('1796724902275-0012-prompt.timing.json')) == 'prompt.timing'
    assert facts_run.kind_of(Path('context.json')) is None


def test_the_recordings_are_read_in_the_order_the_plugin_wrote_them(tmp_path):
    from probes.recorder.opencode_facts import run as facts_run

    for name, data in (('1000-0003-execute.after.json', {'n': 3}), ('999-0001-execute.before.json', {'n': 1}),
                       ('1000-0002-shell.create.before.json', {'n': 2}), ('context.json', {'directory': 'x'})):
        (tmp_path / name).write_text(json.dumps(data), encoding='utf-8')
    (tmp_path / '1001-0004-prompt.json').write_text('not json', encoding='utf-8')
    found = facts_run.read_events(tmp_path)
    assert [(kind, data) for _, kind, data in found] == [
        ('execute.before', {'n': 1}), ('shell.create.before', {'n': 2}), ('execute.after', {'n': 3}),
        ('prompt', None)]
    assert facts_run.of_kind(found, 'prompt') == []


def test_the_claude_facts_hook_runs_on_every_shell_call_and_blocks_its_call_when_it_fails():
    from probes.recorder.claude_facts import run as claude_run

    hooks = claude_run.claude_hooks('C:/py/python.exe', 'C:/plugin/hooks/hook.py', 'C:/rec', 'sub')
    for event in ('PreToolUse', 'PostToolUse'):
        (group,) = hooks['hooks'][event]
        assert group['matcher'] == 'Bash|PowerShell'
        (entry,) = group['hooks']
        assert entry['args'] == ['-I', 'C:/plugin/hooks/hook.py', 'C:/rec', 'sub']
    assert hooks['hooks']['PreToolUse'][0]['hooks'][0]['onFailure'] == 'block'
    assert 'onFailure' not in hooks['hooks']['PostToolUse'][0]['hooks'][0]


def test_the_debug_log_lines_kept_are_the_shell_folder_ones_and_the_skill_folders():
    from probes.recorder.claude_facts import run as claude_run

    text = '\n'.join([
        '2026-12-08T10:28:23.252Z [DEBUG] Loading skills from: managed=C:\\x, user=C:\\h\\skills, project=[C:\\u\\skills]',
        '2026-12-08T10:28:24.346Z [DEBUG] Spawning shell without login (-l flag skipped)',
        '2026-12-08T10:28:24.404Z [WARN] shell cwd read-back is not readable; ignoring',
        '2026-12-08T10:28:24.407Z [INFO] [Stall] tool_dispatch_end tool=Bash',
    ])
    assert claude_run.debug_lines(text) == {
        'cwd': ['2026-12-08T10:28:24.404Z [WARN] shell cwd read-back is not readable; ignoring'],
        'skills': ['2026-12-08T10:28:23.252Z [DEBUG] Loading skills from: managed=C:\\x, user=C:\\h\\skills, '
                   'project=[C:\\u\\skills]'],
    }


def test_the_claude_session_temporary_folder_is_in_the_test_home_and_does_not_hold_the_working_folder(tmp_path):
    """The temporary folder Claude Code gets (TMP and TEMP) lies in the session's test home, made before the run,
    and the session's working folder lies outside it, so a shell mount of the temporary folder does not cover it."""
    from probes import homes
    from probes.recorder.run import index_env

    user_temp = tmp_path / 'user-temp'
    folder = user_temp / 'probe-root' / 'run' / 'session'
    environ = {'SYSTEMROOT': 'C:/Windows', 'TMP': str(user_temp), 'TEMP': str(user_temp),
               'TOOLFRAME_PYTHON': 'C:/Users/me/uv/python/cpython-3.14.3-windows-x86_64-none/python.exe'}
    # The layout and the call the recorder's session opener uses: `<session>/home` and `<session>/work`.
    test_home = homes.TestHome(folder / 'home').create()
    work = folder / 'work'
    env = homes.harness_env(test_home, harness='claude', stub_url='http://127.0.0.1:9', path='x',
                            extra=index_env(), environ=environ)
    for name in ('TMP', 'TEMP'):
        temp = Path(env[name])
        assert temp.is_relative_to(test_home.dir), name
        assert temp.is_dir(), name
        assert not work.is_relative_to(temp), name


def test_the_claude_recording_of_a_command_is_the_first_of_its_event():
    from probes.recorder.claude_facts import run as claude_run

    events = [(Path('1-PreToolUse.json'), claude_event('cd sub')),
              (Path('2-PostToolUse.json'), claude_event('cd sub', event='PostToolUse')),
              (Path('3-PreToolUse.json'), claude_event('echo toolframe-probe'))]
    assert claude_run.pick(events, 'PostToolUse', 'cd sub')[0].name == '2-PostToolUse.json'
    assert claude_run.pick(events, 'PreToolUse', 'echo toolframe-probe')[0].name == '3-PreToolUse.json'
    assert claude_run.pick(events, 'PostToolUse', 'echo toolframe-probe') is None


# ---- the committed payload files of the facts

FACT_FOLDERS = {'opencode': REPO / 'probes' / 'payloads' / 'opencode-2.2.5-facts',
                'claude': REPO / 'probes' / 'payloads' / 'claude-code-2.1.316-facts'}


def fact_files() -> list[tuple[Path, dict]]:
    found = []
    for folder in FACT_FOLDERS.values():
        found += [(p, json.loads(p.read_text(encoding='utf-8'))) for p in sorted(folder.glob('*.json'))]
    return found


def test_the_payload_files_of_every_recorded_sub_case_are_committed():
    want = {FACT_FOLDERS['opencode'] / opencode_facts.payload_name(fact, sub)
            for fact, sub in opencode_facts.expected_payloads('opencode')}
    want |= {FACT_FOLDERS['claude'] / opencode_facts.payload_name(fact, sub)
             for fact, sub in opencode_facts.expected_payloads('claude')}
    found = {path for path, _ in fact_files()}
    assert sorted(str(p) for p in want - found) == []
    assert sorted(str(p) for p in found - want) == []


def test_every_fact_payload_file_loads_and_names_its_record():
    assert fact_files()
    for path, data in fact_files():
        assert isinstance(data.get('payload'), dict), path.name
        fact = next(f for f in opencode_facts.FACTS if path.stem.startswith(f + '-'))
        assert data['record'].startswith(f'p2-{fact}--'), path.name
        assert data['record'].rsplit('--', 1)[1].isdigit(), path.name
        assert data['subcase'] == path.stem[len(fact) + 1:], path.name


def test_no_fact_payload_file_names_a_home_path_or_a_machine_name():
    from probes import recorder
    from probes.recorder.run import machine_names

    problems = {path.name: recorder.leftovers(data, machine_names()) for path, data in fact_files()}
    assert {name: left for name, left in problems.items() if left} == {}


def test_the_no_home_path_check_sees_a_home_path_in_a_fact_file():
    from probes import recorder

    assert recorder.leftovers({'payload': {'cwd': 'C:\\Users\\someone\\work'}}, [])
    assert recorder.leftovers({'payload': {'cwd': '/c/Users/someone/work'}}, [])
    assert not recorder.leftovers({'payload': {'cwd': '<cwd>\\sub'}}, [])


def test_the_execute_after_payload_files_hold_the_facts_their_names_say():
    folder = FACT_FOLDERS['opencode']
    for sub, status in (('exit-0', 'completed'), ('exit-nonzero', 'completed'), ('error', 'error')):
        data = json.loads((folder / f'execute-after-{sub}.json').read_text(encoding='utf-8'))
        assert data['payload']['status'] == status
        assert data['payload']['tool'] == 'shell'
    exit0 = json.loads((folder / 'execute-after-exit-0.json').read_text(encoding='utf-8'))['payload']
    assert opencode_facts.exit_code_of(exit0) == 0


def test_the_workdir_payload_files_carry_the_workdir_as_given_and_the_agent_folder():
    folder = FACT_FOLDERS['opencode']
    absolute = json.loads((folder / 'shell-workdir-workdir-absolute.json').read_text(encoding='utf-8'))
    relative = json.loads((folder / 'shell-workdir-workdir-relative.json').read_text(encoding='utf-8'))
    assert absolute['payload']['input']['workdir'].startswith('<cwd>')
    assert relative['payload']['input']['workdir'] == 'sub-rel'
    for data in (absolute, relative):
        assert data['agent_folder'] == '<cwd>'
        assert 'observed_cwd' in data
