"""The facts recorder: what the adapter needs to know of opencode 2.2.5 and Claude Code 2.1.316, read from the
events a facts plugin (opencode) and a hook (Claude Code) record, and the decisions each fact's record carries."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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


# ---- the drivers' record logic, fed canned sessions (events plus a stub log)


def canned_driver(kind: str):
    """A driver of the facts (`opencode` or `claude`) that runs nothing and writes nothing: it keeps each payload
    file and each record it would write."""
    from probes.recorder.claude_facts import run as claude_run
    from probes.recorder.opencode_facts import run as facts_run

    base = claude_run.ClaudeFacts if kind == 'claude' else facts_run.Facts

    class Driver(base):
        def __init__(self) -> None:
            self.prefix = 'p2'
            self.payload_files: list[dict] = []
            self.records: list[dict] = []
            self.verdicts: list[str] = []

        def version(self, harness: str) -> str:
            return '2.1.316' if harness == 'claude' else '2.2.5'

        def rel(self, path: Path) -> str:
            return Path(path).name

        def scrub(self, item, **_):
            return lambda value: value

        def write_payload(self, harness, fact, subcase, probe, rep, payload, scrub, **extra):
            self.payload_files.append({'fact': fact, 'subcase': subcase, 'rep': rep, 'payload': payload, **extra})
            return f'probes/payloads/{fact}-{subcase}.json'

        def write_record(self, item, **fields):
            self.records.append(fields)
            return 'pass'

    return Driver()


WORK = Path('C:/probe/run/session/work')
SHELL_TOOLS_OFFERED = ['edit', 'glob', 'grep', 'question', 'read', 'shell', 'skill', 'subagent', 'webfetch',
                       'websearch', 'write']


def canned_item(events: list, results: dict | None = None, *, harness: str = 'opencode', context: dict | None = None,
                offered: list | None = None, claude_events: list = (), debug: dict | None = None) -> dict:
    """A session as a driver reads it after its launch: the events in the order the plugin wrote them, and a stub
    log whose one request carries `results` (call id: tool result text) and offers `offered`."""
    from probes import stub_model

    wire = 'anthropic' if harness == 'claude' else 'chat'
    messages: list = [{'role': 'user', 'content': f'{stub_model.token("main")} Run the scripted tool calls.'}]
    for call, text in (results or {}).items():
        if wire == 'chat':
            messages.append({'role': 'tool', 'tool_call_id': call, 'content': text})
        else:
            messages.append({'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': call,
                                                          'content': text, 'is_error': False}]})
    body = {'messages': messages, 'tools': [{'type': 'function', 'function': {'name': n}} for n in offered or []]}
    log = [{'t': 1.0, 'kind': 'POST', 'path': '/v1/chat/completions', 'conversation': 'main', 'body': body}]
    session = SimpleNamespace(harness=harness, workdir=WORK)
    return {'opened': SimpleNamespace(wire=wire, session=session), 'session': session, 'log': log,
            'events': [(Path(f'{1000 + i}-{i + 1:04d}-{kind}.json'), kind, data) for i, (kind, data) in
                       enumerate(events)],
            'context': context if context is not None else {'directory': str(WORK)}, 'problems': [],
            'evidence': {'stub_log': 'stub.jsonl'},
            'claude_events': list(claude_events), 'debug': debug or {'cwd': [], 'skills': []}}


def before(call: str, tool: str = 'shell', **input_: str) -> tuple[str, dict]:
    return 'execute.before', {'tool': tool, 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'msg_1',
                              'id': call, 'input': {'command': 'echo toolframe-probe', **input_}}


def create(shell: str, cwd: str = str(WORK), command: str = 'echo toolframe-probe') -> tuple[str, dict]:
    return 'shell.create.before', {'command': command, 'cwd': cwd, 'timeout': 120000, 'shell': shell, 'env': {}}


def after(call: str | None, command: str = 'echo toolframe-probe', exit_code: int | None = 0, tool: str = 'shell',
          **extra) -> tuple[str, dict]:
    event = {'tool': tool, 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'msg_1',
             'input': {'command': command}, 'status': 'completed',
             'result': {'output': {'exit': exit_code, 'output': ''}, 'metadata': {'exit': exit_code}}, **extra}
    if call is not None:
        event['id'] = call
    if exit_code is None:
        event.update(status='error', error={'_tag': 'Tool.Error', 'error': {}})
        del event['result']
    return 'execute.after', event


PWSH = 'C:\\Program Files\\PowerShell\\7\\pwsh.exe'
BASH = 'C:\\Program Files\\Git\\bin\\bash.exe'


def test_a_claude_cwd_record_that_does_not_count_writes_no_payload_file():
    driver = canned_driver('claude')
    reset = f'Shell cwd was reset to {WORK}'
    events = [(Path('1-PreToolUse.json'), dict(claude_event('cd sub'), cwd=str(WORK))),
              (Path('2-PostToolUse.json'), dict(claude_event('cd sub', event='PostToolUse'), cwd=str(WORK))),
              (Path('3-PreToolUse.json'), dict(claude_event('echo toolframe-probe'), cwd=str(WORK),
                                               tool_use_id='toolu_tf_main_1'))]
    item = canned_item([], {'toolu_tf_main_0': reset, 'toolu_tf_main_1': 'toolframe-probe'}, harness='claude',
                       claude_events=events)
    driver.record_claude_cwd(item, 1, 'cd-alone', 'cd sub')
    (rec,) = driver.records
    assert rec['fields']['cwd_after_cd'] == 'reset' and rec['inconclusive'] and not rec['reasons']
    assert driver.payload_files == [] and rec['fields']['payload_file'] is None
    # A record that counts still writes its payload file.
    moved = [(p, dict(d, cwd=str(WORK / 'sub')) if d['tool_input']['command'] == 'echo toolframe-probe' else d)
             for p, d in events]
    item = canned_item([], {'toolu_tf_main_0': '', 'toolu_tf_main_1': 'toolframe-probe'}, harness='claude',
                       claude_events=moved)
    driver.record_claude_cwd(item, 2, 'cd-alone', 'cd sub')
    assert driver.records[1]['fields']['cwd_after_cd'] == 'moved' and not driver.records[1]['inconclusive']
    assert [p['subcase'] for p in driver.payload_files] == ['cd-alone']


def claude_cwd_record(later_cwd: Path, cd_result: str = '') -> dict:
    """The record `record_claude_cwd` writes for a `cd sub` whose later call's PreToolUse `cwd` is `later_cwd`."""
    driver = canned_driver('claude')
    events = [(Path('1-PreToolUse.json'), dict(claude_event('cd sub'), cwd=str(WORK))),
              (Path('2-PostToolUse.json'), dict(claude_event('cd sub', event='PostToolUse'), cwd=str(later_cwd))),
              (Path('3-PreToolUse.json'), dict(claude_event('echo toolframe-probe'), cwd=str(later_cwd),
                                               tool_use_id='toolu_tf_main_1'))]
    item = canned_item([], {'toolu_tf_main_0': cd_result, 'toolu_tf_main_1': 'toolframe-probe'}, harness='claude',
                       claude_events=events)
    driver.record_claude_cwd(item, 1, 'cd-alone', 'cd sub')
    (rec,) = driver.records
    return rec


