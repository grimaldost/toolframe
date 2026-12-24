"""The plugin's content delivery (`toolframe/bridge/opencode/content.js`), run under Node with stand-in editors of
opencode's skill, command, agent and MCP transforms, in front of the bridge's runner and its `content` command."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import time
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.test_opencode_plugin import FakeHome, node, node_env, shell_plugin

FIXTURE = helpers.REPO / 'tests' / 'fixtures' / 'content_plugin'
CONTENT_JS = helpers.BRIDGE / 'opencode' / 'content.js'
CONTENT_PY = helpers.BRIDGE / 'content.py'

# Imports content.js, registers every domain into recording editors (noting whether each edit landed before the
# register call returned), then runs the spec's commands, `context` events and `shell.create.before` events, and
# prints what happened as one JSON object.
DRIVER = r'''
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [modulePath, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const content = await import(pathToFileURL(modulePath).href);
const out = { skills: [], commands: [], agents: [], mcp: [], synchronous: {}, prompts: [], contexts: [], shells: [],
  failure: null, errors: [], exports: Object.keys(content).sort() };
const commands = {};
const editors = {
  skill: { add: (info) => out.skills.push(info) },
  command: { add: (info) => { commands[info.name] = info; out.commands.push({ ...info, execute: typeof info.execute }); } },
  agent: { update: (id, fn) => { const agent = { id, permissions: [], request: {} }; fn(agent); out.agents.push(agent); } },
  mcp: { set: (name, config) => out.mcp.push([name, config]) },
};
const bridge = {
  options: spec.options, data: spec.options.data_folder, python: spec.options.python,
  state: { failure: null }, ready: Promise.resolve(),
  sendPrompt: async (sessionID, text, extra) => { out.prompts.push({ sessionID, text, extra }); },
  ...(spec.bridge ?? {}),
};
for (const domain of spec.domains ?? ["skill", "command", "agent", "mcp"]) {
  const before = { skill: out.skills.length, command: out.commands.length, agent: out.agents.length,
    mcp: out.mcp.length }[domain];
  const pending = content.register(domain, editors[domain], bridge);
  const after = { skill: out.skills.length, command: out.commands.length, agent: out.agents.length,
    mcp: out.mcp.length }[domain];
  out.synchronous[domain] = after > before;
  try { await pending; } catch (error) { out.errors.push(String(error?.message ?? error)); }
}
for (const run of spec.run ?? []) {
  try {
    await commands[run.name].execute({ sessionID: run.sessionID, prompt: { text: run.text }, delivery: "steer" });
  } catch (error) {
    out.errors.push(String(error?.message ?? error));
  }
}
for (const event of spec.contexts ?? []) {
  await content.onContext(event, bridge);
  out.contexts.push(event);
}
for (const event of spec.shells ?? []) {
  await content.onShellCreate(event, bridge);
  out.shells.push(event);
}
if (spec.expand) out.expanded = spec.expand.map(([template, args, names]) => (names === undefined
  ? content.expandArguments(template, args) : content.expandArguments(template, args, names)));
await bridge.ready;
out.failure = bridge.state.failure;
console.log(JSON.stringify(out));
'''


def run_content(folder: Path, roots: list[Path], *, module: Path = CONTENT_JS, **spec) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    data = folder / 'data'
    listing = helpers.write_list(folder / 'list' / 'opencode.toml', [])
    options = {'plugin_roots': [str(r) for r in roots], 'data_folder': str(data), 'python': helpers.python(),
               'allowed_list': str(listing), **spec.pop('options', {})}
    driver = folder / 'driver.mjs'
    driver.write_text(DRIVER, encoding='utf-8')
    spec_file = folder / f'spec-{time.monotonic_ns()}.json'
    spec_file.write_text(json.dumps({'options': options, **spec}), encoding='utf-8')
    done = subprocess.run([node(), str(driver), str(module), str(spec_file)], capture_output=True, text=True,
                          encoding='utf-8', timeout=120, env=node_env(), cwd=folder, check=False)
    assert done.returncode == 0, (done.stdout, done.stderr)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    out['log'] = helpers_log(data)
    return out


def helpers_log(data: Path) -> list[dict]:
    path = data / 'bridge-log.jsonl'
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.is_file() else []


def slashed(path: Path | str) -> str:
    return str(path).replace('\\', '/')


def other_plugin(folder: Path, *, agent: str = 'other-agent') -> Path:
    """A second plugin with a command named like the fixture's, and an agent."""
    root = helpers.make_plugin(folder, 'other', {})
    (root / 'commands').mkdir()
    (root / 'commands' / 'probe.md').write_text('---\ndescription: the other probe\n---\nOTHER-PROBE $ARGUMENTS\n')
    (root / 'agents').mkdir()
    (root / 'agents' / 'a.md').write_text(f'---\nname: {agent}\ndescription: another agent\n---\nOTHER-AGENT\n')
    return root


