"""What the replay reads as delivered, against what the adapter really hands opencode: the instruction keys and the
messages the plugin's routes use, and one short sequence of calls per hook of the session events, run directly and
through the committed plugin under Node with the published scripts of the craft-collection tree."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from probes import guard_cells
from tests.bridge.helpers import REPO
from toolframe.bridge.parity import classes, convert, engine, reading

BRIDGE = REPO / 'toolframe' / 'bridge'
SESSION = 'ses_delivery'


def key(entry: str, source: str) -> str:
    return guard_cells.instruction_key(entry, source)


def capture(**parts) -> dict:
    return {'prompts': [], 'instructions': [], 'synthetic': [], 'system': [], 'sent': [], **parts}


def put(entry: str, source: str, value: str) -> dict:
    return {'sessionID': SESSION, 'key': key(entry, source), 'value': value}


@pytest.mark.parametrize('source', ['startup', 'resume', 'compact'])
def test_a_session_start_context_is_found_under_the_key_the_plugin_puts(source):
    entry = 'session-workflow/anchor_inject-session-start'
    assert key(entry, source).endswith(f'.{hashlib.sha256(entry.encode()).hexdigest()[:8]}.{source}')
    found = capture(instructions=[put(entry, source, 'v')])
    assert reading.delivered(entry, 'SessionStart', found, [entry], source) == 'context:v'
    other = 'session-workflow/governance_notice-session-start'
    assert reading.delivered(other, 'SessionStart', found, [other], source) == 'none'
    for wrong in {'startup', 'resume', 'compact'} - {source}:
        assert reading.delivered(entry, 'SessionStart', found, [entry], wrong) == 'none'


def test_a_key_with_a_slash_which_opencode_refuses_delivers_nothing():
    entry = 'session-workflow/anchor_inject-session-start'
    found = capture(instructions=[{'sessionID': SESSION, 'key': f'toolframe/{entry}', 'value': 'v'}])
    assert reading.delivered(entry, 'SessionStart', found, [entry], 'startup') == 'none'


def test_two_entries_whose_ids_read_alike_are_told_apart_by_their_key_s_digest():
    found = capture(instructions=[put('p/a b-session-start', 'startup', 'v')])
    assert reading.delivered('p/a b-session-start', 'SessionStart', found, ['p/a b-session-start'],
                             'startup') == 'context:v'
    assert reading.delivered('p/a-b-session-start', 'SessionStart', found, ['p/a-b-session-start'],
                             'startup') == 'none'


def test_a_post_context_is_the_whole_synthetic_message_when_no_other_listed_entry_gives_a_text():
    entry = 'session-workflow/anchor_inject-post'
    found = capture(synthetic=[{'sessionID': SESSION, 'text': 'w'}])
    assert reading.delivered(entry, 'PostToolUse', found, [entry]) == 'context:w'
    assert reading.delivered(entry, 'PostToolUse', found, [entry, 'p/b-post']) == 'none'
    assert reading.delivered(entry, 'PostToolUse', capture(), [entry]) == 'none'


# ---- the hooks of the session events, both ways


CRAFT = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
both_ways = pytest.mark.skipif(not CRAFT or shutil.which('node') is None,
                               reason='needs TOOLFRAME_CRAFT_COLLECTION and node on PATH')


@pytest.fixture
def both(tmp_path, monkeypatch):
    """`both(entries, payloads, env, adapter)`: the calls of the entries, each payload run directly and through the
    plugin of `adapter`, the committed one unless another is given."""
    monkeypatch.setenv('PYTHONDONTWRITEBYTECODE', '1')
    craft = Path(CRAFT)
    roots = [craft / 'plugins' / name for name in engine.PLUGIN_FOLDERS]
    made = []

    def go(selected: list[str], payloads: list, env: dict | None = None, adapter: Path = BRIDGE,
           between=lambda: None) -> dict[str, list[dict]]:
        for name, value in (env or {}).items():
            monkeypatch.setenv(name, value)
        work = tmp_path / 'run'
        work.mkdir()
        run = engine.Run(craft, adapter, work, selected, targets=classes.ENTRIES, corpora=(), roots=roots, run_id='r')
        made.append(run)
        plugin = run.plugins[selected[0].split('/')[0]]
        corpus = engine.drivers.Corpus('delivery', plugin.name, 'none.py', tuple(selected), 'cases')
        for payload in payloads:
            payload = payload() if callable(payload) else payload
            payload = {'session_id': SESSION, 'cwd': str(tmp_path / 'project'), **payload}
            run.since = time.time()
            directs = {entry.id: run._direct(plugin, entry, payload, tmp_path / 'direct', tmp_path / 'project')
                       for entry in plugin.entries if entry.id in selected and run._matches(entry, payload, [])}
            assert directs, payload['hook_event_name']
            between()
            run.replay_payload(corpus, ('session',), payload, dict(os.environ), directs)
        assert not run.enforcement, run.enforcement
        return run.calls

    (tmp_path / 'project').mkdir()
    yield go
    for run in made:
        run.close()


def pairs(calls: list[dict]) -> list[tuple[str, str]]:
    return [(call['direct'], call['opencode']) for call in calls]


@both_ways
def test_the_anchor_reaches_the_model_as_the_script_gives_it_at_each_start(both, tmp_path):
    anchor = guard_cells.write_anchor(tmp_path / 'project', 'MARK')
    starts = [{'hook_event_name': 'SessionStart', 'source': source} for source in guard_cells.SOURCES]
    found = pairs(both([guard_cells.ANCHOR_ENTRY], starts)[guard_cells.ANCHOR_ENTRY])
    assert len(found) == 3
    for direct, opencode in found:
        assert direct == opencode and direct.startswith('context:') and 'MARK' in direct
    assert anchor.is_file()


@both_ways
def test_a_compaction_in_another_folder_reads_the_anchor_of_that_folder(both, tmp_path):
    # The anchor script's tests share one state folder over many project folders, and compact in most of them.
    starts = []
    for name in ('one', 'two'):
        (tmp_path / name).mkdir()
        guard_cells.write_anchor(tmp_path / name, f'MARK-{name}')
        starts.append({'hook_event_name': 'SessionStart', 'source': 'compact', 'cwd': str(tmp_path / name)})
    one, two = pairs(both([guard_cells.ANCHOR_ENTRY], starts)[guard_cells.ANCHOR_ENTRY])
    assert one[0] == one[1] and 'MARK-one' in one[1]
    assert two[0] == two[1] and 'MARK-two' in two[1]


@both_ways
@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_a_session_that_moved_reads_the_anchor_of_the_folder_it_started_in(both, tmp_path, source):
    started = tmp_path / 'started'
    started.mkdir()
    guard_cells.write_anchor(started, 'MARK-started')
    transcript = tmp_path / 'session.jsonl'
    transcript.write_text('{"type": "queue-operation"}\n' + json.dumps({'cwd': str(started)}) + '\n', encoding='utf-8')
    start = {'hook_event_name': 'SessionStart', 'source': source, 'transcript_path': str(transcript)}
    [(direct, opencode)] = pairs(both([guard_cells.ANCHOR_ENTRY], [start])[guard_cells.ANCHOR_ENTRY])
    assert direct == opencode and 'MARK-started' in direct


@pytest.mark.parametrize(('source', 'transcript', 'folder'), [
    ('compact', 'started.jsonl', 'C:/started'), ('resume', 'started.jsonl', 'C:/started'),
    ('startup', 'started.jsonl', 'C:/now'), ('compact', 'absent.jsonl', 'C:/now'), ('compact', 'none.jsonl', 'C:/now'),
    ('compact', 42, 'C:/now'), ('compact', None, 'C:/now')])
def test_a_continued_session_s_folder_is_the_first_its_transcript_names(tmp_path, source, transcript, folder):
    (tmp_path / 'started.jsonl').write_text('{broken\n{"cwd": "C:/started"}\n{"cwd": "C:/later"}\n', encoding='utf-8')
    (tmp_path / 'none.jsonl').write_text('{"type": "x"}\n', encoding='utf-8')
    named = str(tmp_path / transcript) if isinstance(transcript, str) else transcript
    payload = {'hook_event_name': 'SessionStart', 'source': source, 'session_id': SESSION, 'cwd': 'C:/now',
               'transcript_path': named}
    actions = convert.to_actions(payload, call_id='c1', agent_folder='C:/now').actions
    assert [a['directory'] for a in actions if a['op'] == 'session'] == [folder]


def test_a_transcript_named_by_a_relative_path_is_read_from_the_payload_s_folder(tmp_path):
    (tmp_path / 'now').mkdir()
    (tmp_path / 'started.jsonl').write_text('{"cwd": "C:/started"}\n', encoding='utf-8')
    payload = {'hook_event_name': 'SessionStart', 'source': 'compact', 'session_id': SESSION,
               'cwd': str(tmp_path / 'now'), 'transcript_path': '../started.jsonl'}
    actions = convert.to_actions(payload, call_id='c1', agent_folder=str(tmp_path)).actions
    assert [a['directory'] for a in actions if a['op'] == 'session'] == ['C:/started']


@both_ways
def test_the_anchor_s_size_warning_reaches_the_model_as_the_script_gives_it(both, tmp_path):
    from probes import e2e_session

    entry = 'session-workflow/anchor_inject-post'
    anchor = guard_cells.write_anchor(tmp_path / 'project', 'MARK')
    write = {'hook_event_name': 'PostToolUse', 'tool_name': 'Write', 'tool_response': {'type': 'update'},
             'tool_input': {'file_path': str(anchor), 'content': 'x'}}

    def large() -> dict:
        anchor.write_text(e2e_session.large_anchor(), encoding='utf-8', newline='\n')
        return write

    # A shell entry listed beside it hands on nothing, so the message is this entry's own.
    small, warned = pairs(both([entry, 'session-workflow/series_guard-post'], [write, large])[entry])
    assert small == ('none', 'none')
    assert warned[0] == warned[1] and '<anchor-size-warning' in warned[0]


@both_ways
def test_the_governance_notice_reaches_the_model_as_the_script_gives_it(both, tmp_path):
    start, notice = 'session-workflow/governance_notice-session-start', 'session-workflow/governance_notice-prompt'
    governed = tmp_path / 'governed' / 'CLAUDE.md'
    governed.parent.mkdir()
    governed.write_text('alpha\n', encoding='utf-8')
    prompt = {'hook_event_name': 'UserPromptSubmit', 'prompt': 'go on'}

    def changed() -> dict:
        governed.write_text('beta\n', encoding='utf-8')
        return prompt

    calls = both([start, notice], [{'hook_event_name': 'SessionStart', 'source': 'startup'}, prompt, changed],
                 {'SESSION_WORKFLOW_GOVERNED_HOME': str(governed.parent)})
    assert pairs(calls[start]) == [('clean', 'clean')]
    quiet, told = pairs(calls[notice])
    assert quiet == ('none', 'none') and told[0] == told[1] and 're-read it before the next act' in told[0]


@both_ways
def test_the_pending_asks_advice_reaches_the_model_as_the_script_gives_it(both):
    stops = [{'hook_event_name': 'Stop', 'last_assistant_message': text, 'background_tasks': []}
             for text in (guard_cells.ASK, guard_cells.REPORT, guard_cells.RESTATED)]
    found = pairs(both([guard_cells.STOP_ENTRY], stops, {guard_cells.FINAL_BLOCK_SWITCH: 'on'})[guard_cells.STOP_ENTRY])
    assert found[0] == found[2] == ('none', 'none')
    assert found[1][0] == found[1][1] and guard_cells.ADVICE in found[1][0]


@both_ways
def test_a_typed_prompt_makes_an_open_ask_owed_again_in_claude_code_and_not_on_opencode(both):
    # The written loss, seen: the prompt's own ending is the same on both sides, and the next Stop differs.
    prompt = 'session-workflow/final_block_gate-prompt'
    calls = both([guard_cells.STOP_ENTRY, prompt], [
        {'hook_event_name': 'Stop', 'last_assistant_message': guard_cells.ASK, 'background_tasks': []},
        {'hook_event_name': 'Stop', 'last_assistant_message': guard_cells.REPORT, 'background_tasks': []},
        {'hook_event_name': 'UserPromptSubmit', 'prompt': 'thanks, go on'},
        {'hook_event_name': 'Stop', 'last_assistant_message': guard_cells.REPORT, 'background_tasks': []},
    ], {guard_cells.FINAL_BLOCK_SWITCH: 'on'})
    assert pairs(calls[prompt]) == [('clean', 'clean')]
    _, once, (direct, opencode) = pairs(calls[guard_cells.STOP_ENTRY])
    assert once[0] == once[1] and guard_cells.ADVICE in once[0]
    assert guard_cells.ADVICE in direct and opencode == 'none'


@both_ways
def test_the_dispatch_hint_reaches_the_model_as_the_script_gives_it(both):
    prompts = [{'hook_event_name': 'UserPromptSubmit', 'prompt': text}
               for text in ('Say that you are done now.', guard_cells.DISPATCH_PROMPT)]
    quiet, hint = pairs(both([guard_cells.DISPATCH_ENTRY], prompts)[guard_cells.DISPATCH_ENTRY])
    assert quiet == ('none', 'none')
    assert hint[0] == hint[1] and guard_cells.hint_names_skill([hint[0]])


UGLY = "x = {  'a':1,'b' :2 }\n"


@both_ways
@pytest.mark.skipif(shutil.which('uvx') is None, reason='needs uvx on PATH')
def test_ruff_format_formats_the_file_a_step_wrote_as_the_script_does(both, tmp_path):
    path = tmp_path / 'project' / 'a.py'
    path.write_text(UGLY, encoding='utf-8')
    (tmp_path / 'project' / 'ruff.toml').write_text('line-length = 100\n', encoding='utf-8')
    batch = {'hook_event_name': 'PostToolBatch', 'tool_calls': [
        {'tool_name': 'Write', 'tool_input': {'file_path': str(path), 'content': UGLY}, 'tool_response': 'ok'}]}
    written = []

    def ugly_again() -> None:
        written.append(path.read_text(encoding='utf-8'))
        path.write_text(UGLY, encoding='utf-8')

    calls = both([guard_cells.RUFF_ENTRY], [batch], between=ugly_again)[guard_cells.RUFF_ENTRY]
    assert pairs(calls) == [('clean', 'clean')]
    written.append(path.read_text(encoding='utf-8'))
    assert written == ["x = {'a': 1, 'b': 2}\n".replace("'", '"')] * 2
