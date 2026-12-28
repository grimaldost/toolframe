"""The adapter's session events live in opencode 2.2.5, in test homes against the stub model.

Run as `python -m tests.bridge.session_live` from the repository root, with the probes' shared environment set (as
for `tests.bridge.session_measure`); pytest does not collect it. Each home loads the adapter from a copy of the
bridge folder at the repository's HEAD, with `test_no_launcher`, one plugin root (a copy of
`tests/fixtures/session_events_plugin`, whose hook script prints a fresh marker per event and logs what it got and
printed) and a scratch list naming every entry of that root. Each check writes one probe record under
`TOOLFRAME_RECORDS/<task>/`, naming `code_mode`, `list_path` and `list_sha256`:

- `session`: a first `opencode run` (a step of two shell calls, one refused by the PreToolUse entry; a subagent; a
  Stop entry that blocks once), a second `opencode run --continue`, then `opencode serve`, where a manual compaction,
  a prompt and the fixture's command run through the server's API. Checks: the startup marker in the first request's
  system prompt; the prompt marker in that turn's user message; the post entry's JSON context in the next request
  and its plain stdout in none; the step's batch at the next `context` hook with both calls, the refused one with its
  refusal text; the Stop block continuing once, with `stop_hook_active` true on the next idle; no SessionStart for
  the subagent; the resume marker in the second process; the compaction marker in the checkpoint after the manual
  compaction; the command's expansion marked `command` with `prompt` the command line.
- `stop-context`: a Stop entry handing on `additionalContext` once: the turn continues as a block does, and the next
  idle says `stop_hook_active`.
- `stop-bound`: a Stop entry asking to continue at every idle: at most 3 continuations.
- `run-compact`: three `opencode run` processes of one session, the second ending with a manual compaction (the
  measuring plugin `tests/fixtures/session_probe` compacts at its idle): the compaction marker in a request after
  the compaction.
- `auto-compact`: one `opencode run` whose configuration compacts automatically by threshold (a small model context
  limit): the compaction marker in the first request after the compaction, though opencode fires that request's
  `context` hook before the bus delivers `session.compaction.ended`.

Before and after the whole run the owner's four real opencode folders are read and compared, with the shared-memory
file's exception for the owner's capture runs.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from probes import homes, shims
from probes.paths import typed_setup
from probes.stub_model import token
from probes.stub_model.multi_call import MultiCallStub
from toolframe.bridge import entries
from tests.bridge import content_live as live
from tests.bridge import helpers
from tests.bridge import session_measure as measure

FIXTURE = helpers.REPO / 'tests' / 'fixtures' / 'session_events_plugin'
RUN = live.SETTINGS.probe_root / 'live' / homes.new_id('session')
MAIN = token('main')
PLUGIN = 'session-events'
HOOKS = {
    'SessionStart': [{'matcher': 'startup|resume|compact', 'hooks': ['start']}],
    'UserPromptSubmit': [{'hooks': ['prompt']}],
    'PreToolUse': [{'matcher': 'Bash', 'hooks': ['pre']}],
    'PostToolUse': [{'matcher': 'Bash', 'hooks': ['post_plain', 'post_json']}],
    'Stop': [{'hooks': ['stop']}],
    'PostToolBatch': [{'hooks': ['batch']}],
}
KIND = {'post_plain': 'post-plain', 'post_json': 'post-json'}
TYPES = {'PreToolUse': ['shell'], 'PostToolUse': ['shell']}


def plugin_copy(dest: Path, stop_mode: str) -> Path:
    """The fixture plugin with its hooks file written for the exact interpreter, one copy of the script per entry."""
    shutil.copytree(FIXTURE, dest, ignore=shutil.ignore_patterns('__pycache__'))
    script = dest / 'hooks' / 'markers.py'
    hooks = {}
    for event, groups in HOOKS.items():
        hooks[event] = []
        for group in groups:
            made = []
            for stem in group['hooks']:
                shutil.copyfile(script, dest / 'hooks' / f'{stem}.py')
                made.append({'type': 'command', 'command': helpers.python(),
                             'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/hooks/' + stem + '.py', KIND.get(stem, stem)]})
            hooks[event].append({**({'matcher': group['matcher']} if 'matcher' in group else {}), 'hooks': made})
    (dest / 'hooks' / 'hooks.json').write_text(json.dumps({'hooks': hooks}, indent=2) + '\n', encoding='utf-8')
    (dest / 'stop-mode.txt').write_text(stop_mode + '\n', encoding='utf-8')
    return dest


def list_rows(root: Path) -> list[dict]:
    plugin = entries.read_plugin(root)
    return [{'entry': entry.id, 'plugin': plugin.name, 'plugin_version': plugin.version,
             'hooks_digest': plugin.digest, 'event': entry.event, 'matcher': entry.matcher, 'command': entry.command,
             'args': entry.args, 'types': TYPES.get(entry.event, []),
             'parity_record': 'scratch-list-no-record.json'} for entry in plugin.entries]


def open_home(label: str, script: dict, stop_mode: str, *, after: str | None = None) -> live.Home:
    sid = homes.new_id(label)
    folder = RUN / sid
    test_home = homes.TestHome(folder / 'home').create()
    for sub in ('roaming', 'local'):
        (test_home.dir / sub).mkdir()
    work = folder / 'work'
    work.mkdir(parents=True)
    root = plugin_copy(folder / 'plugins' / PLUGIN, stop_mode)
    data = test_home.dir / 'bridge-data'
    listing = helpers.write_list(test_home.dir / 'list' / 'opencode.toml', list_rows(root))
    evidence = live.RECORDS / 'sessions' / sid
    evidence.mkdir(parents=True)
    home = live.Home(label, folder, test_home, work, [root], data, listing, evidence)
    home.stub = MultiCallStub(evidence / 'stub.jsonl', script, after=after).start()
    shim = shims.install(folder / 'shim')
    uv = homes.copy_uv(RUN / 'uv-bin')
    path = homes.harness_path(shim, powershell=False, uv=uv)
    profile = test_home.profile
    extra = {'APPDATA': str(test_home.dir / 'roaming'), 'LOCALAPPDATA': str(test_home.dir / 'local'),
             'HOMEDRIVE': profile.drive, 'HOMEPATH': str(profile)[len(profile.drive):]}
    home.env = homes.harness_env(test_home, harness='opencode', stub_url=home.stub.url, path=path, extra=extra)
    problems = homes.environment_problems(home.env)
    if problems:
        raise homes.SetupError(f'environment problems: {problems}')
    options = typed_setup.options([root], data, Path(homes.python_text()), listing)
    options['test_no_launcher'] = True
    package = measure.committed_bridge(folder / 'adapter')
    home.config = homes.opencode_config(home.stub.url, {'plugins': [typed_setup.plugin_entry(package, options)]})
    measure.write_config(home)
    shutil.copy2(listing, evidence / 'scratch-list.toml')
    (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
    return home


def markers(home: live.Home) -> list[dict]:
    path = home.data / 'plugins' / PLUGIN / 'markers.jsonl'
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def of_kind(seen: list[dict], kind: str) -> list[dict]:
    return [entry for entry in seen if entry['kind'] == kind]


def requests(log: list[dict], conversation: str) -> list[dict]:
    """The agent's requests of one conversation, in order: step index and body."""
    return [entry for entry in measure.agent_requests(log) if entry.get('conversation') == conversation]