def content_losses(out: dict) -> list[str]:
    return [loss for line in out['log'] if line.get('source') == 'plugin' and line.get('command') == 'content'
            for loss in line.get('losses', [])]


# ---- registration


def test_every_domain_is_registered_before_the_register_call_returns(tmp_path):
    out = run_content(tmp_path, [FIXTURE])
    assert out['synchronous'] == {'skill': True, 'command': True, 'agent': True, 'mcp': True}
    assert out['errors'] == [] and out['failure'] is None


def test_the_content_line_says_when_the_content_read_started_and_how_long_it_took(tmp_path):
    # The evidence that the content read ran after the plan: its start, beside the runner's plan line.
    out = run_content(tmp_path, [FIXTURE])
    (line,) = [line for line in out['log'] if line.get('source') == 'plugin' and line.get('command') == 'content']
    detail = line['content']
    assert isinstance(detail['started'], str) and detail['started'] <= line['time'], detail
    assert isinstance(detail['ms'], int) and detail['ms'] >= 0, detail


def test_skills_are_added_with_the_plugin_prefix_their_path_and_expanded_bodies(tmp_path):
    out = run_content(tmp_path, [FIXTURE])
    skills = {s['id']: s for s in out['skills']}
    assert sorted(skills) == ['content-fixture:fixture-manual', 'content-fixture:fixture-skill']
    skill = skills['content-fixture:fixture-skill']
    assert skill['name'] == 'content-fixture:fixture-skill'
    assert skill['path'] == str(FIXTURE / 'skills' / 'fixture-skill' / 'SKILL.md')
    assert skill['description'].startswith("The fixture plugin's ordinary skill.")
    data = slashed(tmp_path / 'data' / 'plugins' / 'content-fixture')
    assert f'"{slashed(FIXTURE)}/skills/fixture-skill/scripts/show.py" hello' in skill['content']
    assert f'Its data folder is {data}.' in skill['content']
    assert '${CLAUDE_PLUGIN' not in skill['content']
    assert 'autoinvoke' not in skill
    assert skills['content-fixture:fixture-manual']['autoinvoke'] is False


def test_commands_register_with_the_plugin_prefix_and_a_bare_name_when_no_other_plugin_has_it(tmp_path):
    out = run_content(tmp_path, [FIXTURE, other_plugin(tmp_path / 'roots')])
    names = sorted(c['name'] for c in out['commands'])
    assert names == ['content-fixture:plain', 'content-fixture:probe', 'other:probe', 'plain']
    described = {c['name']: c['description'] for c in out['commands']}
    assert described['content-fixture:probe'] == ("The fixture plugin's command, which shows its arguments "
                                                  "(arguments: <first> [rest])")
    assert all(c['execute'] == 'function' for c in out['commands'])


