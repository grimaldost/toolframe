"""A plugin's agent whose tool list has no write tool is offered none in a launched session.

The adapter denies such an agent everything and then allows its listed tools. opencode 2.2.5 adds the configuration's
`permissions` after the adapter's rules, then the rules of the configuration's own entry for that agent
(`agents.<name>.permissions`), and offers a tool unless the last rule for its action denies `*` (read in its binary;
the first step agrees with what a launched session was measured to offer). The session's temporary folder is allowed
to `edit`, so that one rule gives the agent back `edit` and `write`.
"""

from __future__ import annotations

import pytest

from tests.bridge.helpers import python
from tests.bridge.test_content_plugin import run_content
from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher import render

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

PROFILES = ('test', 'real')


def planned(tmp_path, profile: str, tools: str | None):
    """A start with an agent `reviewer` of the plugin alpha, whose tool list is `tools` (none when it is None), and the
    agent's rules in the order opencode reads them."""
    s = Scratch(tmp_path)
    folder = s.roots[0] / 'agents'
    folder.mkdir()
    listed = '' if tools is None else f'tools: {tools}\n'
    (folder / 'reviewer.md').write_text(f'---\nname: reviewer\ndescription: reads a change\n{listed}---\n'
                                        'Read the change.\n', encoding='utf-8')
    if profile == 'test':
        found = s.plan(s.test_policy())
    else:
        found = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')
    # The scratch policy's interpreter is a name only; the adapter's reader runs under a real one.
    options = {**found.config['plugins'][0]['options'], 'python': python()}
    (agent,) = run_content(tmp_path / 'content', s.roots, options=options, domains=['agent'])['agents']
    assert agent['id'] == 'reviewer'
    own = (found.config.get('agents') or {}).get('reviewer') or {}
    return s, found, [*agent['permissions'], *found.config['permissions'], *own.get('permissions', [])]


def offered(rules: list[dict], action: str) -> bool:
    last = next((rule for rule in reversed(rules) if render.wildcard_match(action, rule['action'])), None)
    return not (last is not None and last['resource'] == '*' and last['effect'] == 'deny')


@pytest.mark.parametrize('profile', PROFILES)
def test_an_agent_with_no_write_tool_is_offered_none(tmp_path, profile):
    _, found, rules = planned(tmp_path, profile, 'Read, Grep, Glob')
    assert not offered(rules, 'edit')
    assert render.decide(rules, 'edit', render.posix(found.home.tmp / 'notes.md')) == 'deny'
    for tool in ('read', 'grep', 'glob'):
        assert offered(rules, tool), tool


def test_an_agent_with_an_empty_tool_list_is_offered_no_write_tool(tmp_path):
    _, _, rules = planned(tmp_path, 'test', '[]')
    assert not offered(rules, 'edit')


@pytest.mark.parametrize('profile', PROFILES)
def test_the_configuration_s_entry_for_an_agent_never_makes_a_primary_agent(tmp_path, profile):
    # opencode creates an agent its configuration names when no plugin registered it, as a primary agent unless the
    # entry gives its mode (read in its binary): should the adapter register no content, the entry stays a subagent's.
    _, found, _ = planned(tmp_path, profile, 'Read, Grep, Glob')
    assert found.config['agents']['reviewer'].get('mode') == 'subagent'
    assert all(entry.get('mode') == 'subagent' for entry in found.config['agents'].values())


def test_the_agent_s_own_rules_do_not_open_what_the_session_is_denied(tmp_path):
    s, found, rules = planned(tmp_path, 'real', 'Read, Grep, Glob')
    for path in (s.profile / '.ssh' / 'id_ed25519', s.profile / '.claude' / 'settings.json',
                 s.tmp / 'documents' / 'notes.md', found.home.db):
        assert render.decide(rules, 'read', render.posix(path)) == 'deny', path


@pytest.mark.parametrize('profile, tools', [*((profile, 'Read, Write, Edit') for profile in PROFILES),
                                            ('test', 'Read, Edit'), ('test', 'Read, Write'), ('test', None)])
def test_an_agent_with_a_write_tool_or_no_list_keeps_the_session_s_write_rules(tmp_path, profile, tools):
    _, found, rules = planned(tmp_path, profile, tools)
    assert offered(rules, 'edit')
    assert render.decide(rules, 'edit', render.posix(found.home.tmp / 'notes.md')) == 'allow'
    assert render.decide(rules, 'edit', render.posix(found.home.config)) == 'deny'