def at_step(log: list[dict], conversation: str, step: int) -> dict | None:
    found = [entry['body'] for entry in requests(log, conversation) if entry.get('step_index') == step]
    return found[0] if found else None


def anywhere(log: list[dict], marker: str) -> list[dict]:
    found = []
    for entry in measure.agent_requests(log):
        places = measure.where(entry['body'], marker)
        if places:
            found.append({'conversation': entry.get('conversation'), 'step_index': entry.get('step_index'),
                          'places': places})
    return found


def wait_for(home: live.Home, test, seconds: float = 90) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if test(markers(home)):
            return True
        time.sleep(0.5)
    return False


def evidence(home: live.Home) -> dict:
    found = measure.evidence(home)
    copied = home.evidence / 'markers.jsonl'
    if copied.is_file() and copied.stat().st_size:
        found['markers'] = live.rel(copied)
    for name in ('serve-requests.json', 'serve-stdout.txt'):
        path = home.evidence / name
        if path.is_file() and path.stat().st_size:
            found[name.replace('.', '_').replace('-', '_')] = live.rel(path)
    return found


def keep_markers(home: live.Home) -> None:
    path = home.data / 'plugins' / PLUGIN / 'markers.jsonl'
    if path.is_file():
        shutil.copy2(path, home.evidence / 'markers.jsonl')