def test_a_command_expands_its_arguments_by_claude_code_s_rules_and_goes_through_send_prompt(tmp_path):
    out = run_content(tmp_path, [FIXTURE], run=[
        {'name': 'probe', 'sessionID': 'ses_1', 'text': 'alpha "beta gamma" delta'},
        {'name': 'content-fixture:probe', 'sessionID': 'ses_2', 'text': 'solo'},
    ])
    first, second = out['prompts']
    assert first['sessionID'] == 'ses_1'
    assert first['text'] == (f'FIXTURE-COMMAND all=<<alpha "beta gamma" delta>> zero=<<alpha>> one=<<beta gamma>> '
                             f'two=<<delta>> indexed=<<beta gamma>> root=<<{slashed(FIXTURE)}>>\n')
    assert first['extra'] == {'origin': 'command', 'commandLine': '/probe alpha "beta gamma" delta'}
    assert second['text'].startswith('FIXTURE-COMMAND all=<<solo>> zero=<<solo>> one=<<$1>> two=<<$2>> '
                                     'indexed=<<$ARGUMENTS[1]>>')
    assert second['extra'] == {'origin': 'command', 'commandLine': '/content-fixture:probe solo'}


def test_a_command_with_no_placeholder_gets_its_arguments_as_a_final_line(tmp_path):
    out = run_content(tmp_path, [FIXTURE], run=[{'name': 'plain', 'sessionID': 's', 'text': 'close --stale'},
                                                {'name': 'plain', 'sessionID': 's', 'text': ''}])
    with_args, without = out['prompts']
    body = 'FIXTURE-PLAIN-COMMAND This command names no argument placeholder.'
    assert with_args['text'] == f'{body}\n\nARGUMENTS: close --stale'
    assert with_args['extra']['commandLine'] == '/plain close --stale'
    assert without['text'].rstrip('\n') == body
    assert without['extra']['commandLine'] == '/plain'


def test_the_argument_rules_on_their_own(tmp_path):
    cases = [
        ['$ARGUMENTS', '  a  "b c"  '],
        ['$0|$1|$2|$3', 'a "b c" d'],
        ['$ARGUMENTS[0]-$ARGUMENTS[2]', 'x y'],
        ['$10 $1', 'a b c d e f g h i j k'],
        ['none here', 'x'],
        ['none here', ''],
        ['$1 then $ARGUMENTS', ''],
        ['quote "$0"', '"unclosed words'],
    ]
    out = run_content(tmp_path, [FIXTURE], domains=[], expand=cases)
    assert out['expanded'] == [
        'a  "b c"',
        'a|b c|d|$3',
        'x-$ARGUMENTS[2]',
        'k b',
        'none here\n\nARGUMENTS: x',
        'none here',
        '$1 then ',
        'quote "unclosed words"',
    ]


def test_a_backslash_before_an_argument_placeholder_yields_the_literal_dollar(tmp_path):
    # Claude Code's documentation (skills, "Available string substitutions"): a single backslash right before `$`
    # and a digit, `ARGUMENTS` or a declared argument name yields the literal `$`; before any other `$` the
    # backslash stays; with two backslashes both stay and the placeholder still expands. An escaped placeholder
    # receives no argument, so a template whose placeholders are all escaped gets the final `ARGUMENTS:` line.
    cases = [
        [r'\$5', 'a b c d e f'],
        [r'cost \$1.00 for $0', 'apple'],
        [r'keep \$HOME and $0', 'x'],
        [r'\\$1', 'a b'],
        [r'\$ARGUMENTS and $ARGUMENTS', 'a b'],
        [r'\$ARGUMENTS[0] and $ARGUMENTS[0]', 'a'],
        [r'fix $issue on $branch, not \$issue', 'a b', ['issue', 'branch']],
        [r'\$other and $issue', 'a', ['issue']],
        [r'$issue/$branch', 'a', ['issue', 'branch']],
        [r'cap \$5, spends \$0.03 and \$3.90', 'a b c d e f'],
        [r'cap \$5', ''],
    ]
    out = run_content(tmp_path, [FIXTURE], domains=[], expand=cases)
    assert out['expanded'] == [
        '$5\n\nARGUMENTS: a b c d e f',
        'cost $1.00 for apple',
        r'keep \$HOME and x',
        r'\\b',
        '$ARGUMENTS and a b',
        '$ARGUMENTS[0] and a',
        'fix a on b, not $issue',
        r'\$other and a',
        'a/',
        'cap $5, spends $0.03 and $3.90\n\nARGUMENTS: a b c d e f',
        'cap $5',
    ]


