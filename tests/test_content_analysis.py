"""Reading what an opencode session showed: its model requests, the listings the test entry wrote, the output of the
plugin commands, and the facts about the craft-collection skill folders."""

from __future__ import annotations

import json
from pathlib import Path

from probes.content import analysis

SYSTEM = (
    'You are an agent.\n<available_skills>\n'
    '  <skill>\n    <id>alpha</id>\n    <name>alpha</name>\n    <description>one</description>\n  </skill>\n'
    '  <skill>\n    <id>probe-skill</id>\n    <name>probe-skill</name>\n    <description>two</description>\n  </skill>\n'
    '</available_skills>\nMore text.'
)
SUBAGENT_DESCRIPTION = (
    'Spawns an agent in a child session.\n\nAvailable subagents:\n'
    '- explore: Fast agent for exploring "code" bases.\n'
    '- general: General-purpose agent.\n'
    '- probe-agent: Test agent of the probes.'
)


def request(conversation: str, *, system: str = SYSTEM, tools: list | None = None) -> dict:
    token = f'[toolframe-conv:{conversation}]'
    tools = [{'type': 'function', 'function': {'name': 'skill'}}] if tools is None else tools
    body = {
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': f'{token} go'}],
        'tools': tools,
    }
    return {'kind': 'POST', 'path': '/v1/chat/completions', 'body': body}


# ---- what the model was offered


def test_the_skill_ids_of_a_system_prompt_come_in_order_with_duplicates_kept():
    assert analysis.skill_ids_in_prompt(SYSTEM) == ['alpha', 'probe-skill']
    twice = SYSTEM.replace('</available_skills>', '  <skill>\n    <id>alpha</id>\n  </skill>\n</available_skills>')
    assert analysis.skill_ids_in_prompt(twice) == ['alpha', 'probe-skill', 'alpha']
    assert analysis.skill_ids_in_prompt('no block here') == []


def test_the_offered_skills_are_read_from_the_first_request_of_the_conversation_that_offers_tools():
    aux = {'kind': 'POST', 'path': '/v1/chat/completions', 'body': {'messages': [{'role': 'system', 'content': 'x'}]}}
    other = request('sub', system=SYSTEM.replace('alpha', 'beta'))
    log = [aux, other, request('main')]
    assert analysis.offered_skill_ids(log, 'main') == ['alpha', 'probe-skill']
    assert analysis.offered_skill_ids(log, 'sub') == ['beta', 'probe-skill']
    assert analysis.offered_skill_ids(log, 'absent') == []
    assert analysis.offered_skill_ids([], 'main') == []


def test_the_offered_subagents_are_the_names_the_subagent_tool_description_lists():
    tools = [{'type': 'function', 'function': {'name': 'subagent', 'description': SUBAGENT_DESCRIPTION}}]
    log = [request('main', tools=tools)]
    assert analysis.offered_subagents(log, 'main') == ['explore', 'general', 'probe-agent']
    assert analysis.offered_subagents([request('main')], 'main') == []


def test_a_model_request_holds_a_text_when_any_message_carries_it():
    log = [request('main'), {'kind': 'GET', 'path': '/x'}]
    assert analysis.log_holds(log, 'main', 'probe-skill')
    assert not analysis.log_holds(log, 'main', 'probe-agent-prompt')
    assert not analysis.log_holds(log, 'other', 'probe-skill')


def test_a_system_prompt_holds_the_text_of_an_agent():
    log = [request('main', system='You are probe-agent-prompt.')]
    assert analysis.system_holds(log, 'main', 'probe-agent-prompt')
    assert not analysis.system_holds([request('main')], 'main', 'probe-agent-prompt')


def test_any_system_prompt_of_the_conversation_may_hold_a_text():
    plain = request('main')
    agent = request('main', system='You are probe-agent-prompt.')
    assert analysis.any_system_holds([plain, agent], 'main', 'probe-agent-prompt')
    assert not analysis.any_system_holds([plain], 'main', 'probe-agent-prompt')
    assert not analysis.any_system_holds([agent], 'other', 'probe-agent-prompt')


# ---- what the entry listed