def check(written: list[Path], probe: str, home: live.Home, log: list[dict], *, ok: bool, expected, observed,
          command: str, invocation: str | None = None) -> None:
    written.append(live.write_record(
        probe, home, command=command, invocation=invocation or home.runs[0]['argv'], expected=expected,
        observed=observed, verdict='pass' if ok else 'fail', evidence=evidence(home), mode=live.code_mode(log)))


# ---- the session home


def session_home(written: list[Path]) -> None:
    sub = f'{token("sub")} Answer this.'
    script = {
        'main': [
            {'calls': [{'tool': 'shell', 'args': {'command': 'echo ev-one'}},
                       {'tool': 'shell', 'args': {'command': 'echo ev-refuse-me'}}]},
            {'tool': 'subagent', 'args': {'agent': 'session-events-helper', 'description': 'toolframe probe',
                                          'prompt': sub}},
            {'text': 'first-done'}, {'text': 'after-stop-1'}, {'text': 'second-done'}, {'text': 'after-stop-2'},
            {'text': 'spare-1'}, {'text': 'spare-2'},
        ],
        'sub': [{'text': 'sub-done'}],
        'after': [{'text': 'after-compaction-done'}, {'text': 'after-stop-3'}, {'text': 'command-done'},
                  {'text': 'after-stop-4'}, {'text': 'spare-3'}, {'text': 'spare-4'}],
    }
    home = open_home('session', script, 'block', after='after')
    first = measure.run(home, 'run-1', f'{MAIN} Run the scripted tool calls.')
    second = measure.run(home, 'run-2', 'second prompt', '--continue')
    served = {'ready': False}
    with live.Server(home) as server:
        served['ready'] = server.ready
        roots = {e['payload'].get('session_id') for e in of_kind(markers(home), 'start')}
        sid = sorted(roots)[0] if len(roots) == 1 else None
        served['session'] = sid
        if server.ready and sid:
            served['compact'] = server.api('POST', f'/api/session/{sid}/compact', {})[0]
            served['compacted'] = wait_for(home, lambda seen: any(
                e['payload'].get('source') == 'compact' for e in of_kind(seen, 'start')))
            stops_before = len(of_kind(markers(home), 'stop'))
            served['prompt'] = server.api('POST', f'/api/session/{sid}/prompt', {'text': 'after compaction prompt'})[0]
            served['prompt_idle'] = wait_for(home, lambda seen: len(of_kind(seen, 'stop')) >= stops_before + 2)
            stops_before = len(of_kind(markers(home), 'stop'))
            served['command'] = server.api('POST', f'/api/session/{sid}/command',
                                           {'name': f'{PLUGIN}:rerun', 'text': 'alpha beta'})[0]
            served['command_idle'] = wait_for(home, lambda seen: len(of_kind(seen, 'stop')) >= stops_before + 2)
        serve_argv = homes.command_line(server.argv)
    log = live.finish(home)
    keep_markers(home)
    seen = markers(home)
    starts, prompts = of_kind(seen, 'start'), of_kind(seen, 'prompt')
    stops, batches = of_kind(seen, 'stop'), of_kind(seen, 'batch')
    root = served.get('session')

    # The startup marker in the first request's system prompt, put before the prompt's entries ran.
    startup = [e for e in starts if e['payload'].get('source') == 'startup']
    body = at_step(log, 'main', 0)
    marker = startup[0]['marker'] if startup else None
    order = [e['kind'] for e in seen if e['kind'] in ('start', 'prompt')][:2]
    ok = bool(marker) and body is not None and measure.system_holds(body, marker) and order == ['start', 'prompt']
    check(written, 'live-session-start-startup', home, log, ok=ok, invocation=first['argv'],
          command='the first opencode run of a new session',
          expected={'marker_in_first_request_system': True, 'order': ['start', 'prompt']},
          observed={'marker': marker, 'places': measure.where(body or {}, marker or '-'), 'order': order,
                    'detail': startup[0]['payload'].get('toolframe') if startup else None})

    # The prompt marker in that turn's user message; plain stdout is a context for both entries.
    marker = prompts[0]['marker'] if prompts else None
    places = measure.where(body or {}, marker or '-')
    ok = bool(marker) and any(place['role'] == 'user' for place in places)
    check(written, 'live-prompt-context', home, log, ok=ok, invocation=first['argv'],
          command='the first opencode run of a new session',
          expected='the UserPromptSubmit entry\'s plain stdout in the first request\'s user message',
          observed={'marker': marker, 'places': places,
                    'prompt_origin': prompts[0]['payload'].get('toolframe', {}).get('prompt_origin') if prompts
                    else None})

    # The post entry's JSON context in the step's next request, its plain stdout in no request.
    posted = of_kind(seen, 'post-json')
    plain = of_kind(seen, 'post-plain')
    next_body = at_step(log, 'main', 1)
    json_marker = posted[0]['marker'] if posted else None
    plain_marker = plain[0]['marker'] if plain else None
    ok = (bool(json_marker) and bool(plain_marker) and bool(measure.where(next_body or {}, json_marker))
          and not anywhere(log, plain_marker))
    check(written, 'live-post-context', home, log, ok=ok, invocation=first['argv'],
          command='a PostToolUse entry with a JSON additionalContext and one with plain stdout',
          expected={'json_context_in_next_request': True, 'plain_stdout_in_no_request': True},
          observed={'json_marker': json_marker, 'json_places': measure.where(next_body or {}, json_marker or '-'),
                    'plain_marker': plain_marker, 'plain_places': anywhere(log, plain_marker or '-')})

    # The step's batch, at the next context hook, with both calls, the refused one with its refusal text.
    refusal = [e['marker'] for e in of_kind(seen, 'pre') if e['marker']]
    step = [e for e in batches if any(c.get('tool_use_id') == 'call_tf_main_0_0'
                                      for c in e['payload'].get('tool_calls', []))]
    calls = step[0]['payload'].get('tool_calls', []) if step else []
    ids = [c.get('tool_use_id') for c in calls]
    refused = calls[1].get('tool_response') if len(calls) == 2 else None
    route = step[0]['payload'].get('toolframe', {}).get('route') if step else None
    ok = (ids == ['call_tf_main_0_0', 'call_tf_main_0_1'] and bool(refusal) and isinstance(refused, str)
          and refusal[0] in refused and route == 'context')
    check(written, 'live-batch', home, log, ok=ok, invocation=first['argv'],
          command='one model step of two shell calls, the second refused by the PreToolUse entry',
          expected={'tool_use_ids': ['call_tf_main_0_0', 'call_tf_main_0_1'], 'route': 'context',
                    'refused_response_holds': 'the refusal marker'},
          observed={'tool_use_ids': ids, 'route': route, 'refusal_marker': refusal, 'refused_response': refused,
                    'batches': [{'ids': [c.get('tool_use_id') for c in e['payload'].get('tool_calls', [])],
                                 'route': e['payload'].get('toolframe', {}).get('route')} for e in batches]})

    # The Stop block continues once; the next idle says stop_hook_active.
    root_stops = [e for e in stops if e['payload'].get('session_id') == root]
    actives = [e['payload'].get('stop_hook_active') for e in root_stops]
    block = root_stops[0]['marker'] if root_stops else None
    continued = at_step(log, 'main', 3)
    ok = (actives[:2] == [False, True] and bool(block) and continued is not None
          and bool(measure.where(continued, block)) and at_step(log, 'main', 6) is None)
    check(written, 'live-stop-block', home, log, ok=ok, invocation=first['argv'],
          command='a Stop entry that blocks once, while stop_hook_active is false',
          expected={'stop_hook_active': [False, True], 'block_reason_in_continued_request': True},
          observed={'stop_hook_active': actives, 'marker': block,
                    'places': measure.where(continued or {}, block or '-'),
                    'last_assistant_message': root_stops[0]['payload'].get('last_assistant_message') if root_stops
                    else None, 'steps': [e.get('step_index') for e in requests(log, 'main')]})

    # No SessionStart for the subagent.
    sub_requests = requests(log, 'sub')
    start_sessions = sorted({e['payload'].get('session_id') for e in starts})
    ok = bool(sub_requests) and start_sessions == [root]
    check(written, 'live-no-subagent-start', home, log, ok=ok, invocation=first['argv'],
          command='a subagent run by the subagent tool',
          expected={'session_start_sessions': [root], 'subagent_ran': True},
          observed={'session_start_sessions': start_sessions, 'subagent_requests': len(sub_requests)})

    # The resume marker in the second process.
    resume = [e for e in starts if e['payload'].get('source') == 'resume']
    marker = resume[0]['marker'] if resume else None
    places = anywhere(log, marker or '-')
    detail = resume[0]['payload'].get('toolframe', {}).get('session_start_detail') if resume else None
    ok = bool(marker) and detail == 'continued' and any(p['step_index'] == 4 for p in places)
    check(written, 'live-session-start-resume', home, log, ok=ok, invocation=second['argv'],
          command='a second opencode run --continue of the session',
          expected={'marker_in_second_process_request': True, 'session_start_detail': 'continued'},
          observed={'marker': marker, 'places': places, 'detail': detail})

    # The compaction marker in the checkpoint after the manual compaction.
    compact = [e for e in starts if e['payload'].get('source') == 'compact']
    marker = compact[0]['marker'] if compact else None
    first_after = at_step(log, 'after', 0)
    places = measure.where(first_after or {}, marker or '-')
    detail = compact[0]['payload'].get('toolframe', {}) if compact else {}
    ok = (bool(marker) and bool(places) and detail.get('session_start_detail') == 'compaction'
          and detail.get('route') == 'session.compaction.ended')
    check(written, 'live-session-start-compact', home, log, ok=ok, invocation=serve_argv,
          command='a manual compaction through the server API, then a prompt',
          expected={'marker_in_first_request_after_compaction': True, 'route': 'session.compaction.ended'},
          observed={'marker': marker, 'places': places, 'toolframe': detail, 'served': served})

    # The command's expansion marked plugin, with prompt the command line; no prompt is command or harness, the two
    # origins a plugin may count as the owner's words.
    line = f'/{PLUGIN}:rerun alpha beta'
    commanded = [e for e in prompts if e['payload'].get('prompt') == line]
    origins = [e['payload'].get('toolframe', {}).get('prompt_origin') for e in prompts]
    got = commanded[0]['payload'].get('toolframe', {}).get('prompt_origin') if commanded else None
    ok = (len(commanded) == 1 and got == 'plugin' and 'command' not in origins and 'harness' not in origins)
    check(written, 'live-command-origin', home, log, ok=ok, invocation=serve_argv,
          command='the fixture command run through the server API with arguments alpha beta',
          expected={'prompt': line, 'prompt_origin': 'plugin', 'no_owner_origin': True},
          observed={'prompt': line if commanded else None, 'prompt_origin': got, 'origins': origins,
                    'served': served})