def test_a_command_s_declared_argument_names_expand_and_escape(tmp_path):
    root = helpers.make_plugin(tmp_path / 'roots', 'named', {})
    (root / 'commands').mkdir()
    (root / 'commands' / 'fix.md').write_text(
        '---\ndescription: fix an issue\narguments: [issue, branch]\n---\n'
        'FIX $issue on $branch, costs \\$issue\n', encoding='utf-8')
    (root / 'commands' / 'spaced.md').write_text(
        '---\ndescription: names as a string\narguments: first second\n---\nSPACED $second-$first\n',
        encoding='utf-8')
    out = run_content(tmp_path, [root], run=[{'name': 'fix', 'sessionID': 's', 'text': '42 main'},
                                             {'name': 'spaced', 'sessionID': 's', 'text': 'x y'}])
    fixed, spaced = out['prompts']
    assert fixed['text'].rstrip('\n') == 'FIX 42 on main, costs $issue'
    assert spaced['text'].rstrip('\n') == 'SPACED y-x'


def test_an_agent_becomes_a_subagent_with_its_mapped_tools_its_model_and_its_body(tmp_path):
    out = run_content(tmp_path, [FIXTURE], options={'agent_models': {'sonnet': 'stub/stub-model'}})
    (agent,) = out['agents']
    assert agent['id'] == 'fixture-reviewer'
    assert agent['mode'] == 'subagent'
    assert agent['description'] == "The fixture plugin's reviewer agent. Reviews what it is given."
    assert agent['system'].startswith('FIXTURE-REVIEWER-MARKER')
    assert f'The plugin root is {slashed(FIXTURE)}.' in agent['system']
    assert agent['model'] == {'providerID': 'stub', 'id': 'stub-model'}
    assert agent['permissions'] == [{'action': '*', 'resource': '*', 'effect': 'deny'},
                                    {'action': 'read', 'resource': '*', 'effect': 'allow'},
                                    {'action': 'grep', 'resource': '*', 'effect': 'allow'},
                                    {'action': 'shell', 'resource': '*', 'effect': 'allow'}]
    losses = content_losses(out)
    assert any('NotebookEdit' in loss and 'fixture-reviewer' in loss for loss in losses), losses
    assert any('effort' in loss and 'fixture-reviewer' in loss for loss in losses), losses


def test_an_agent_without_a_tool_list_keeps_opencode_s_permissions_and_an_unknown_alias_sets_no_model(tmp_path):
    out = run_content(tmp_path, [other_plugin(tmp_path / 'roots')])
    (agent,) = out['agents']
    assert agent['permissions'] == [] and 'model' not in agent


def test_the_agent_s_temperature_is_set_on_its_own_requests_from_the_context_hook(tmp_path):
    out = run_content(tmp_path, [FIXTURE], contexts=[
        {'sessionID': 's', 'agent': {'id': 'fixture-reviewer'}, 'options': {}, 'system': []},
        {'sessionID': 's', 'agent': 'fixture-reviewer', 'options': {}, 'system': []},
        {'sessionID': 's', 'agent': {'id': 'build'}, 'options': {}, 'system': []},
    ])
    temperatures = [event['options'].get('temperature') for event in out['contexts']]
    assert temperatures == [0.42, 0.42, None]


def test_an_agent_name_two_plugins_share_fails_setup_naming_both(tmp_path):
    out = run_content(tmp_path, [FIXTURE, other_plugin(tmp_path / 'roots', agent='fixture-reviewer')])
    assert out['failure'] is not None
    assert 'fixture-reviewer' in out['failure']
    assert 'content-fixture' in out['failure'] and 'other' in out['failure']


def test_both_mcp_servers_are_set_with_their_variables_expanded_and_code_mode_off(tmp_path):
    out = run_content(tmp_path, [FIXTURE])
    servers = dict(out['mcp'])
    assert sorted(servers) == ['fixture-file', 'fixture-inline']
    data = slashed(tmp_path / 'data' / 'plugins' / 'content-fixture')
    for name, tool, mark in (('fixture-file', 'file_echo', 'from-mcp-json'),
                             ('fixture-inline', 'inline_echo', 'from-plugin-json')):
        config = servers[name]
        assert config['type'] == 'local' and config['codemode'] is False
        assert config['command'] == ['uv', 'run', '--no-project', '--', 'python',
                                     f'{slashed(FIXTURE)}/mcp/server.py', '--tool', tool]
        assert config['environment'] == {'FIXTURE_MCP_MARK': mark, 'CLAUDE_PLUGIN_ROOT': slashed(FIXTURE),
                                         'CLAUDE_PLUGIN_DATA': data}