def write_listing(folder: Path, when: str, **kinds) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'listing-{when}.json').write_text(json.dumps({'when': when, **kinds}), encoding='utf-8')


def test_a_listing_is_read_from_the_folder_the_entry_wrote_and_is_none_when_absent(tmp_path):
    assert analysis.read_listing(tmp_path / 'none', 'context') is None
    write_listing(tmp_path / 'r', 'context', skills=[{'id': 'a'}])
    assert analysis.read_listing(tmp_path / 'r', 'context')['skills'] == [{'id': 'a'}]
    assert analysis.read_listing(tmp_path / 'r', 'setup') is None


def test_entries_of_a_listing_match_a_skill_or_an_agent_by_id_and_a_command_by_name():
    listing = {
        'skills': [{'id': 'probe-skill', 'path': 'C:\\x\\a'}, {'id': 'probe-skill', 'path': 'C:\\y\\b'}, {'id': 'o'}],
        'commands': [{'name': 'probe-command'}],
        'agents': [{'id': 'probe-agent', 'mode': 'subagent'}],
        'plugins': {'error': 'boom'},
    }
    assert [e['path'] for e in analysis.entries(listing, 'skills', 'probe-skill')] == ['C:\\x\\a', 'C:\\y\\b']
    assert len(analysis.entries(listing, 'commands', 'probe-command')) == 1
    assert len(analysis.entries(listing, 'agents', 'probe-agent')) == 1
    assert analysis.entries(listing, 'plugins', 'x') == []
    assert analysis.entries(listing, 'skills', 'absent') == []
    assert analysis.entries(None, 'skills', 'probe-skill') == []


def test_paths_compare_with_forward_slashes_and_without_regard_to_case():
    assert analysis.norm_path('C:\\Users\\me\\.claude\\skills') == 'C:/Users/me/.claude/skills'
    assert analysis.norm_path('\\\\?\\C:\\a\\b') == 'C:/a/b'
    assert analysis.under('c:\\USERS\\me\\.claude\\skills\\x\\SKILL.md', 'C:/Users/me/.claude/skills')
    assert not analysis.under('C:/Users/me/.claude/skillsx/y', 'C:/Users/me/.claude/skills')
    assert not analysis.under('C:/Users/user/.claude/skills/x', 'C:/Users/me/.claude/skills')


def test_the_real_skills_that_reached_a_session_are_those_listed_from_the_real_roots():
    listing = {
        'skills': [
            {'id': 'opencode', 'path': '/builtin/opencode.md'},
            {'id': 'real-b', 'path': 'C:\\Users\\me\\.claude\\skills\\synced\\x\\real-b\\SKILL.md'},
            {'id': 'real-a', 'path': 'C:\\Users\\me\\.claude\\skills\\real-a\\SKILL.md'},
            {'id': 'probe-skill', 'path': 'C:/probe/h/p/.claude/skills/probe-skill/SKILL.md'},
        ]
    }
    roots = ['C:/Users/me/.claude/skills', 'C:/Users/me/.config/opencode/skills']
    assert analysis.leaked_real_skills(listing, roots) == ['real-a', 'real-b']
    assert analysis.leaked_real_skills(None, roots) == []


def test_the_loads_of_a_skill_count_its_entries_in_the_listing_and_in_the_prompt():
    listing = {'skills': [{'id': 'probe-skill', 'path': 'C:/x/.claude/skills/probe-skill/SKILL.md'}]}
    once = analysis.count_loads(listing, ['alpha', 'probe-skill'], 'probe-skill')
    assert once == {'listing': 1, 'prompt': 1, 'twice': False, 'paths': ['C:/x/.claude/skills/probe-skill/SKILL.md']}
    both = analysis.count_loads(
        {'skills': [{'id': 'probe-skill', 'path': 'a'}, {'id': 'probe-skill', 'path': 'b'}]}, ['probe-skill'], 'probe-skill'
    )
    assert both['twice'] and both['listing'] == 2
    in_prompt = analysis.count_loads(listing, ['probe-skill', 'probe-skill'], 'probe-skill')
    assert in_prompt['twice'] and in_prompt['prompt'] == 2