# ---- the Stop homes


def stop_context_home(written: list[Path]) -> None:
    script = {'main': [{'text': 'ctx-done'}, {'text': 'after-ctx'}, {'text': 'spare-1'}, {'text': 'spare-2'}]}
    home = open_home('stop-context', script, 'context')
    run = measure.run(home, 'run', f'{MAIN} Say something.')
    log = live.finish(home)
    keep_markers(home)
    stops = of_kind(markers(home), 'stop')
    actives = [e['payload'].get('stop_hook_active') for e in stops]
    marker = stops[0]['marker'] if stops else None
    continued = at_step(log, 'main', 1)
    ok = (actives[:2] == [False, True] and bool(marker) and continued is not None
          and bool(measure.where(continued, marker)) and at_step(log, 'main', 2) is None)
    check(written, 'live-stop-context', home, log, ok=ok, invocation=run['argv'],
          command='a Stop entry that hands on additionalContext once, while stop_hook_active is false',
          expected={'stop_hook_active': [False, True], 'context_in_continued_request': True},
          observed={'stop_hook_active': actives, 'marker': marker,
                    'places': measure.where(continued or {}, marker or '-'),
                    'steps': [e.get('step_index') for e in requests(log, 'main')]})


def stop_bound_home(written: list[Path]) -> None:
    script = {'main': [{'text': f'turn-{index}'} for index in range(8)]}
    home = open_home('stop-bound', script, 'always')
    run = measure.run(home, 'run', f'{MAIN} Say something.')
    log = live.finish(home)
    keep_markers(home)
    stops = of_kind(markers(home), 'stop')
    steps = [e.get('step_index') for e in requests(log, 'main')]
    lines = [json.loads(line) for line in (home.data / 'bridge-log.jsonl').read_text(encoding='utf-8').splitlines()
             if line.strip()] if (home.data / 'bridge-log.jsonl').is_file() else []
    dropped = [line for line in lines if line.get('command') == 'stop-continuation-dropped']
    ok = steps == [0, 1, 2, 3] and len(stops) == 4 and len(dropped) == 1
    check(written, 'live-stop-bound', home, log, ok=ok, invocation=run['argv'],
          command='a Stop entry that asks to continue at every idle',
          expected={'steps': [0, 1, 2, 3], 'stop_runs': 4, 'dropped_lines': 1},
          observed={'steps': steps, 'stop_runs': len(stops),
                    'stop_hook_active': [e['payload'].get('stop_hook_active') for e in stops],
                    'dropped_lines': len(dropped)})