def test_with_the_launcher_s_mcp_servers_only_the_listed_servers_are_set_and_the_rest_are_losses(tmp_path):
    out = run_content(tmp_path, [FIXTURE], options={'mcp_servers': ['fixture-inline']})
    assert [name for name, _ in out['mcp']] == ['fixture-inline']
    losses = content_losses(out)
    assert any('fixture-file' in loss and 'content-fixture' in loss and 'mcp_servers' in loss
               for loss in losses), losses
    assert not any('fixture-inline' in loss for loss in losses), losses


def test_an_empty_mcp_servers_sets_no_server_and_writes_a_loss_for_each(tmp_path):
    out = run_content(tmp_path, [FIXTURE], options={'mcp_servers': []})
    assert out['mcp'] == []
    losses = content_losses(out)
    for name in ('fixture-file', 'fixture-inline'):
        assert any(name in loss and 'mcp_servers' in loss for loss in losses), losses


def test_the_output_style_is_pushed_on_every_request_and_a_replacing_style_is_a_written_loss(tmp_path):
    out = run_content(tmp_path, [FIXTURE], contexts=[
        {'sessionID': 'main', 'agent': {'id': 'build'}, 'options': {}, 'system': [{'type': 'text', 'text': 'core'}]},
        {'sessionID': 'child', 'agent': {'id': 'fixture-reviewer'}, 'options': {}, 'system': []},
        {'sessionID': 'odd', 'options': {}},
    ])
    first, second, third = out['contexts']
    style = {'type': 'text', 'text': 'FIXTURE-STYLE-MARKER Answer in short paragraphs.'}
    assert first['system'] == [{'type': 'text', 'text': 'core'}, style]
    assert second['system'] == [style]
    assert 'system' not in third
    assert any('replacing-style' in loss for loss in content_losses(out))


def test_the_plugin_variables_reach_shells_with_one_root_and_neither_with_several(tmp_path):
    one = run_content(tmp_path / 'one', [FIXTURE], shells=[{'command': 'echo', 'env': {}}])
    data = slashed(tmp_path / 'one' / 'data' / 'plugins' / 'content-fixture')
    assert one['shells'][0]['env'] == {'CLAUDE_PLUGIN_ROOT': slashed(FIXTURE), 'CLAUDE_PLUGIN_DATA': data}
    several = run_content(tmp_path / 'several', [FIXTURE, other_plugin(tmp_path / 'roots')], shells=[
        {'command': 'echo', 'env': {'CLAUDE_PLUGIN_ROOT': 'inherited', 'CLAUDE_PLUGIN_DATA': 'inherited', 'X': '1'}}])
    assert several['shells'][0]['env'] == {'X': '1'}


def test_a_failed_content_read_registers_nothing_and_is_logged(tmp_path):
    out = run_content(tmp_path, [tmp_path / 'no-such-root'])
    assert out['skills'] == out['commands'] == out['agents'] == out['mcp'] == []
    assert out['errors'] == [] and out['failure'] is None
    assert any('plugin.json' in loss for loss in content_losses(out)), out['log']


def no_content(out: dict) -> bool:
    return out['skills'] == out['commands'] == out['agents'] == out['mcp'] == [] and out['errors'] == []


@pytest.mark.parametrize('field', ['python', 'data'])
def test_a_relative_python_or_data_folder_is_refused_before_the_runner_starts(tmp_path, field):
    # Node runs in tmp_path, so a relative folder would land there.
    relative = {'python': 'python', 'data': 'relative-data'}[field]
    out = run_content(tmp_path, [FIXTURE], bridge={field: relative})
    assert no_content(out)
    if field == 'python':
        assert any('python' in loss and 'absolute' in loss for loss in content_losses(out)), out['log']
    assert not (tmp_path / 'relative-data').exists()
    assert not (tmp_path / 'data' / 'content-options.json').exists()
    assert not [line for line in out['log'] if line['source'] == 'runner']


