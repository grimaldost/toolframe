"""The contract event: its fields, the provenance of each, and the shell tool profile."""

from __future__ import annotations

from toolframe import event


def valid_event(**changes) -> dict:
    data = {
        'hook_event_name': 'PreToolUse',
        'session_id': 's-1',
        'cwd': 'C:/Users/me/work',
        'tool_use_id': 't-1',
        'tool_name': 'Bash',
        'tool_input': {'command': 'pip install requests', 'description': 'x'},
        'tool_profile': {'name': 'shell', 'input': {'command': 'pip install requests'}},
        'provenance': {'hook_event_name': 'given', 'session_id': 'given', 'cwd': 'given', 'tool_use_id': 'given',
                       'tool_name': 'given', 'tool_input': 'given', 'tool_profile': 'derived'},
    }
    data.update(changes)
    return data


def test_the_event_takes_claude_codes_names_and_the_provenance_marks():
    assert event.COMMON == ('hook_event_name', 'session_id', 'cwd')
    assert event.PRE_TOOL_USE == ('tool_use_id', 'tool_name', 'tool_input')
    assert event.MARKS == ('given', 'derived', 'unknown')


def test_a_complete_event_has_no_problem():
    assert event.problems(valid_event()) == []


def test_the_shell_profile_has_the_agent_plugins_shape():
    assert event.shell_profile('ls') == {'name': 'shell', 'input': {'command': 'ls'}}


def test_the_command_is_read_from_the_shell_profile_only():
    data = valid_event(tool_input={})
    assert event.shell_command(data) == 'pip install requests'
    assert event.shell_command(valid_event(tool_profile=None)) is None
    assert event.shell_command(valid_event(tool_profile={'name': 'edit', 'input': {}})) is None


def test_an_event_that_is_not_an_object_is_refused():
    assert event.problems(['PreToolUse']) == ['the event is not an object']


def test_every_field_needs_a_provenance_mark():
    data = valid_event()
    del data['provenance']['cwd']
    assert event.problems(data) == ['provenance: no mark for cwd']


def test_a_mark_outside_the_three_is_refused():
    data = valid_event()
    data['provenance']['session_id'] = 'guessed'
    assert event.problems(data) == ["provenance: session_id is marked 'guessed', not given, derived or unknown"]


def test_a_missing_provenance_object_is_refused():
    data = valid_event()
    del data['provenance']
    assert event.problems(data) == ['provenance: an object mapping each field to its mark is required']


def test_a_field_marked_unknown_may_be_empty_and_a_known_one_may_not():
    assert event.problems(valid_event(cwd=None, provenance={**valid_event()['provenance'], 'cwd': 'unknown'})) == []
    assert event.problems(valid_event(cwd=None)) == ['cwd: empty, but marked given']


def test_a_profile_of_the_wrong_shape_is_refused():
    assert event.problems(valid_event(tool_profile={'shell': {'command': 'ls'}})) == [
        'tool_profile: an object with a name and an input object is required']
    assert event.problems(valid_event(tool_profile={'name': 'shell', 'input': {'command': 3}})) == [
        'tool_profile: the shell profile carries exactly one string command']


def test_a_profile_with_a_key_beside_its_name_and_input_is_refused():
    profile = {'name': 'shell', 'input': {'command': 'pip install requests'}, 'shell': {'command': 'ls'}}
    assert event.problems(valid_event(tool_profile=profile)) == [
        "tool_profile: an object with exactly a name and an input is required (also: 'shell')"]
    assert event.problems(valid_event(tool_profile={'name': 'edit', 'input': {}, 'note': 'x'})) == [
        "tool_profile: an object with exactly a name and an input is required (also: 'note')"]


def test_an_event_whose_hook_event_is_unknown_is_refused():
    data = valid_event(hook_event_name=None, provenance={**valid_event()['provenance'], 'hook_event_name': 'unknown'})
    assert event.problems(data) == ['hook_event_name: unknown, but every contract event names its hook event']


def test_a_pre_tool_use_event_whose_tool_is_unknown_is_refused():
    data = valid_event(tool_name=None, provenance={**valid_event()['provenance'], 'tool_name': 'unknown'})
    assert event.problems(data) == ['tool_name: unknown, but every PreToolUse event names its tool']


def test_the_event_name_is_required():
    assert event.problems(valid_event(hook_event_name='')) == ['hook_event_name: empty, but marked given']