def test_what_a_package_gets_listed_by_is_read_from_the_conditions_that_listed_it():
    conditions = {
        'package-only': {'skills': False, 'commands': False, 'agents': False},
        'skills-config': {'skills': True, 'commands': False, 'agents': False},
        'entry-registers': {'skills': True, 'commands': True, 'agents': True},
        'config-directory': {'skills': True, 'commands': True, 'agents': True},
    }
    got = analysis.listed_by(conditions)
    assert got['skills'] == ['skills-config', 'entry-registers', 'config-directory']
    assert got['commands'] == ['entry-registers', 'config-directory']
    assert got['agents'] == ['entry-registers', 'config-directory']
    assert analysis.lists_by_itself(conditions) == {'skills': False, 'commands': False, 'agents': False}
    conditions['package-only']['skills'] = True
    assert analysis.lists_by_itself(conditions)['skills'] is True


def test_the_skill_list_kept_as_evidence_names_each_skill_with_a_path_in_forward_slashes():
    listing = {
        'skills': [
            {'id': 'opencode', 'name': 'OpenCode', 'path': '/builtin/opencode.md', 'description': 'long', 'content_length': 9},
            {'id': 'probe-skill', 'name': 'probe-skill', 'path': r'C:\h\profile\.claude\skills\probe-skill\SKILL.md'},
        ],
        'commands': [{'name': 'x'}],
    }
    assert analysis.skill_list(listing, 'claude-root-only') == {
        'condition': 'claude-root-only',
        'skills': [
            {'id': 'opencode', 'name': 'OpenCode', 'path': '/builtin/opencode.md'},
            {'id': 'probe-skill', 'name': 'probe-skill', 'path': 'C:/h/profile/.claude/skills/probe-skill/SKILL.md'},
        ],
    }
    assert analysis.skill_list(None, 'x') == {'condition': 'x', 'skills': []}


# ---- the skill tool's result


SKILL_RESULT = (
    '<skill_content name="probe-skill">\n# Skill: probe-skill\n\n# Probe skill\n\n'
    'Run `${CLAUDE_PLUGIN_ROOT}/skills/probe-skill/scripts/probe.py` and `${CLAUDE_PLUGIN_ROOT}/x`.\n\n'
    'Base directory for this skill: C:\\base\\skills\\probe-skill\n'
    'Relative paths in this skill (e.g., scripts/, reference/) are relative to this base directory.\n'
    'Note: file list is sampled.\n\n<skill_files>\n'
    '<file>C:\\base\\skills\\probe-skill\\references\\note.md</file>\n'
    '<file>C:\\base\\skills\\probe-skill\\scripts\\probe.py</file>\n</skill_files>\n</skill_content>'
)


def test_a_loaded_skill_result_gives_its_base_directory_its_files_and_the_variables_left_unexpanded():
    got = analysis.parse_skill_result(SKILL_RESULT)
    assert got['loaded'] is True
    assert got['name'] == 'probe-skill'
    assert got['base_directory'] == 'C:\\base\\skills\\probe-skill'
    assert got['relative_paths_note'] is True
    assert got['files'] == ['C:\\base\\skills\\probe-skill\\references\\note.md', 'C:\\base\\skills\\probe-skill\\scripts\\probe.py']
    assert got['plugin_folder_variable'] == 2


def test_a_failed_skill_load_carries_the_error_message():
    error = '{"error":{"type":"tool.execution","message":"Unable to load skill nonexistent"},"content":[]}'
    got = analysis.parse_skill_result(error)
    assert got == {'loaded': False, 'error': 'Unable to load skill nonexistent'}
    assert analysis.parse_skill_result('plain text')['loaded'] is False


# ---- the plugin commands' output


LIST_OUTPUT = (
    'ID                       VERSION  SOURCE\n'
    'toolframe-probe-content  b9842d1  git+file:///C:/p/bare.git#b9842d1::path:content-package\n'
)
CHECK_OUTPUT = 'Server\n  toolframe-probe-content b9842d1 (update available)\n'