def test_a_claude_cwd_record_expects_one_of_the_counting_readings_and_a_start_folder_reading_names_its_stop():
    start = claude_cwd_record(WORK)
    moved = claude_cwd_record(WORK / 'sub')
    reset = claude_cwd_record(WORK, f'Shell cwd was reset to {WORK}')
    for rec in (start, moved, reset):
        assert rec['expected']['cwd_after_cd'] == ['moved', 'start-folder']
    # A start-folder reading counts and stays visible: its observed reading is one the record expects, and the
    # record names the stop it calls for.
    assert start['fields']['cwd_after_cd'] == 'start-folder'
    assert start['fields']['cwd_after_cd'] in start['expected']['cwd_after_cd']
    assert not start['reasons'] and not start['inconclusive']
    assert 'start folder' in start['fields']['stop'] and start['observed']['stop'] == start['fields']['stop']
    # A moved reading counts and calls for no stop; a reset does not count.
    assert moved['fields']['cwd_after_cd'] == 'moved' and moved['fields']['stop'] is None
    assert not moved['reasons'] and not moved['inconclusive']
    assert reset['fields']['cwd_after_cd'] == 'reset' and reset['inconclusive'] and reset['fields']['stop'] is None


def shell_key_item(events: list) -> dict:
    return canned_item(events, {'call_tf_main_0': 'toolframe-probe', 'call_tf_main_1': 'toolframe-probe'},
                       context={'directory': str(WORK), 'env_shell': None, 'ctx_keys': ['app', 'tool', 'session'],
                                'shell_key': {'global': PWSH, 'project': None}})


