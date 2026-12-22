"""Reading a Claude Code plugin folder for its content (`toolframe/bridge/content.py`): the frontmatter reader, the
kinds of content it reads, and the runner's `content` command that answers them."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.helpers import Bridge
from toolframe.bridge import content

FIXTURE = helpers.REPO / 'tests' / 'fixtures' / 'content_plugin'
CRAFT_PLUGINS = ('engineering-discipline', 'experiment-discipline', 'humblepowers', 'session-workflow')


# ---- the frontmatter reader


def test_a_file_without_frontmatter_is_all_body():
    assert content.split_frontmatter('# Title\n\nText.\n') == ({}, '# Title\n\nText.\n')


def test_plain_quoted_and_typed_scalars():
    data, body = content.split_frontmatter(
        '---\n'
        'name: plain value\n'
        'quoted: "a \\"quoted\\" value: with colon"\n'
        "single: 'it''s single'\n"
        'yes: true\n'
        'no: false\n'
        'count: 3\n'
        'ratio: 0.42\n'
        'nothing: null\n'
        'hint: "[close | close --stale]"\n'
        '---\n'
        'Body line.\n')
    assert data == {'name': 'plain value', 'quoted': 'a "quoted" value: with colon', 'single': "it's single",
                    'yes': True, 'no': False, 'count': 3, 'ratio': 0.42, 'nothing': None,
                    'hint': '[close | close --stale]'}
    assert body == 'Body line.\n'


def test_folded_and_literal_block_scalars():
    data, _ = content.split_frontmatter(
        '---\n'
        'folded: >\n'
        '  first line\n'
        '  second line\n'
        'stripped: >-\n'
        '  one\n'
        '  two\n'
        'literal: |\n'
        '  keep\n'
        '  lines\n'
        'after: x\n'
        '---\n')
    assert data == {'folded': 'first line second line\n', 'stripped': 'one two', 'literal': 'keep\nlines\n',
                    'after': 'x'}


def test_a_plain_scalar_continued_on_indented_lines_is_folded():
    data, _ = content.split_frontmatter('---\ndescription: one\n  two\n  three\nname: n\n---\n')
    assert data == {'description': 'one two three', 'name': 'n'}


def test_lists_and_nested_mappings():
    data, _ = content.split_frontmatter(
        '---\n'
        'tools: [Read, "Grep", Bash]\n'
        'block:\n'
        '  - Edit\n'
        '  - Write\n'
        'metadata:\n'
        '  opencode/autoinvoke: false\n'
        '  owner: me\n'
        '---\n')
    assert data == {'tools': ['Read', 'Grep', 'Bash'], 'block': ['Edit', 'Write'],
                    'metadata': {'opencode/autoinvoke': False, 'owner': 'me'}}


def test_crlf_line_endings_and_comments_are_read():
    data, body = content.split_frontmatter(
        '---\r\nname: x # a comment\r\n# whole line\r\nb: "y # kept"\r\n---\r\nB\r\n')
    assert data == {'name': 'x', 'b': 'y # kept'}
    assert body == 'B\r\n'


def test_an_unclosed_frontmatter_is_all_body():
    assert content.split_frontmatter('---\nname: x\nno end\n') == ({}, '---\nname: x\nno end\n')


# ---- one plugin folder


def test_the_fixture_plugin_is_read_whole():
    plugin = content.read_plugin(FIXTURE)
    assert plugin['name'] == 'content-fixture' and plugin['version'] == '0.1.0'
    assert plugin['root'] == str(FIXTURE)
    skills = {s['skill']: s for s in plugin['skills']}
    assert sorted(skills) == ['fixture-manual', 'fixture-skill']
    assert skills['fixture-manual']['disable_model_invocation'] is True
    assert skills['fixture-skill']['disable_model_invocation'] is False
    assert skills['fixture-skill']['path'] == str(FIXTURE / 'skills' / 'fixture-skill' / 'SKILL.md')
    assert skills['fixture-skill']['description'].startswith("The fixture plugin's ordinary skill.")
    # The body is kept as written: the variables are expanded where it is registered.
    assert '${CLAUDE_PLUGIN_ROOT}/skills/fixture-skill/scripts/show.py' in skills['fixture-skill']['body']
    commands = {c['command']: c for c in plugin['commands']}
    assert sorted(commands) == ['plain', 'probe']
    assert commands['probe']['argument_hint'] == '<first> [rest]'
    assert commands['probe']['body'].lstrip('\n').startswith('FIXTURE-COMMAND all=<<$ARGUMENTS>>')
    (agent,) = plugin['agents']
    assert agent['name'] == 'fixture-reviewer'
    assert agent['tools'] == ['Read', 'Grep', 'Bash', 'NotebookEdit']
    assert agent['model'] == 'sonnet' and agent['effort'] == 'high' and agent['temperature'] == 0.42
    assert agent['body'].lstrip('\n').startswith('FIXTURE-REVIEWER-MARKER')
    servers = {s['name']: s for s in plugin['mcp_servers']}
    assert servers['fixture-file']['source'] == '.mcp.json'
    assert servers['fixture-inline']['source'] == '.claude-plugin/plugin.json'
    assert servers['fixture-inline']['config']['args'][-3:] == ['${CLAUDE_PLUGIN_ROOT}/mcp/server.py', '--tool',
                                                               'inline_echo']
    styles = {s['name']: s for s in plugin['output_styles']}
    assert styles['fixture-style']['keep_coding_instructions'] is True
    assert styles['replacing-style']['keep_coding_instructions'] is False
    assert styles['fixture-style']['body'].strip() == 'FIXTURE-STYLE-MARKER Answer in short paragraphs.'
    assert plugin['problems'] == []


def test_a_plugin_with_no_hooks_file_is_read_for_content(tmp_path):
    root = tmp_path / 'only-skills'
    (root / '.claude-plugin').mkdir(parents=True)
    (root / '.claude-plugin' / 'plugin.json').write_text('{"name": "only-skills", "version": "1.0.0"}')
    (root / 'skills' / 'one').mkdir(parents=True)
    (root / 'skills' / 'one' / 'SKILL.md').write_text('---\nname: one\ndescription: d\n---\nBody\n')
    plugin = content.read_plugin(root)
    assert [s['skill'] for s in plugin['skills']] == ['one']
    assert plugin['commands'] == plugin['agents'] == plugin['mcp_servers'] == plugin['output_styles'] == []


def test_a_command_without_a_description_takes_its_first_body_line(tmp_path):
    root = helpers.make_plugin(tmp_path, 'cmds', {})
    (root / 'commands').mkdir()
    (root / 'commands' / 'bare.md').write_text('\n# Do the thing\n\nMore.\n')
    (root / 'commands' / 'group').mkdir()
    (root / 'commands' / 'group' / 'nested.md').write_text('---\ndescription: nested one\n---\nN\n')
    commands = {c['command']: c for c in content.read_plugin(root)['commands']}
    assert commands['bare']['description'] == 'Do the thing'
    assert commands['group:nested']['description'] == 'nested one'


def test_mcp_servers_named_by_a_path_or_a_list_in_the_manifest(tmp_path):
    root = helpers.make_plugin(tmp_path, 'mcps', {})
    manifest = root / '.claude-plugin' / 'plugin.json'
    data = json.loads(manifest.read_text())
    data['mcpServers'] = ['./servers.json', {'inline': {'command': 'x', 'args': []}}]
    manifest.write_text(json.dumps(data))
    (root / 'servers.json').write_text(json.dumps({'mcpServers': {'from-path': {'command': 'y'}}}))
    names = sorted(s['name'] for s in content.read_plugin(root)['mcp_servers'])
    assert names == ['from-path', 'inline']


def test_a_top_level_server_map_in_mcp_json_is_read(tmp_path):
    root = helpers.make_plugin(tmp_path, 'flat', {})
    (root / '.mcp.json').write_text(json.dumps({'flat-server': {'command': 'z', 'args': ['a']}}))
    assert [s['name'] for s in content.read_plugin(root)['mcp_servers']] == ['flat-server']


def test_an_unreadable_file_is_a_problem_and_the_rest_is_read(tmp_path):
    root = helpers.make_plugin(tmp_path, 'broken', {})
    (root / '.mcp.json').write_text('{not json')
    (root / 'skills' / 'ok').mkdir(parents=True)
    (root / 'skills' / 'ok' / 'SKILL.md').write_text('---\nname: ok\ndescription: d\n---\nB\n')
    plugin = content.read_plugin(root)
    assert [s['skill'] for s in plugin['skills']] == ['ok']
    assert len(plugin['problems']) == 1 and '.mcp.json' in plugin['problems'][0]


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'),
                    reason='TOOLFRAME_CRAFT_COLLECTION is unset: the four plugins are read from that tree')
def test_the_four_craft_plugins_give_every_skill_the_command_and_the_style():
    craft = Path(os.environ['TOOLFRAME_CRAFT_COLLECTION'])
    listed = subprocess.run(['git', '-C', str(craft), 'ls-files', 'plugins/*/skills/*/SKILL.md'],
                            capture_output=True, text=True, check=True).stdout.split()
    plugins = [content.read_plugin(craft / 'plugins' / name) for name in CRAFT_PLUGINS]
    read = sorted(f'plugins/{p["name"]}/skills/{s["skill"]}/SKILL.md' for p in plugins for s in p['skills'])
    assert read == sorted(listed)
    for plugin in plugins:
        assert plugin['problems'] == [], plugin['problems']
        for skill in plugin['skills']:
            assert skill['name'] == skill['skill'] and skill['description'], skill['path']
    hidden = sorted(s['skill'] for p in plugins for s in p['skills'] if s['disable_model_invocation'])
    assert hidden == ['consolidate-knowledge', 'evaluate-skill', 'feedback-triage', 'refresh-models',
                      'refresh-stack']
    session = plugins[CRAFT_PLUGINS.index('session-workflow')]
    assert [c['command'] for c in session['commands']] == ['anchor']
    assert session['commands'][0]['argument_hint'] == '[close | close --stale]'
    assert [(s['name'], s['keep_coding_instructions']) for s in session['output_styles']] == [('step-digest', True)]


# ---- the runner's content command


def test_the_runner_content_command_answers_every_root_and_logs_one_line(tmp_path):
    bridge = Bridge(tmp_path / 'b', [FIXTURE, helpers.make_plugin(tmp_path / 'roots', 'hooked', {})])
    answer = bridge.run('content', envelope_data={})[0]
    assert answer['ok'] is True
    assert [p['name'] for p in answer['plugins']] == ['content-fixture', 'hooked']
    assert answer['plugins'][0]['data'] == str(bridge.data / 'plugins' / 'content-fixture')
    # The content's line goes to its own log, so the bridge's log holds the hook calls alone.
    assert [line for line in bridge.log() if line['command'] == 'content'] == []
    (line,) = [json.loads(text) for text in (bridge.data / 'content-log.jsonl').read_text(encoding='utf-8')
               .splitlines()]
    assert line['source'] == 'runner' and line['command'] == 'content'
    assert line['content'] == [{'plugin': 'content-fixture', 'skills': 2, 'commands': 2, 'agents': 1,
                                'mcp_servers': 2, 'output_styles': 2, 'problems': 0},
                               {'plugin': 'hooked', 'skills': 0, 'commands': 0, 'agents': 0, 'mcp_servers': 0,
                                'output_styles': 0, 'problems': 0}]


def test_a_root_whose_manifest_cannot_be_read_fails_the_content_answer(tmp_path):
    missing = tmp_path / 'nothing-here'
    bridge = Bridge(tmp_path / 'b', [missing])
    answer = bridge.run('content', envelope_data={})[0]
    assert answer['ok'] is False and 'plugin.json' in answer['error']
    assert answer['plugins'] == []