def test_the_rows_of_plugin_list_are_id_version_and_source():
    rows = analysis.parse_plugin_list(LIST_OUTPUT)
    assert rows == [
        {'id': 'toolframe-probe-content', 'version': 'b9842d1',
         'source': 'git+file:///C:/p/bare.git#b9842d1::path:content-package'}
    ]
    assert analysis.parse_plugin_list('No plugins found\n') == []


def test_the_rows_of_plugin_check_are_id_version_and_state():
    assert analysis.parse_plugin_check(CHECK_OUTPUT) == [
        {'id': 'toolframe-probe-content', 'version': 'b9842d1', 'state': 'update available'}
    ]
    assert analysis.parse_plugin_check('Server\n  p 1.0.0 (current)\n')[0]['state'] == 'current'
    assert analysis.parse_plugin_check('No package plugins found\n') == []


# ---- the Git specifier


def test_a_git_specifier_holds_the_file_url_the_pin_and_the_subfolder():
    spec = analysis.git_specifier('C:\\p\\bare.git', 'a' * 40, 'content-package')
    assert spec == f'git+file:///C:/p/bare.git#{"a" * 40}::path:content-package'
    assert analysis.git_specifier('/srv/bare.git', 'b' * 40, 'pkg') == f'git+file:///srv/bare.git#{"b" * 40}::path:pkg'
    assert analysis.git_specifier('C:/p/bare.git', 'main', 'pkg') == 'git+file:///C:/p/bare.git#main::path:pkg'


def test_a_specifier_is_checked_for_its_file_url_its_subfolder_and_its_commit_pin():
    good = analysis.git_specifier('C:/p/bare.git', 'c' * 40, 'pkg')
    assert analysis.specifier_problems(good) == []
    assert analysis.specifier_problems(good.replace('file:///', 'https://')) == ['no file:// URL']
    assert analysis.specifier_problems(good.replace('::path:pkg', '')) == ['no ::path: subfolder']
    assert analysis.specifier_problems(analysis.git_specifier('C:/p/b.git', 'main', 'pkg')) == ['no commit pin']
    assert analysis.specifier_problems(good.replace('#', '@')) == []


# ---- the craft-collection skill folders and the plugin folder variable


def make_plugin(root: Path, plugin: str, skills: dict[str, dict[str, str]]) -> None:
    for skill, files in skills.items():
        for name, text in files.items():
            path = root / 'plugins' / plugin / 'skills' / skill / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')


def test_the_skill_folders_that_use_the_variable_are_those_with_a_file_that_names_it(tmp_path):
    make_plugin(tmp_path, 'p1', {
        'uses-in-skill': {'SKILL.md': 'run ${CLAUDE_PLUGIN_ROOT}/skills/uses-in-skill/s.py'},
        'uses-in-script': {'SKILL.md': 'plain', 'scripts/a.py': "os.environ['CLAUDE_PLUGIN_ROOT']"},
        'data-only': {'SKILL.md': 'reads CLAUDE_PLUGIN_DATA only'},
        'none': {'SKILL.md': 'nothing'},
    })
    make_plugin(tmp_path, 'p2', {'uses-in-reference': {'SKILL.md': 'x', 'references/r.md': '${CLAUDE_PLUGIN_ROOT}'}})
    (tmp_path / 'plugins' / 'p2' / 'skills' / 'uses-in-reference' / '__pycache__').mkdir()
    (tmp_path / 'plugins' / 'p2' / 'skills' / 'uses-in-reference' / '__pycache__' / 'x.pyc').write_bytes(b'\x00CLAUDE_PLUGIN_ROOT')
    assert analysis.skill_folders(tmp_path) == [
        'plugins/p1/skills/uses-in-script',
        'plugins/p1/skills/uses-in-skill',
        'plugins/p2/skills/uses-in-reference',
    ]