def test_a_shell_key_record_says_the_resolved_key_is_not_readable_and_names_the_sources_read_and_not_measured():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0'), create(PWSH), after('call_tf_main_0'),
              before('call_tf_main_1', tool='bash'), create(PWSH), after('call_tf_main_1', tool='bash')]
    driver.record_shell_key(shell_key_item(events), 0, 'global-pwsh', 'global', PWSH)
    for rec in driver.records:
        fields = rec['fields']
        assert fields['program'] == PWSH
        assert fields['shell_key_resolution'] == 'not-readable'
        assert fields['sources_read'] == list(opencode_facts.SHELL_KEY_SOURCES_READ)
        assert len(fields['sources_read']) == 2
        assert any('OPENCODE_CONFIG_DIR' in s for s in fields['sources_read'])
        assert any('.opencode/opencode.jsonc' in s for s in fields['sources_read'])
        text = ' '.join(fields['sources_not_measured'])
        for named in ('opencode.json ', 'XDG', 'OPENCODE_CONFIG ', 'OPENCODE_CONFIG_CONTENT', 'comments',
                      'trailing commas', 'precedence'):
            assert named in text + ' ', named


def test_a_shell_key_call_s_create_event_is_the_one_after_its_execute_before_never_the_one_at_its_index():
    driver = canned_driver('opencode')
    # Out of order (the bash call's events come first) and an extra create.before that follows no recorded call.
    events = [create('C:\\other\\extra.exe'),
              before('call_tf_main_1', tool='bash'), create(BASH), after('call_tf_main_1', tool='bash'),
              before('call_tf_main_0'), create(PWSH), after('call_tf_main_0')]
    driver.record_shell_key(shell_key_item(events), 0, 'global-pwsh', 'global', PWSH)
    shell_call, bash_call = driver.records
    assert shell_call['subcase'] == 'global-pwsh-shell-call' and shell_call['fields']['program'] == PWSH
    assert bash_call['subcase'] == 'global-pwsh-bash-call' and bash_call['fields']['program'] == BASH
    assert shell_call['evidence']['recording'] == '1005-0006-shell.create.before.json'
    assert bash_call['evidence']['recording'] == '1002-0003-shell.create.before.json'


def test_a_create_event_two_waiting_calls_could_own_is_given_to_neither():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0'), before('call_tf_main_1', tool='bash'), create(PWSH), create(BASH),
              after('call_tf_main_0'), after('call_tf_main_1', tool='bash')]
    driver.record_shell_key(shell_key_item(events), 0, 'global-pwsh', 'global', PWSH)
    for rec in driver.records:
        assert rec['fields']['program'] is None
        assert any('shell.create.before' in reason for reason in rec['reasons'])


def test_an_execute_after_record_pairs_its_event_by_the_call_id_never_by_its_index():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0', command='exit 0'), before('call_tf_main_1', command='exit 3'),
              before('call_tf_main_2', command='exit 0', workdir='missing'),
              # Out of order, with an extra event of another tool and one of a call the stub did not make.
              after('call_tf_main_2', command='exit 0', exit_code=None),
              after('call_tf_main_9', command='exit 0'),
              after('call_tf_main_x', tool='read'),
              after('call_tf_main_1', command='exit 3', exit_code=3),
              after('call_tf_main_0', command='exit 0', exit_code=0)]
    item = canned_item(events, {'call_tf_main_0': '', 'call_tf_main_1': '', 'call_tf_main_2': 'error'})
    driver.record_execute_after(item)
    found = {rec['subcase']: rec for rec in driver.records}
    assert [rec['reasons'] for rec in driver.records] == [[], [], []]
    assert found['exit-0']['fields']['exit_code'] == 0 and found['exit-0']['fields']['status'] == 'completed'
    assert found['exit-nonzero']['fields']['exit_code'] == 3
    assert found['error']['fields']['status'] == 'error'
    assert found['error']['fields']['exit_code_in_event'] is False
    assert {rec['fields']['event_call_id'] for rec in driver.records} == {
        'call_tf_main_0', 'call_tf_main_1', 'call_tf_main_2'}


def workdir_item(events: list) -> tuple[dict, dict]:
    given = {'workdir-absolute': str(WORK / 'sub-abs'), 'workdir-relative': 'sub-rel'}
    missing = 'Working directory does not exist: ' + str(WORK / 'sub-missing').replace('\\', '\\\\') + '"'
    item = canned_item(events, {'call_tf_main_0': 'toolframe-probe', 'call_tf_main_1': 'toolframe-probe',
                                'call_tf_main_2': '{"error": "' + missing + '}'},
                       context={'directory': str(WORK)})
    return item, given


def workdir_events(extra_first: list = ()) -> list:
    return [*extra_first,
            before('call_tf_main_0', workdir=str(WORK / 'sub-abs')), create(PWSH, cwd=str(WORK / 'sub-abs')),
            after('call_tf_main_0'),
            before('call_tf_main_1', workdir='sub-rel'), create(PWSH, cwd='sub-rel'), after('call_tf_main_1'),
            before('call_tf_main_2', command='exit 0', workdir='sub-missing'),
            after('call_tf_main_2', command='exit 0', exit_code=None)]


