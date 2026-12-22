"""Measurements of opencode 2.2.5 that the adapter's session events rest on, in test homes against the stub model.

Run as `python -m tests.bridge.session_measure [<name> ...]` from the repository root, with the probes' shared
environment set (`TOOLFRAME_CRAFT_COLLECTION`, `TOOLFRAME_PROBE_ROOT`, `TOOLFRAME_RECORDS`, `TOOLFRAME_OPENCODE_BIN`,
`TOOLFRAME_PYTHON`); pytest does not collect it. Each measurement writes one probe record under
`TOOLFRAME_RECORDS/<task>/` with `outcome` (`measured` or `lost`) and `finding`, and its evidence beside it under
`sessions/`. With no name, all four run:

- `post-route`: two homes, one per candidate route of a post-call context: an instruction entry put in the first
  `execute.after`, and a synthetic message admitted there. A route works when its marker reaches the same
  execution's next model request and no further request starts a new turn; the synthetic message is taken when it
  works, since it is one-shot as Claude Code's PostToolUse context is, else the instruction entry.
- `empty-instruction`: an instruction entry put with a text at a session's first prompt, then put empty at the next
  prompt (a second process, `--continue`), then left alone at a third: whether the block leaves the system prompt.
- `auto-compaction`: a home whose configuration sets `compaction` (`auto`, a `buffer`) and whose model has a small
  context limit, so the context passes the threshold: whether `session.compaction.ended` reaches a plugin.
- `two-calls`: one model response holding two shell calls (the multi-call stub): whether both `execute.after` share
  one `messageID` and come before the next request's `context` hook, and the order of their `execute.before`
  against the response's order (the first call sleeps, so the second ends first).

Each home is a test home under the probe root whose opencode starts with every home, configuration, data, temporary,
`APPDATA`, `LOCALAPPDATA` and `HOMEDRIVE`/`HOMEPATH` folder inside it. It loads the measuring plugin
(`tests/fixtures/session_probe`) beside the adapter, which runs with no plugin root, a scratch list with no row and
`test_no_launcher`, from a copy of the bridge folder at the repository's HEAD, the commit each record names. Before and after the whole run the owner's four real opencode folders are read and compared, with
the shared-memory file's exception for the owner's capture runs.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from probes import homes, shims
from probes.paths import typed_setup
from probes.stub_model import model_requests, token
from probes.stub_model.multi_call import MultiCallStub
from tests.bridge import content_live as live
from tests.bridge import helpers

PROBE = helpers.REPO / 'tests' / 'fixtures' / 'session_probe'
RUN = live.SETTINGS.probe_root / 'measure' / homes.new_id('session')
MAIN = token('main')


def committed_bridge(dest: Path) -> Path:
    """The bridge folder at HEAD, written into `dest` from git's objects; its plugin's folder."""
    archive = subprocess.run(['git', '-C', str(helpers.REPO), 'archive', '--format=tar', 'HEAD', 'toolframe/bridge'],
                             capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter='data')
    return dest / 'toolframe' / 'bridge' / 'opencode'


def open_home(label: str, script: dict, probe: dict, *, config_extra: dict | None = None,
              after: str | None = None) -> live.Home:
    sid = homes.new_id(label)
    folder = RUN / sid
    test_home = homes.TestHome(folder / 'home').create()
    for sub in ('roaming', 'local'):
        (test_home.dir / sub).mkdir()
    work = folder / 'work'
    work.mkdir(parents=True)
    data = test_home.dir / 'bridge-data'
    listing = helpers.write_list(test_home.dir / 'list' / 'opencode.toml', [])
    evidence = live.RECORDS / 'sessions' / sid
    evidence.mkdir(parents=True)
    home = live.Home(label, folder, test_home, work, [], data, listing, evidence)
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
    options = typed_setup.options([], data, Path(homes.python_text()), listing)
    options['test_no_launcher'] = True
    probe_copy = folder / 'session-probe'
    shutil.copytree(PROBE, probe_copy)
    probe_options = {'out': (evidence / 'probe').as_posix(), **probe}
    package = committed_bridge(folder / 'adapter')
    home.config = homes.opencode_config(home.stub.url, {'plugins': [
        typed_setup.plugin_entry(package, options), typed_setup.plugin_entry(probe_copy, probe_options)]})
    for key, value in (config_extra or {}).items():
        if isinstance(value, dict) and isinstance(home.config.get(key), dict):
            home.config[key] = {**home.config[key], **value}
        else:
            home.config[key] = value
    write_config(home)
    shutil.copy2(listing, evidence / 'scratch-list.toml')
    (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
    return home


def write_config(home: live.Home) -> None:
    text = json.dumps(home.config, indent=2) + '\n'
    home.config_path.write_text(text, encoding='utf-8')
    count = sum(1 for path in home.evidence.glob('opencode*.jsonc'))
    (home.evidence / ('opencode.jsonc' if not count else f'opencode-{count + 1}.jsonc')).write_text(text, encoding='utf-8')


def set_probe(home: live.Home, **probe) -> None:
    entry = home.config['plugins'][1]
    entry['options'] = {'out': entry['options']['out'], **probe}
    write_config(home)


def run(home: live.Home, label: str, prompt: str, *extra: str) -> dict:
    args = homes.run_args('opencode', prompt)
    return live.run_cli(home, label, [*args[:-1], *extra, args[-1]])


def events(home: live.Home) -> list[dict]:
    path = home.evidence / 'probe' / 'events.jsonl'
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def agent_requests(log: list[dict]) -> list[dict]:
    """The logged model requests that offer tools (the agent's steps and its compaction), in order."""
    return [entry for entry in model_requests(log) if entry['body'].get('tools')]


def where(body: dict, marker: str) -> list[dict]:
    """Every place of a request's messages (and its system) that holds `marker`: index, role and a snippet."""
    found = []
    for index, message in enumerate(body.get('messages') or []):
        text = json.dumps(message.get('content'), ensure_ascii=False)
        if marker in text:
            at = text.index(marker)
            found.append({'message': index, 'role': message.get('role'), 'snippet': text[max(0, at - 160):at + 80]})
    if body.get('system') and marker in json.dumps(body['system']):
        found.append({'message': 'system', 'role': 'system'})
    return found


def system_holds(body: dict, marker: str) -> bool:
    return any(place['role'] == 'system' for place in where(body, marker))


def evidence(home: live.Home) -> dict:
    found = live.evidence_of(home, 'stub.jsonl', 'bridge-log.jsonl', 'opencode.jsonc', 'scratch-list.toml',
                             'script.json', 'runs.json')
    probe = home.evidence / 'probe' / 'events.jsonl'
    if probe.is_file() and probe.stat().st_size:
        found['probe_events'] = live.rel(probe)
    for path in sorted(home.evidence.glob('*-stdout.txt')):
        if path.stat().st_size:
            found[path.stem.replace('-', '_')] = live.rel(path)
    return found


def record(name: str, home: live.Home, *, outcome: str, finding: str, expected, observed, command: str,
           **extra) -> Path:
    log = live.stub_model.read_log(home.stub.log_path)
    verdict = 'pass' if outcome == 'measured' else 'inconclusive'
    return live.write_record(f'measure-{name}', home, command=command, invocation=home.runs[0]['argv'],
                             expected=expected, observed=observed, verdict=verdict, evidence=evidence(home),
                             mode=live.code_mode(log), outcome=outcome, finding=finding, **extra)


# ---- the post route


def post_route_home(route: str) -> tuple[live.Home, dict]:
    script = {'main': [{'tool': 'shell', 'args': {'command': 'echo probe-post'}}, {'text': 'post-done'},
                       {'text': 'extra-turn-1'}, {'text': 'extra-turn-2'}]}
    home = open_home(f'post-{route}', script, {'post_route': route})
    run(home, 'run', f'{MAIN} Run the scripted tool call.')
    log = live.finish(home)
    marker = f'PROBE-POST-{route.upper()}-MARKER'
    requests = agent_requests(log)
    steps = [{'step_index': entry.get('step_index'), 'reply': entry.get('reply'),
              'marker_at': where(entry['body'], marker)} for entry in requests]
    after_tool = next((s for s in steps if s['step_index'] == 1), None)
    reached = bool(after_tool and after_tool['marker_at'])
    new_turn = any((s['step_index'] or 0) >= 2 for s in steps)
    calls = [e for e in events(home) if e['kind'].startswith('call.')]
    observed = {'requests': steps, 'reached_next_request': reached, 'started_a_new_turn': new_turn,
                'route_calls': calls, 'runs': home.runs}
    return home, observed


def measure_post_route() -> Path:
    homes_seen = {route: post_route_home(route) for route in ('instruction', 'synthetic')}
    works = {route: seen[1]['reached_next_request'] and not seen[1]['started_a_new_turn']
             for route, seen in homes_seen.items()}
    route = 'synthetic' if works['synthetic'] else 'instruction-entry' if works['instruction'] else 'none'
    home = homes_seen['synthetic' if route == 'synthetic' else 'instruction'][0]
    describe = {
        'instruction-entry': 'a synthetic message admitted in execute.after did not reach the next model request '
                             'cleanly, and an instruction entry put there did, without starting a new turn',
        'synthetic': 'a synthetic message admitted in execute.after reached the same execution\'s next model request '
                     'without starting a new turn' + (', and so did an instruction entry put there'
                                                       if works['instruction'] else ''),
        'none': 'neither an instruction entry put in execute.after nor a synthetic message admitted there reached the '
                'same execution\'s next model request without starting a new turn',
    }[route]
    observed = {candidate: seen[1] for candidate, seen in homes_seen.items()}
    observed['other_home_evidence'] = evidence(homes_seen['instruction' if route == 'synthetic' else 'synthetic'][0])
    return record('post-route', home, outcome='measured', finding=describe + '.',
                  expected='the candidate whose marker reaches the request after the tool result with no further turn',
                  observed=observed, command='opencode run with the measuring plugin\'s post_route option', route=route,
                  works=works)


# ---- an empty instruction entry after a non-empty one


def measure_empty_instruction() -> Path:
    marker = 'PROBE-EMPTY-NONEMPTY-MARKER'
    script = {'main': [{'text': 'first-done'}, {'text': 'second-done'}, {'text': 'third-done'}]}
    home = open_home('empty-instruction', script, {'prompt_entries': [marker]})
    run(home, 'run-1-put', f'{MAIN} first prompt')
    set_probe(home, prompt_entries=[''])
    run(home, 'run-2-empty', 'second prompt', '--continue')
    set_probe(home)
    run(home, 'run-3-plain', 'third prompt', '--continue')
    log = live.finish(home)
    requests = agent_requests(log)
    by_step = {entry.get('step_index'): entry['body'] for entry in requests}
    seen = {f'request_{step}': {'marker_at': where(body, marker), 'marker_in_system': system_holds(body, marker)}
            for step, body in sorted(by_step.items(), key=lambda item: item[0] if item[0] is not None else -1)}
    first, second, third = (by_step.get(i) for i in (0, 1, 2))
    ok = first is not None and second is not None and third is not None and system_holds(first, marker)
    stays = ok and (system_holds(second, marker) or system_holds(third, marker))
    updates = [place for body in (second, third) if body for place in where(body, 'probe.entry')
               if place['role'] != 'system']
    if not ok:
        outcome, finding = 'lost', 'the run did not give the three requests the measurement reads, so it is unmeasured.'
    elif stays:
        outcome, finding = 'measured', ('after an instruction entry was put empty, its earlier text stayed in the '
                                        'system prompt of the later requests, so a withdrawn context stays until the '
                                        'session ends.')
    else:
        outcome, finding = 'measured', ('after an instruction entry was put empty, its earlier text left the system '
                                        'prompt of the later requests.')
    observed = {**seen, 'update_messages': updates, 'block_stays': stays, 'runs': home.runs}
    return record('empty-instruction', home, outcome=outcome, finding=finding,
                  expected='whether the non-empty text leaves the system prompt once the entry is put empty',
                  observed=observed, command='three opencode runs of one session, the entry put, put empty, left',
                  block_stays=stays)


# ---- automatic compaction by threshold


def measure_auto_compaction(limit: int = 6000, buffer: str = '50%') -> Path:
    script = {'main': [{'tool': 'shell', 'args': {'command': 'echo probe-auto-1'}},
                       {'tool': 'shell', 'args': {'command': 'echo probe-auto-2'}},
                       {'tool': 'shell', 'args': {'command': 'echo probe-auto-3'}}, {'text': 'auto-done'}],
              'after': [{'tool': 'shell', 'args': {'command': 'echo probe-after-1'}}, {'text': 'after-done'}]}
    model = {'name': 'Stub Model', 'limit': {'context': limit, 'output': 512}}
    extra = {'compaction': {'auto': True, 'buffer': buffer}}
    home = open_home('auto-compaction', script, {}, config_extra=extra, after='after')
    home.config['providers']['stub']['models']['stub-model'] = model
    write_config(home)
    run(home, 'run', f'{MAIN} Run the scripted tool calls.')
    log = live.finish(home)
    seen = events(home)
    compaction = [e for e in seen if e['kind'] == 'event' and 'compaction' in str((e['data'] or {}).get('type'))]
    ended = [e for e in compaction if str(e['data'].get('type')).endswith('compaction.ended')]
    started = [e for e in compaction if str(e['data'].get('type')).endswith('compaction.started')]
    summaries = [entry for entry in log if entry.get('decision') == 'summary']
    reasons = sorted({str((e['data'].get('data') or {}).get('reason')) for e in compaction})
    auto = any((e['data'].get('data') or {}).get('reason') in ('auto', 'overflow') for e in ended)
    if auto:
        outcome = 'measured'
        finding = (f'with compaction set to auto and a buffer of {buffer}, opencode compacted the session by threshold '
                   'and session.compaction.ended reached the plugin.')
    elif started or summaries:
        outcome = 'measured'
        finding = ('opencode started an automatic compaction by threshold, and session.compaction.ended with an '
                   'automatic reason did not reach the plugin.')
    else:
        outcome = 'lost'
        finding = (f'no automatic compaction ran with a context limit of {limit} tokens and a buffer of {buffer}, so '
                   'whether session.compaction.ended fires for it stays unmeasured.')
    observed = {'compaction_events': [e['data'] for e in compaction], 'reasons': reasons, 'ended': len(ended),
                'summary_requests': len(summaries), 'hook_compaction': [e for e in seen if e['kind'] == 'hook.compaction'],
                'requests': [{'step_index': e.get('step_index'), 'decision': e.get('decision'),
                              'conversation': e.get('conversation')} for e in agent_requests(log)],
                'runs': home.runs}
    return record('auto-compaction', home, outcome=outcome, finding=finding,
                  expected='session.compaction.ended with an automatic reason after the context passes the threshold',
                  observed=observed, command=f'opencode run with compaction auto, buffer {buffer}, context {limit}',
                  compaction={'auto': True, 'buffer': buffer, 'context_limit': limit})


# ---- two tool calls in one step


def measure_two_calls() -> Path:
    first, second = 'sleep 3; echo probe-first', 'echo probe-second'
    script = {'main': [{'calls': [{'tool': 'shell', 'args': {'command': first}},
                                  {'tool': 'shell', 'args': {'command': second}}]}, {'text': 'two-done'}]}
    home = open_home('two-calls', script, {})
    run(home, 'run', f'{MAIN} Run the scripted tool calls.')
    live.finish(home)
    seen = events(home)
    befores = [e for e in seen if e['kind'] == 'hook.execute.before' and e['data'].get('tool') == 'shell']
    afters = [e for e in seen if e['kind'] == 'hook.execute.after' and e['data'].get('tool') == 'shell']
    contexts = [e for e in seen if e['kind'] == 'hook.context']
    response_order = ['call_tf_main_0_0', 'call_tf_main_0_1']
    before_order = [e['data'].get('id') for e in befores]
    after_order = [e['data'].get('id') for e in afters]
    message_ids = sorted({str(e['data'].get('messageID')) for e in befores + afters})
    later_context = [c for c in contexts if afters and c['seq'] > max(a['seq'] for a in afters)]
    before_context = bool(afters) and bool(later_context) and all(
        a['seq'] < later_context[0]['seq'] for a in afters)
    order = 'model-order' if before_order == response_order else 'other'
    ran = len(befores) == 2 and len(afters) == 2
    if ran:
        outcome = 'measured'
        finding = (f'two calls of one response shared {"one messageID" if len(message_ids) == 1 else "different messageIDs"}, '
                   f'both execute.after came {"before" if before_context else "not all before"} the next context hook, '
                   f'and their execute.before order was {"the response\'s order" if order == "model-order" else "not the response\'s order"}.')
    else:
        outcome, finding = 'lost', 'the two calls of one response did not both run, so the step is unmeasured.'
    observed = {'response_order': response_order, 'execute_before_order': before_order,
                'execute_after_order': after_order, 'message_ids': message_ids,
                'every_after_before_next_context': before_context,
                'events': [{'seq': e['seq'], 'kind': e['kind'], 'id': e['data'].get('id'),
                            'messageID': e['data'].get('messageID')} for e in befores + afters + contexts],
                'runs': home.runs}
    return record('two-calls', home, outcome=outcome, finding=finding,
                  expected='both calls share one messageID, both execute.after precede the next context hook, and '
                           'their execute.before order is read against the response\'s order',
                  observed=observed, command='opencode run with one response holding two shell calls', order=order,
                  shared_message_id=len(message_ids) == 1, after_before_context=before_context)


MEASUREMENTS = {'post-route': measure_post_route, 'empty-instruction': measure_empty_instruction,
                'auto-compaction': measure_auto_compaction, 'two-calls': measure_two_calls}


def main(argv: list[str]) -> int:
    names = argv or list(MEASUREMENTS)
    unknown = [name for name in names if name not in MEASUREMENTS]
    if unknown:
        print(f'unknown measurement: {", ".join(unknown)}', file=sys.stderr)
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
                written.append(MEASUREMENTS[name]())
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
        data = json.loads(path.read_text(encoding='utf-8'))
        print(f'{live.rel(path)}: {data["outcome"]}: {data["finding"]}')
    return 1 if failing else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