def auto_compact_home(written: list[Path]) -> None:
    script = {'main': [{'tool': 'shell', 'args': {'command': 'echo ev-auto-1'}}, {'text': 'auto-done'}],
              'after': [{'tool': 'shell', 'args': {'command': 'echo ev-after-1'}}, {'text': 'after-done'},
                        {'text': 'spare-1'}]}
    home = open_home('auto-compact', script, '', after='after')
    home.config['compaction'] = {'auto': True, 'buffer': '50%'}
    home.config['providers']['stub']['models']['stub-model'] = {'name': 'Stub Model',
                                                                'limit': {'context': 6000, 'output': 512}}
    measure.write_config(home)
    run = measure.run(home, 'run', f'{MAIN} Run the scripted tool calls.')
    log = live.finish(home)
    keep_markers(home)
    compact = [e for e in of_kind(markers(home), 'start') if e['payload'].get('source') == 'compact']
    marker = compact[0]['marker'] if compact else None
    first_after = at_step(log, 'after', 0)
    places = measure.where(first_after or {}, marker or '-')
    ok = bool(marker) and bool(places)
    check(written, 'live-session-start-auto-compact', home, log, ok=ok, invocation=run['argv'],
          command='one opencode run with compaction auto, buffer 50%, a model context of 6000 tokens',
          expected={'marker_in_first_request_after_compaction': True},
          observed={'marker': marker, 'places': places,
                    'steps': [(e.get('conversation'), e.get('step_index')) for e in measure.agent_requests(log)],
                    'starts': [e['payload'].get('source') for e in of_kind(markers(home), 'start')]})