def test_the_relative_workdir_record_says_the_agent_folder_equals_the_process_folder_in_this_run():
    driver = canned_driver('opencode')
    item, given = workdir_item(workdir_events())
    driver.record_shell_workdir(item, given)
    absolute, relative = driver.records
    assert [absolute['reasons'], relative['reasons']] == [[], []]
    assert relative['fields']['resolution_error_folder'] == str(WORK / 'sub-missing')
    assert relative['fields']['relative_resolved_against'] == (
        'agent folder (equal to the process working folder in this run)')
    assert relative['fields']['observed_cwd'] == str(WORK / 'sub-rel')


def test_a_workdir_call_s_create_event_is_the_one_after_its_execute_before():
    driver = canned_driver('opencode')
    # An extra create.before with the same cwd as the absolute call's, before that call's execute.before.
    item, given = workdir_item(workdir_events([create(PWSH, cwd=str(WORK / 'sub-abs'))]))
    driver.record_shell_workdir(item, given)
    absolute, relative = driver.records
    assert absolute['evidence']['shell_create_recording'] == '1002-0003-shell.create.before.json'
    assert relative['evidence']['shell_create_recording'] == '1005-0006-shell.create.before.json'
    assert [absolute['reasons'], relative['reasons']] == [[], []]


def test_a_workdir_record_s_observed_cwd_is_the_folder_the_command_ran_in_and_the_raw_cwd_is_kept_apart():
    driver = canned_driver('opencode')
    item, given = workdir_item(workdir_events())
    driver.record_shell_workdir(item, given)
    absolute, relative = driver.records
    # Absolute: the folder shell.create.before names. Relative: its raw cwd resolved against the agent folder.
    assert absolute['fields']['observed_cwd'] == str(WORK / 'sub-abs')
    assert relative['fields']['observed_cwd'] == str(WORK / 'sub-rel')
    assert absolute['fields']['create_before_cwd'] == str(WORK / 'sub-abs')
    assert relative['fields']['create_before_cwd'] == 'sub-rel'
    for rec in (absolute, relative):
        assert rec['observed']['observed_cwd'] == rec['fields']['observed_cwd']
        assert 'runs_in' not in rec['fields'] and 'runs_in' not in rec['observed']
    files = {p['subcase']: p for p in driver.payload_files}
    assert files['workdir-absolute']['observed_cwd'] == str(WORK / 'sub-abs')
    assert files['workdir-relative']['observed_cwd'] == str(WORK / 'sub-rel')
    assert files['workdir-relative']['create_before_cwd'] == 'sub-rel'
    assert files['workdir-absolute']['create_before_cwd'] == str(WORK / 'sub-abs')
    assert all('runs_in' not in p for p in driver.payload_files)


def test_a_relative_workdir_whose_resolution_was_not_shown_has_no_observed_cwd():
    driver = canned_driver('opencode')
    item, given = workdir_item(workdir_events())
    item['log'][0]['body']['messages'][-1]['content'] = 'some other error'
    driver.record_shell_workdir(item, given)
    _, relative = driver.records
    assert relative['fields']['observed_cwd'] is None
    assert relative['fields']['create_before_cwd'] == 'sub-rel'
    assert relative['inconclusive']


def test_the_offered_tools_are_those_of_the_code_mode_off_home_and_the_code_mode_on_list_is_kept_apart():
    driver = canned_driver('opencode')
    context = {'directory': str(WORK), 'app': {'name': 'cli', 'version': '2.2.5', 'channel': 'latest'},
               'ctx_keys': ['app', 'tool'], 'exec_path': 'C:/bin/opencode.exe'}
    tools = ('tools', {'source': 'ctx.tool.list()', 'ids': ['shell', 'patch'], 'names': ['shell', 'patch']})
    off = canned_item([tools, ('context.tools', {'tools': SHELL_TOOLS_OFFERED})], context=context,
                      offered=SHELL_TOOLS_OFFERED)
    on = canned_item([tools, ('context.tools', {'tools': SHELL_TOOLS_OFFERED + ['execute']})], context=context,
                     offered=SHELL_TOOLS_OFFERED + ['execute'])
    on['evidence'] = {'stub_log': 'on-stub.jsonl'}
    driver.record_version_and_tools(off, code_mode_on=on)
    (rec,) = driver.records
    fields = rec['fields']
    assert rec['reasons'] == []
    assert fields['offered_tools'] == SHELL_TOOLS_OFFERED and 'execute' not in fields['offered_tools']
    assert fields['offered_tools_code_mode_on'] == SHELL_TOOLS_OFFERED + ['execute']
    assert fields['switched_off'] == list(opencode_facts.SWITCHED_OFF)
    assert fields['switches_setting'] == opencode_facts.SWITCHES
    assert fields['version_readable'] == 'context'
    assert rec['evidence']['code_mode_on_stub_log'] == 'on-stub.jsonl'