def test_the_variable_paths_of_a_text_are_distinct_and_in_order_without_trailing_punctuation():
    text = (
        'Run `${CLAUDE_PLUGIN_ROOT}/skills/a/scripts/x.py` --json, then "${CLAUDE_PLUGIN_ROOT}/skills/b/" and '
        '${CLAUDE_PLUGIN_ROOT}/skills/a/scripts/x.py again (see ${CLAUDE_PLUGIN_ROOT}/skills/c/m.toml).'
    )
    assert analysis.variable_paths(text) == [
        '${CLAUDE_PLUGIN_ROOT}/skills/a/scripts/x.py',
        '${CLAUDE_PLUGIN_ROOT}/skills/b/',
        '${CLAUDE_PLUGIN_ROOT}/skills/c/m.toml',
    ]
    assert analysis.variable_paths('${CLAUDE_PLUGIN_ROOT} alone') == []


def test_a_variable_path_reaches_a_file_by_the_plugin_root_and_by_the_skills_own_folder(tmp_path):
    root = tmp_path / 'root'
    (root / 'skills' / 'mine' / 'scripts').mkdir(parents=True)
    (root / 'skills' / 'mine' / 'scripts' / 's.py').write_text('x', encoding='utf-8')
    (root / 'skills' / 'sibling').mkdir()
    own = analysis.reach('${CLAUDE_PLUGIN_ROOT}/skills/mine/scripts/s.py', root, 'mine')
    assert own == {'path': '${CLAUDE_PLUGIN_ROOT}/skills/mine/scripts/s.py', 'by_plugin_root': True,
                   'in_own_folder': True, 'skill_relative': 'scripts/s.py', 'by_skill_folder': True}
    sibling = analysis.reach('${CLAUDE_PLUGIN_ROOT}/skills/sibling/', root, 'mine')
    assert sibling['by_plugin_root'] is True and sibling['in_own_folder'] is False
    assert sibling['skill_relative'] is None and sibling['by_skill_folder'] is False
    missing = analysis.reach('${CLAUDE_PLUGIN_ROOT}/skills/mine/scripts/none.py', root, 'mine')
    assert missing['by_plugin_root'] is False and missing['by_skill_folder'] is False
    elsewhere = analysis.reach('${CLAUDE_PLUGIN_ROOT}/hooks/h.py', root, 'mine')
    assert elsewhere['in_own_folder'] is False and elsewhere['skill_relative'] is None


def test_skill_names_that_two_plugins_share_are_reported_as_collisions(tmp_path):
    for plugin, names in (('a', ['x', 'y']), ('b', ['y', 'z']), ('c', ['y'])):
        for name in names:
            (tmp_path / plugin / 'skills' / name).mkdir(parents=True)
            (tmp_path / plugin / 'skills' / name / 'SKILL.md').write_text('x', encoding='utf-8')
    dirs = [tmp_path / p / 'skills' for p in 'abc']
    assert analysis.name_collisions(dirs) == {'y': [str(dirs[0]), str(dirs[1]), str(dirs[2])]}
    assert analysis.name_collisions(dirs[:1]) == {}



def test_the_pinned_clone_has_eight_skill_folders_that_use_the_plugin_folder_variable():
    import os

    root = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not root:
        import pytest

        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset')
    found = analysis.skill_folders(root)
    assert len(found) == 8
    assert all(folder.startswith('plugins/') and '/skills/' in folder for folder in found)


def test_the_installed_copies_of_a_package_are_its_folders_in_the_cache_and_whether_each_holds_a_file(tmp_path):
    cache = tmp_path / 'cache' / 'npm' / 'git-bare-abc'
    first = cache / '100' / 'node_modules' / 'the-package'
    second = cache / '200' / 'node_modules' / 'the-package'
    other = cache / '200' / 'node_modules' / 'another-package'
    for folder in (first, second, other):
        folder.mkdir(parents=True)
        (folder / 'package.json').write_text('{}', encoding='utf-8')
    (second / 'second.txt').write_text('second commit\n', encoding='utf-8')
    (other / 'second.txt').write_text('not the package\n', encoding='utf-8')
    found = analysis.installed_copies(tmp_path, 'the-package', 'second.txt')
    assert found == [
        {'folder': first.as_posix(), 'holds': False},
        {'folder': second.as_posix(), 'holds': True},
    ]
    assert analysis.installed_copies(tmp_path, 'absent-package', 'second.txt') == []
    assert analysis.installed_copies(tmp_path / 'no-such-folder', 'the-package', 'second.txt') == []