def run_compact_home(written: list[Path]) -> None:
    script = {'main': [{'text': 'first-done'}, {'text': 'second-done'}, {'text': 'spare-1'}],
              'after': [{'text': 'third-done'}, {'text': 'spare-2'}, {'text': 'spare-3'}]}
    home = open_home('run-compact', script, '', after='after')
    first = measure.run(home, 'run-1', f'{MAIN} first prompt')
    probe_copy = home.folder / 'session-probe'
    shutil.copytree(measure.PROBE, probe_copy)
    probe = typed_setup.plugin_entry(probe_copy, {'out': (home.evidence / 'probe').as_posix(), 'compact_at_idle': True})
    home.config['plugins'].append(probe)
    measure.write_config(home)
    second = measure.run(home, 'run-2-compact', 'second prompt', '--continue')
    home.config['plugins'].pop()
    measure.write_config(home)
    third = measure.run(home, 'run-3', 'third prompt', '--continue')
    log = live.finish(home)
    keep_markers(home)
    starts = of_kind(markers(home), 'start')
    compact = [e for e in starts if e['payload'].get('source') == 'compact']
    marker = compact[0]['marker'] if compact else None
    places = anywhere(log, marker or '-')
    seen = measure.events(home)
    ok = bool(marker) and bool(places)
    check(written, 'live-session-start-run-compact', home, log, ok=ok, invocation=second['argv'],
          command='three opencode runs of one session, the second compacting at its idle',
          expected={'compact_session_start': True, 'marker_in_a_later_request': True},
          observed={'marker': marker, 'places': places, 'starts': [e['payload'].get('source') for e in starts],
                    'runs': [first, second, third],
                    'probe': [{'seq': e['seq'], 'kind': e['kind'],
                               'type': (e.get('data') or {}).get('type') if e['kind'] == 'event' else None}
                              for e in seen if e['kind'].startswith(('hook.idle', 'call.compact'))
                              or 'compaction' in str((e.get('data') or {}).get('type'))],
                    'steps': [(e.get('conversation'), e.get('step_index'), e.get('decision'))
                              for e in measure.model_requests(log)] if hasattr(measure, 'model_requests') else None})