def test_the_switches_are_harness_kit_s_four_each_a_permissions_rule_and_a_tool_use_deny_and_image_generation_off():
    tools = ('execute', 'opencode_worktree_create', 'opencode_session_move', 'experimental_image_generate')
    assert opencode_facts.SWITCHED_OFF == tools
    assert opencode_facts.SWITCHES == {
        'permissions': [{'action': tool, 'resource': '*', 'effect': 'deny'} for tool in tools],
        'policies': [{'action': 'tool.use', 'resource': f'{tool}:*', 'effect': 'deny'} for tool in tools],
        'experimental': {'image_generate': False},
    }


def test_the_switched_off_tools_are_those_harness_kit_s_homes_switch_off_at_the_pinned_clone():
    import ast
    import os

    root = os.environ.get('TOOLFRAME_KIT_REFERENCE')
    if not root:
        pytest.skip('TOOLFRAME_KIT_REFERENCE is unset: harness-kit is read from the pinned reference')
    source = Path(root) / 'harness-kit' / 'src' / 'harness_kit' / 'harnesses' / 'opencode.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    (value,) = [node.value for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == 'SWITCHED_OFF' for t in node.targets)]
    assert ast.literal_eval(value) == opencode_facts.SWITCHED_OFF
    assert "'experimental': {'image_generate': False}" in source.read_text(encoding='utf-8')


@pytest.mark.parametrize('tool', ['execute', 'opencode_worktree_create', 'opencode_session_move',
                                  'experimental_image_generate'])
def test_a_record_naming_a_switched_off_tool_among_the_offered_tools_of_the_switched_home_fails(tool):
    driver = canned_driver('opencode')
    context = {'directory': str(WORK), 'app': {'name': 'cli', 'version': '2.2.5', 'channel': 'latest'}}
    both = canned_item([], context=context, offered=SHELL_TOOLS_OFFERED + [tool])
    driver.record_version_and_tools(both, code_mode_on=both)
    assert any(tool in reason for reason in driver.records[0]['reasons'])
    assert driver.records[0]['observed']['switched_off_offered'] == [tool]


def test_the_version_and_tools_record_expects_none_of_the_switched_off_tools_offered():
    """The record fails when any switched-off tool is offered, so its `expected` names every one of them."""
    driver = canned_driver('opencode')
    context = {'directory': str(WORK), 'app': {'name': 'cli', 'version': '2.2.5', 'channel': 'latest'}}
    off = canned_item([], context=context, offered=SHELL_TOOLS_OFFERED)
    on = canned_item([], context=context, offered=SHELL_TOOLS_OFFERED + ['execute'])
    driver.record_version_and_tools(off, code_mode_on=on)
    (rec,) = driver.records
    assert rec['reasons'] == []
    assert rec['expected'] == {'version': '2.2.5', 'switched_off': list(opencode_facts.SWITCHED_OFF),
                               'switched_off_offered': []}
    assert rec['observed']['switched_off_offered'] == []


def test_the_version_and_tools_sessions_keep_their_home_config_and_only_the_first_home_is_switched(tmp_path):
    """The first session's home carries harness-kit's switches, the Code Mode on session's carries none, and each
    session's home config is copied into its evidence folder and cited by the record."""
    from probes import homes

    driver = canned_driver('opencode')
    configs: list = []

    def open_(harness, label, script, **_):
        folder = tmp_path / label
        test_home = homes.TestHome(folder / 'home').create()
        (folder / 'evidence').mkdir()
        session = SimpleNamespace(harness=harness, workdir=WORK, test_home=test_home.dir, evidence=folder / 'evidence')
        return SimpleNamespace(session=session, wire='chat')

    def install(opened, *, config=None, compact_after=None):
        configs.append(config)
        homes.write_opencode_config(homes.TestHome(opened.session.test_home), 'http://127.0.0.1:9', config)
        return [], tmp_path

    def launch(opened, argv, recordings):
        tools = SHELL_TOOLS_OFFERED + ([] if configs[-1] else ['execute'])
        item = canned_item([('context.tools', {'tools': tools})], offered=tools,
                           context={'directory': str(WORK), 'app': {'version': '2.2.5'}})
        item.update(opened=opened, session=opened.session)
        return item

    driver.open, driver.install_opencode, driver.launch = open_, install, launch
    driver.version_and_tools()
    assert configs == [opencode_facts.SWITCHES, None]
    (rec,) = driver.records
    assert rec['reasons'] == []
    off, on = rec['evidence']['opencode_config'], rec['evidence']['code_mode_on_opencode_config']
    assert [Path(off).name, Path(on).name] == ['opencode-config.jsonc', 'opencode-config.jsonc']
    copies = sorted(tmp_path.glob('*/evidence/opencode-config.jsonc'))
    assert len(copies) == 2
    by_label = {copy.parent.parent.name: json.loads(copy.read_text(encoding='utf-8')) for copy in copies}
    switched = by_label['facts-version-and-tools']
    assert switched['permissions'] == opencode_facts.SWITCHES['permissions']
    assert switched['policies'] == opencode_facts.SWITCHES['policies']
    assert switched['experimental'] == {'image_generate': False}
    assert 'permissions' not in by_label['facts-version-and-tools-code-mode-on']
    assert not [key for key in rec['evidence'] if 'log' in key and key not in ('stub_log', 'code_mode_on_stub_log')]