def test_a_missing_interpreter_gives_no_content_and_a_logged_loss(tmp_path):
    out = run_content(tmp_path, [FIXTURE], bridge={'python': str(tmp_path / 'no-such-python.exe')})
    assert no_content(out) and out['failure'] is None
    assert any('ENOENT' in loss for loss in content_losses(out)), out['log']


def test_a_runner_past_the_timeout_gives_no_content_and_a_logged_loss(tmp_path):
    # No interpreter starts within a millisecond, so the runner is always past this timeout.
    out = run_content(tmp_path, [FIXTURE], bridge={'contentTimeoutMs': 1})
    assert no_content(out) and out['failure'] is None
    assert any('ETIMEDOUT' in loss for loss in content_losses(out)), out['log']


def variable_plugin(folder: Path) -> Path:
    """A plugin whose descriptions and argument hint name both plugin variables."""
    root = helpers.make_plugin(folder, 'vars', {})
    (root / 'skills' / 's').mkdir(parents=True)
    (root / 'skills' / 's' / 'SKILL.md').write_text(
        '---\nname: s\ndescription: runs ${CLAUDE_PLUGIN_ROOT}/x.py\n---\nS\n')
    (root / 'commands').mkdir()
    (root / 'commands' / 'c.md').write_text(
        '---\ndescription: reads ${CLAUDE_PLUGIN_DATA}/c.txt\nargument-hint: "[${CLAUDE_PLUGIN_ROOT}/file]"\n---\nC\n')
    (root / 'agents').mkdir()
    (root / 'agents' / 'a.md').write_text('---\nname: vars-agent\ndescription: lives in ${CLAUDE_PLUGIN_ROOT}\n---\nA\n')
    return root


def test_descriptions_and_the_argument_hint_have_the_plugin_variables_expanded(tmp_path):
    root = variable_plugin(tmp_path / 'roots')
    out = run_content(tmp_path, [root])
    data = slashed(tmp_path / 'data' / 'plugins' / 'vars')
    assert [s['description'] for s in out['skills']] == [f'runs {slashed(root)}/x.py']
    assert {c['description'] for c in out['commands']} == {f'reads {data}/c.txt (arguments: [{slashed(root)}/file])'}
    assert [a['description'] for a in out['agents']] == [f'lives in {slashed(root)}']


def test_the_runner_is_asked_for_the_content_once_for_every_domain(tmp_path):
    out = run_content(tmp_path, [FIXTURE])
    assert len([line for line in out['log'] if line['source'] == 'runner' and line['command'] == 'content']) == 1


# ---- no route that runs a hook entry


def test_content_js_and_content_py_start_no_runner_command_but_content():
    js = CONTENT_JS.read_text(encoding='utf-8')
    assert 'runRunner' not in js and 'onExecute' not in js
    assert re.findall(r'RUNNER\s*,\s*"([a-z-]+)"', js) == ['content']
    # The runner's answer is read whole: its buffer is set, not left at Node's default.
    assert re.search(r'maxBuffer:\s*CONTENT_MAX_BUFFER', js)
    tree = ast.parse(CONTENT_PY.read_text(encoding='utf-8'))
    imported = {alias.name.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {(node.module or '').split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    # The standard library's readers and the data folder's log, nothing that starts a process or runs an entry.
    assert imported == {'__future__', 'json', 're', 'pathlib', 'datafolder'}


def test_in_the_plugin_the_transforms_and_hooks_start_only_the_plan_and_the_content_command(tmp_path):
    root, rows = shell_plugin(tmp_path)
    home = FakeHome(tmp_path / 'home', [root, FIXTURE], rows)
    out = home.run([{'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
                    {'hook': 'shell.create.before', 'event': {'command': 'echo hi', 'env': {}}}], full=True)
    assert [r['thrown'] for r in out['results']] == [False, False]
    assert sorted(line['command'] for line in home.starts()) == ['content', 'plan']
