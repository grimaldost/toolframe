"""The written working form for skills, commands, agents and resources in opencode."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOC = REPO / 'docs' / 'opencode-content.md'


def text() -> str:
    return DOC.read_text(encoding='utf-8')


def section(title: str) -> str:
    found = re.search(rf'^## {re.escape(title)}\n(.*?)(?=^## |\Z)', text(), re.MULTILINE | re.DOTALL)
    assert found, f'no heading "{title}"'
    return found.group(1)


def test_the_document_has_a_heading_for_each_of_skills_commands_agents_and_resources():
    for title in ('Skills', 'Commands', 'Agents', 'Resources'):
        assert section(title).strip()


def test_the_document_carries_no_path_of_this_machine():
    body = text()
    assert not re.search(r'(?<![A-Za-z])[A-Za-z]:[\\/]|[/\\](?:home|Users)[/\\]|AppData', body)


def foreign_skill_folders(body: str) -> set[str]:
    """The folders named after `skills/` that are neither the test skill nor a `<placeholder>`."""
    folders = set(re.findall(r'skills/([^\s/`]+)', body))
    return {f for f in folders if f != 'probe-skill' and not re.fullmatch(r'<[a-z]+>', f)}


def test_the_allow_list_of_skill_folders_lets_the_test_skill_and_placeholders_through_and_stops_any_other():
    assert foreign_skill_folders('`skills/probe-skill/x`, `${ROOT}/skills/<sibling>/y`, `skills/` alone') == set()
    assert foreign_skill_folders('see skills/some-real-skill/SKILL.md') == {'some-real-skill'}


def test_the_document_names_no_skill_folder_but_the_test_packages_own_and_placeholders():
    """An allow-list, so no skill of the owner's can appear in the working form."""
    assert re.search(r'skills/<[a-z]+>', text())
    assert foreign_skill_folders(text()) == set()


def test_the_skills_section_names_every_way_a_skill_reaches_opencode_and_what_wins_on_a_clash():
    body = section('Skills')
    for way in ('`skills` entry', 'config directory', '.claude/skills', 'registers'):
        assert way in body, way
    assert 'one entry per' in body
    assert 'package folder' in body


def test_the_commands_and_agents_sections_say_which_folders_are_read():
    commands, agents = section('Commands'), section('Agents')
    assert '.opencode/commands' in commands and '.claude/commands' in commands
    assert '.opencode/agents' in agents and '.claude/agents' in agents
    assert '$ARGUMENTS' in commands
    assert 'mode: subagent' in agents


def test_the_resources_section_says_what_becomes_of_the_plugin_folder_variable():
    body = section('Resources')
    assert '${CLAUDE_PLUGIN_ROOT}' in body
    assert 'Base directory' in body
    assert 'create.before' in body


def test_the_skills_section_says_what_was_measured_for_the_claude_root_and_for_two_routes():
    body = section('Skills')
    assert 'home folder' in body
    assert 'project-level' in body and 'not recorded' in body
    assert 'four conditions' in body
    assert 'two routes that are not' in body


def test_the_commands_section_says_the_leading_slash_form_was_not_recorded():
    body = section('Commands')
    assert 'leading `/name`' in body
    assert 'not recorded' in body
    assert 'does not resolve' not in body


def test_the_resources_section_limits_the_variable_to_the_shell_tool_of_the_main_agent():
    body = section('Resources')
    assert "main agent's `shell` tool" in body
    assert 'reached every shell command' not in body
    assert 'not recorded' in body


def test_the_updates_section_words_the_branch_update_by_what_the_installed_folder_held():
    body = section('Updates')
    assert 'installed folder' in body
    assert 'new commit' in body
    assert 'plugin update` installs it' not in body