def test_the_typed_prompt_is_the_root_session_s_even_when_the_subagent_s_prompt_came_first():
    driver = canned_driver('opencode')
    typed_text = '"[toolframe-conv:main] Run the scripted tool calls."'
    events = [('prompt', {'sessionID': 'ses_child', 'messageID': 'msg_c', 'prompt': {'text': 'sub'}}),
              ('prompt', {'sessionID': 'ses_root', 'messageID': 'msg_r', 'prompt': {'text': typed_text}}),
              ('prompt.timing', {'sessionID': 'ses_root', 'messageID': 'msg_r', 'start': 500, 'end': 900}),
              before('call_tf_main_0')]
    item = canned_item(events)
    driver.record_prompt_event(item)
    (rec,) = driver.records
    assert rec['fields']['prompt_text'] == typed_text and rec['fields']['quoted'] is True
    assert rec['fields']['root_session_prompts'] == 1 and rec['fields']['child_prompts'] == ['sub']
    assert rec['fields']['awaited_before_model'] == 'yes'


def test_the_subagent_s_lookup_is_the_one_of_its_call_beside_other_lookups():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0', tool='subagent'),
              ('lookup', {'sessionID': 'ses_root', 'id': 'call_tf_main_7', 'ms': 3, 'parentID': None}),
              ('execute.before', dict(before('call_tf_sub_0')[1], sessionID='ses_child')),
              ('lookup', {'sessionID': 'ses_child', 'id': 'call_tf_sub_0', 'ms': 0, 'parentID': 'ses_root'})]
    item = canned_item(events, {'call_tf_sub_0': 'toolframe-probe'})
    driver.record_subagent_parent(item)
    (rec,) = driver.records
    assert rec['reasons'] == []
    assert rec['fields']['parent_id_found'] is True and rec['fields']['lookup_ms'] == 0
    assert rec['fields']['child_session_id'] == 'ses_child'


def test_the_prompt_event_record_carries_no_subcase_and_its_files_are_named_by_the_event_each_holds():
    driver = canned_driver('opencode')
    typed_text = '"[toolframe-conv:main] Run the scripted tool calls."'
    events = [('prompt', {'sessionID': 'ses_root', 'messageID': 'msg_r', 'prompt': {'text': typed_text}}),
              ('prompt.timing', {'sessionID': 'ses_root', 'messageID': 'msg_r', 'start': 500, 'end': 900}),
              before('call_tf_main_0'),
              ('prompt', {'sessionID': 'ses_child', 'messageID': 'msg_c', 'prompt': {'text': 'sub'}})]
    driver.record_prompt_event(canned_item(events))
    (rec,) = driver.records
    assert rec['reasons'] == []
    assert rec['subcase'] is None
    assert [(p['fact'], p['subcase'], p['rep'], p.get('named_by')) for p in driver.payload_files] == [
        ('prompt-event', 'typed', 1, 'event'), ('prompt-event', 'child', 1, 'event')]


def test_the_facts_written_as_one_record_are_prompt_event_subagent_parent_and_version_and_tools():
    assert opencode_facts.NAMED_BY_EVENT == ('prompt-event', 'subagent-parent', 'version-and-tools')


