"""The test plugin package of the content probes: its shape, and that it is its own content."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from probes import content

PACKAGE = Path(content.__file__).parent / 'package'


def read(*parts: str) -> str:
    return (PACKAGE.joinpath(*parts)).read_text(encoding='utf-8')


def frontmatter(text: str) -> dict[str, str]:
    found = re.match(r'^---\n(.*?)\n---\n', text, re.DOTALL)
    assert found, 'no frontmatter'
    pairs = (line.split(':', 1) for line in found.group(1).splitlines() if ':' in line)
    return {key.strip(): value.strip() for key, value in pairs}


def test_the_package_names_itself_and_its_entry():
    manifest = json.loads(read('package.json'))
    assert manifest['name'] == 'toolframe-probe-content'
    assert manifest['type'] == 'module'
    assert manifest['main'] == 'index.js'
    assert (PACKAGE / manifest['main']).is_file()


def test_the_entry_is_a_promise_form_plugin_with_an_id_and_a_setup():
    source = read('index.js')
    assert re.search(r'export default \{\s*id: "toolframe-probe-content",\s*async setup\(ctx\)', source)


def test_the_entry_registers_nothing_unless_a_probe_asks_it_to():
    source = read('index.js')
    for name in ('TOOLFRAME_PROBE_OUT', 'TOOLFRAME_PROBE_REGISTER', 'TOOLFRAME_PROBE_PLUGIN_ROOT'):
        assert name in source
    # Each registration sits behind its switch.
    assert re.search(r'REGISTER\.includes\("skills"\)\) \{\s*const path', source)
    assert re.search(r'REGISTER\.includes\("commands"\)\) \{\s*await ctx\.command\.transform', source)
    assert re.search(r'REGISTER\.includes\("agents"\)\) \{\s*// .*\n.*\n?\s*await ctx\.agent\.transform', source)
    assert re.search(r'if \(PLUGIN_ROOT\) \{\s*await ctx\.shell\.hook\("create\.before"', source)


def test_the_entry_reports_what_opencode_lists_during_setup_and_when_a_model_request_is_built():
    source = read('index.js')
    for call in ('ctx.skill.list()', 'ctx.command.list()', 'ctx.agent.list()', 'ctx.plugin.list()'):
        assert call in source
    assert 'await report("setup")' in source
    assert re.search(r'ctx\.session\.hook\("context", async \(\) => \{\s*await report\("context"\)', source)


def test_the_test_skill_carries_a_script_and_a_reference_and_names_the_plugin_folder_variable():
    skill = read('skills', 'probe-skill', 'SKILL.md')
    meta = frontmatter(skill)
    assert meta['name'] == 'probe-skill'
    assert meta['description']
    assert '${CLAUDE_PLUGIN_ROOT}/skills/probe-skill/scripts/probe.py' in skill
    assert 'references/note.md' in skill
    assert (PACKAGE / 'skills' / 'probe-skill' / 'scripts' / 'probe.py').is_file()
    assert (PACKAGE / 'skills' / 'probe-skill' / 'references' / 'note.md').is_file()


def test_the_test_command_has_a_template_that_takes_its_arguments():
    command = read('commands', 'probe-command.md')
    assert frontmatter(command)['description']
    assert '$ARGUMENTS' in command
    assert 'probe-command-template' in command


def test_the_test_agent_is_a_subagent_with_a_prompt_the_probes_can_find():
    agent = read('agents', 'probe-agent.md')
    meta = frontmatter(agent)
    assert meta['mode'] == 'subagent'
    assert meta['description']
    assert 'probe-agent-prompt' in agent


@pytest.mark.parametrize('path', sorted(p for p in PACKAGE.rglob('*') if p.is_file()), ids=lambda p: p.name)
def test_no_file_of_the_package_holds_a_machine_path(path):
    text = path.read_text(encoding='utf-8')
    assert not re.search(r'[/\\](?:home|Users)[/\\]|AppData', text)


def test_the_entry_writes_where_it_was_loaded_from_and_the_options_it_was_given():
    source = read('index.js')
    assert re.search(r'note\("setup", \{[^}]*directory: HERE[^}]*options: ctx\.options', source, re.DOTALL)
