"""The adapter's status report, for a person to read: `runner.py status --options <file>`.

It prints the plan's entries and losses, the digest refusals, the unknown tools the log holds, the MCP servers the
last content delivery left out, the refusals by failure, and the last decision of each entry (its ending on the last
call it ran); each test-only option that is set appears on its own line as `test option: <name> = <value>`,
`test_no_launcher` among them.

`run` builds the report from the options file, the last plan's version, the log and the kept adapter commit, and
appends its own log line. Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import bridge_plan
import datafolder
import entries


def run(options_path: str) -> str:
    try:
        options = bridge_plan.load_options(options_path)
    except entries.ReadError as error:
        return f'toolframe bridge status\nthe options cannot be read: {error}\n'
    data = Path(options['data_folder'])
    last = datafolder.read_last_plan(data)
    plan = bridge_plan.build_plan(options, last.get('harness_version'), last.get('harness_version_source'))
    text = render(plan.answer(), datafolder.read_log(data), options_path=options_path, planned=bool(last),
                  adapter=datafolder.read_adapter(data))
    datafolder.append_log(data, {'time': datafolder.now(), 'source': 'runner', 'command': 'status',
                                 'native_session_id': None, 'root_session_id': None, 'root_lookup': None,
                                 'call_id': None, 'tool': None, 'type': None, 'entries': [], 'decision': None,
                                 'losses': plan.losses, 'refusals': [], 'test_options': plan.tests})
    return text


# The loss the plugin's content delivery writes for each MCP server the launcher's option leaves out.
MCP_LEFT_OUT = re.compile(r"^the MCP server (\S+) of (\S+) is left out: the launcher's option mcp_servers ")


def _items(line: dict, key: str) -> list:
    """The list a log line holds under `key`; empty when what it holds there is no list."""
    value = line.get(key)
    return value if isinstance(value, list) else []


def mcp_left_out(log: list[dict]) -> list[tuple[str, str]]:
    """(server, plugin) for each MCP server the last plugin `content` line of the log records as left out."""
    last = next((line for line in reversed(log)
                 if line.get('source') == 'plugin' and line.get('command') == 'content'), None)
    found = []
    for loss in _items(last or {}, 'losses'):
        match = MCP_LEFT_OUT.match(loss) if isinstance(loss, str) else None
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def render(plan: dict, log: list[dict], *, options_path: str, planned: bool, adapter: str | None) -> str:
    out = ['toolframe bridge status', f'options: {options_path}']
    if planned:
        out.append(f'opencode version: {plan.get("harness_version")} '
                   f'(read from {plan.get("harness_version_source")})')
    else:
        out.append('opencode version: no plan has been made yet')
    out.append(f'adapter commit: {adapter or "unreadable"}')
    for name, value in sorted((plan.get('test_options') or {}).items()):
        out.append(f'test option: {name} = {json.dumps(value)}')
    if not plan.get('ok', False):
        out.append(f'the plan fails, so every call is refused: {plan.get("error")}')

    out.append('')
    out.append('entries that run:')
    for entry in plan.get('entries', []):
        types = ', '.join(entry['types']) or 'every prompt'
        out.append(f'  {entry["entry"]} ({entry["event"]}; types: {types}; timeout {entry["timeout_s"]:g} s)')
    if not plan.get('entries'):
        out.append('  none')
    out.append(f'watched types: {", ".join(plan.get("watched_types", [])) or "none"}')
    unfilled = plan.get('unfilled_watched_types', [])
    if unfilled:
        out.append(f'watched types no known tool fills (every call refused): {", ".join(unfilled)}')

    out.append('')
    out.append('losses (entries that do not run):')
    for loss in plan.get('losses', []):
        out.append(f'  {loss["entry"]} ({loss["plugin"]} {loss["version"]}): {loss["why"]}')
    if not plan.get('losses'):
        out.append('  none')

    out.append('')
    out.append('refusals by digest (listed plugins whose hooks files differ from their rows):')
    for refusal in plan.get('refusals', []):
        out.append(f'  {refusal["plugin"]}: digest {refusal["digest"]}, types {", ".join(refusal["types"])}')
    if not plan.get('refusals'):
        out.append('  none')

    unknown: dict[str, int] = {}
    failures: dict[str, list] = {}
    last: dict[str, tuple] = {}
    for line in log:
        if line.get('source') == 'plugin' and line.get('command') == 'unknown-tool':
            unknown[str(line.get('tool'))] = unknown.get(str(line.get('tool')), 0) + 1
        for ending in _items(line, 'entries'):
            if not isinstance(ending, dict) or not isinstance(ending.get('entry'), str):
                continue
            last[ending['entry']] = (ending.get('ending'), line.get('time'), line.get('command'))
            if ending.get('ending') == 'failure':
                failures.setdefault(ending['entry'], []).append(ending)

    out.append('')
    out.append('unknown tools in the log:')
    for tool, count in sorted(unknown.items()):
        out.append(f'  {tool}: {count} call{"s" if count != 1 else ""}')
    if not unknown:
        out.append('  none')

    out.append('')
    out.append("MCP servers left out (the launcher's option mcp_servers does not name them, so opencode denies them):")
    left_out = mcp_left_out(log)
    for server, plugin in left_out:
        out.append(f'  {server} ({plugin})')
    if not left_out:
        out.append('  none')

    out.append('')
    out.append('refusals by failure:')
    for entry, seen in sorted(failures.items()):
        latest = seen[-1]
        out.append(f'  {entry}: {len(seen)} failure{"s" if len(seen) != 1 else ""} '
                   f'(last: {latest.get("cause")}, {latest.get("reason")})')
    if not failures:
        out.append('  none')

    out.append('')
    out.append('last decision per entry (its ending on the last call it ran):')
    for entry, (ending, time, command) in sorted(last.items()):
        out.append(f'  {entry}: {ending} (at {time}, {command})')
    if not last:
        out.append('  none')
    return '\n'.join(out) + '\n'