def test_the_subagent_parent_record_carries_no_subcase_and_its_file_is_named_by_the_event_it_holds():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0', tool='subagent'),
              ('execute.before', dict(before('call_tf_sub_0')[1], sessionID='ses_child')),
              ('lookup', {'sessionID': 'ses_child', 'id': 'call_tf_sub_0', 'ms': 0, 'parentID': 'ses_root'})]
    driver.record_subagent_parent(canned_item(events, {'call_tf_sub_0': 'toolframe-probe'}))
    (rec,) = driver.records
    assert rec['reasons'] == []
    assert rec['subcase'] is None
    assert [(p['fact'], p['subcase'], p['rep'], p.get('named_by')) for p in driver.payload_files] == [
        ('subagent-parent', 'child-call', 1, 'event')]


def test_the_version_and_tools_record_carries_no_subcase_and_its_file_is_named_by_the_event_it_holds():
    driver = canned_driver('opencode')
    context = {'directory': str(WORK), 'app': {'name': 'cli', 'version': '2.2.5', 'channel': 'latest'}}
    off = canned_item([], context=context, offered=SHELL_TOOLS_OFFERED)
    on = canned_item([], context=context, offered=SHELL_TOOLS_OFFERED + ['execute'])
    driver.record_version_and_tools(off, code_mode_on=on)
    (rec,) = driver.records
    assert rec['reasons'] == []
    assert rec['subcase'] is None
    assert [(p['fact'], p['subcase'], p['rep'], p.get('named_by')) for p in driver.payload_files] == [
        ('version-and-tools', 'context', 1, 'event')]


def test_a_payload_file_named_by_its_event_carries_the_event_and_no_subcase(tmp_path):
    from probes.recorder.opencode_facts import run as facts_run

    driver = canned_driver('opencode')
    driver.payloads, driver.names = tmp_path, []
    folder = tmp_path / 'opencode-2.2.5-facts'
    facts_run.Facts.write_payload(driver, 'opencode', 'prompt-event', 'child', 'p2-prompt-event', 1, {'text': 'x'},
                                  lambda value: value, named_by='event', hook_event='session prompt')
    data = json.loads((folder / 'prompt-event-child.json').read_text(encoding='utf-8'))
    assert data['record'] == 'p2-prompt-event--1' and data['event'] == 'child' and 'subcase' not in data
    facts_run.Facts.write_payload(driver, 'opencode', 'execute-after', 'exit-0', 'p2-execute-after', 1, {'id': 'x'},
                                  lambda value: value)
    data = json.loads((folder / 'execute-after-exit-0.json').read_text(encoding='utf-8'))
    assert data['subcase'] == 'exit-0' and 'event' not in data


def test_a_record_written_without_a_subcase_carries_no_subcase_field(tmp_path, monkeypatch, capsys):
    from probes.recorder.opencode_facts import run as facts_run

    monkeypatch.setenv('TOOLFRAME_OPENCODE_BIN', 'C:/bin/opencode-2.2.5.exe')
    monkeypatch.setenv('TOOLFRAME_PYTHON', 'C:/py/python.exe')
    driver = object.__new__(facts_run.Facts)
    driver.prefix, driver.out, driver.settings = 'p2', tmp_path, SimpleNamespace(records=tmp_path)
    driver.sha, driver.dirty, driver.craft = 'abc1234', False, '179981b'
    driver.verdicts, driver.versions = [], {'opencode': '2.2.5'}
    item = canned_item([])
    item.update(launch=SimpleNamespace(exit_code=0, seconds=1.0, invocation='opencode run'), db={'written': []},
                marker=[], foreign=[])
    common = dict(command='echo toolframe-probe', expected={}, observed={}, reasons=[], evidence={}, fields={})
    driver.write_record(item, fact='prompt-event', rep=1, subcase=None, **common)
    driver.write_record(item, fact='execute-after', rep=1, subcase='exit-0', **common)
    assert 'subcase' not in json.loads((tmp_path / 'p2-prompt-event--1.json').read_text(encoding='utf-8'))
    assert json.loads((tmp_path / 'p2-execute-after--1.json').read_text(encoding='utf-8'))['subcase'] == 'exit-0'


def test_a_shell_key_record_says_ctx_shell_s_other_members_were_not_enumerated_and_where_the_program_is_read():
    driver = canned_driver('opencode')
    events = [before('call_tf_main_0'), create(PWSH), after('call_tf_main_0'),
              before('call_tf_main_1', tool='bash'), create(PWSH), after('call_tf_main_1', tool='bash')]
    driver.record_shell_key(shell_key_item(events), 0, 'global-pwsh', 'global', PWSH)
    for rec in driver.records:
        fields = rec['fields']
        assert any('ctx.shell' in s and 'not enumerated' in s for s in fields['sources_not_measured'])
        assert fields['resolved_program_readable'] == {
            'source': "the `shell` of the shell.create.before event, the program opencode resolved for the call",
            'when': 'per call, after execute.before',
        }