CHECKS = {'session': session_home, 'stop-context': stop_context_home, 'stop-bound': stop_bound_home,
          'run-compact': run_compact_home, 'auto-compact': auto_compact_home}


def main(argv: list[str]) -> int:
    names = argv or list(CHECKS)
    unknown = [name for name in names if name not in CHECKS]
    if unknown:
        print(f'unknown home: {", ".join(unknown)}', file=sys.stderr)
        return 2
    live.RECORDS.mkdir(parents=True, exist_ok=True)
    RUN.mkdir(parents=True, exist_ok=True)
    before = live.read_owner_folders()
    written: list[Path] = []
    error = None
    sampler = live.ShmSampler()
    try:
        with sampler:
            for name in names:
                CHECKS[name](written)
    except BaseException as caught:  # the owner's folders are read after a failed run too
        error = caught
    finally:
        after = live.read_owner_folders()
        failing, recorded = live.owner_folder_differences(before, after, sampler.seen)
        report = {'failing': failing, 'recorded': recorded, 'records': [live.rel(p) for p in written],
                  'error': None if error is None else repr(error)}
        (RUN / 'owner-folders.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'owner_folders_failing': failing, 'owner_folders_recorded': recorded}))
    if error is not None:
        raise error
    for path in written:
        print(f'{live.rel(path)}: {json.loads(path.read_text(encoding="utf-8"))["verdict"]}')
    return 1 if failing else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