def test_claude_s_debug_output_is_cited_under_a_key_without_log_in_its_name(tmp_path):
    """The gate reads an evidence key with `log` in its name as a stub or proxy request log; the debug output is
    not one."""
    driver = canned_driver('claude')
    session = SimpleNamespace(test_home=tmp_path / 'home', evidence=tmp_path / 'evidence')
    debug = session.test_home / 'claude-config' / 'debug'
    debug.mkdir(parents=True)
    session.evidence.mkdir()
    (debug / 'one.txt').write_text('2026-12-08T10:46:33.976Z [WARN] shell cwd read-back is not readable; ignoring\n',
                                   encoding='utf-8')
    driver.launch = lambda opened, argv, recordings: {'evidence': {'stub_log': 'stub.jsonl'}}
    item = driver.launch_claude(SimpleNamespace(session=session), [], tmp_path / 'recordings')
    assert item['evidence']['claude_debug'] == 'claude-debug.txt'
    assert (session.evidence / 'claude-debug.txt').is_file()
    assert [key for key in item['evidence'] if 'log' in key] == ['stub_log']


# ---- the committed payload files of the facts

FACT_FOLDERS = {'opencode': REPO / 'probes' / 'payloads' / 'opencode-2.2.5-facts',
                'claude': REPO / 'probes' / 'payloads' / 'claude-code-2.1.316-facts'}


def fact_files() -> list[tuple[Path, dict]]:
    found = []
    for folder in FACT_FOLDERS.values():
        found += [(p, json.loads(p.read_text(encoding='utf-8'))) for p in sorted(folder.glob('*.json'))]
    return found


def test_the_payload_files_of_every_recorded_sub_case_are_committed():
    """Every opencode sub-case has its file; a Claude Code sub-case has one only when its record counts."""
    want = {FACT_FOLDERS['opencode'] / opencode_facts.payload_name(fact, sub)
            for fact, sub in opencode_facts.expected_payloads('opencode')}
    may = {FACT_FOLDERS['claude'] / opencode_facts.payload_name(fact, sub)
           for fact, sub in opencode_facts.expected_payloads('claude')}
    found = {path for path, _ in fact_files()}
    assert sorted(str(p) for p in want - found) == []
    assert sorted(str(p) for p in found - want - may) == []


def test_a_claude_payload_file_is_committed_only_for_a_record_that_counts():
    for path, data in fact_files():
        if path.parent == FACT_FOLDERS['claude']:
            assert data.get('cwd_after_cd') in ('moved', 'start-folder'), path.name


def test_the_facts_module_docstring_names_every_hook_event_of_the_payload_files():
    doc = opencode_facts.__doc__
    events = {data.get('hook_event') for _, data in fact_files()} | {'PreToolUse'}
    assert None not in events
    for event in sorted(events):
        assert f'`{event}`' in doc, event
    # The subagent's prompt file comes from the typed prompt's record, and the docstring says why.
    assert '`prompt-event-child.json`' in doc


def test_every_fact_payload_file_loads_and_names_its_record():
    assert fact_files()
    for path, data in fact_files():
        assert isinstance(data.get('payload'), dict), path.name
        fact = next(f for f in opencode_facts.FACTS if path.stem.startswith(f + '-'))
        assert data['record'].startswith(f'p2-{fact}--'), path.name
        assert data['record'].rsplit('--', 1)[1].isdigit(), path.name
        # A fact with one record names its files by the event each holds; a fact with sub-cases, by the sub-case.
        named_by = 'event' if fact in opencode_facts.NAMED_BY_EVENT else 'subcase'
        assert data[named_by] == path.stem[len(fact) + 1:], path.name
        assert ('subcase' in data) == (named_by == 'subcase'), path.name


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


def test_the_workdir_payload_files_observed_cwd_is_the_folder_the_command_ran_in():
    """`observed_cwd` is an absolute folder (a leading placeholder): for the relative workdir, its raw cwd resolved
    against the agent folder; the raw cwd of shell.create.before is kept as `create_before_cwd`."""
    folder = FACT_FOLDERS['opencode']
    absolute = json.loads((folder / 'shell-workdir-workdir-absolute.json').read_text(encoding='utf-8'))
    relative = json.loads((folder / 'shell-workdir-workdir-relative.json').read_text(encoding='utf-8'))
    assert relative['create_before_cwd'] == 'sub-rel'
    assert relative['observed_cwd'] == '<cwd>\\sub-rel'
    assert absolute['observed_cwd'] == absolute['create_before_cwd'] == '<cwd>\\sub-abs'
    for data in (absolute, relative):
        assert 'runs_in' not in data
