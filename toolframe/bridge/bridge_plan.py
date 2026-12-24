"""The plan: which listed hook entries run, per event and type, built from the plugin roots, the list and the type
table.

- The options file holds the plugin's own options (see `runner.py`); `load_options` reads it and checks the three
  the runner needs.
- `test_options` names the test-only options that are set, which the plan, every log line and `status` show.
- `build_plan` reads the roots, their versions and hooks digests, the list and the type table, and answers with the
  entries that will run per event and type, the watched types, the known tools of the running opencode version, the
  losses (every entry of a plugin with no row, of a version with no row, or not on the list, and a listed entry of
  an event the adapter does not carry) and the refusals (the types watched by a listed plugin whose digest
  differs). A plugin root with no hooks file has no entries: with no row for its name and version the plan writes
  nothing for it; with rows, its digest reads `no hooks file` and the types those rows watch are refused.

- Which planned entries a call runs (`chosen`): PreToolUse and PostToolUse entries by the call's type;
  UserPromptSubmit, Stop and PostToolBatch entries by their event alone, since their rows write `types = []`;
  SessionStart entries by their event and the session start's source, an entry running when its matcher covers the
  source as Claude Code reads a matcher (`entries.matcher_covers`, shared with the parity replay); an entry whose
  matcher cannot be read never runs and is a loss with the reason.
- A UserPromptSubmit row's `marks_session` (true or absent) says whether the entry's failure leaves the session's
  prompt mark: only such an entry's state is read by a listed PreToolUse entry.

Standard library only; imported by the runner's modules as a sibling module.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import entries

HERE = Path(__file__).resolve().parent
TABLE = HERE / 'tables' / 'opencode.toml'
# The events whose entries the adapter runs; a listed entry of any other event is written as a loss.
CARRIED = ('PreToolUse', 'PostToolUse', 'UserPromptSubmit', 'SessionStart', 'Stop', 'PostToolBatch')
# The events whose entries a call picks by event alone (and SessionStart's by source), never by type.
BY_EVENT = ('UserPromptSubmit', 'SessionStart', 'Stop', 'PostToolBatch')


def load_options(path: str) -> dict:
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise entries.ReadError(f'the options file {path} cannot be read: {error}') from error
    if not isinstance(options, dict):
        raise entries.ReadError(f'the options file {path} holds no object')
    roots = options.get('plugin_roots')
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        raise entries.ReadError('the option plugin_roots is not a list of folders')
    for name in ('data_folder', 'allowed_list'):
        if not isinstance(options.get(name), str) or not options[name]:
            raise entries.ReadError(f'the option {name} is not set')
    return options


def test_options(options: dict) -> dict:
    found = {}
    value = options.get('test_default_timeout_s')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        found['test_default_timeout_s'] = value
    if options.get('test_control') is True:
        found['test_control'] = True
    if options.get('test_no_launcher') is True:
        found['test_no_launcher'] = True
    margin = options.get('test_margin_s')
    if isinstance(margin, (int, float)) and not isinstance(margin, bool) and 0 < margin < float('inf'):
        found['test_margin_s'] = margin
    return found


def table_row(version: object) -> dict | None:
    data = tomllib.loads(TABLE.read_text(encoding='utf-8'))
    if data.get('schema') != 1:
        raise entries.ReadError(f'the type table {TABLE.name} is not of schema 1')
    for row in data.get('version', []):
        if isinstance(version, str) and row.get('opencode') == version:
            return row
    return None


@dataclass
class Runnable:
    entry: entries.Entry
    plugin: entries.Plugin
    types: list
    timeout_s: float
    marks_session: bool = False


def source_matches(matcher: object, source: object) -> bool:
    """Whether a SessionStart entry's matcher takes the session start's source, read as Claude Code reads a matcher
    (`entries.matcher_covers`, the function the parity replay uses); a matcher that cannot be read takes none."""
    covered, problem = entries.matcher_covers(matcher, source)
    return covered and problem is None


def picks(event: str, matcher: object, types: list, event_name: str, kind: str | None,
          source: str | None = None) -> bool:
    """Whether an entry of `event`, with its matcher and its row's types, runs for a call of `event_name`."""
    if event != event_name:
        return False
    if event_name == 'SessionStart':
        return source_matches(matcher, source)
    if event_name in BY_EVENT:
        return True
    return kind is not None and kind in types


@dataclass
class Plan:
    ok: bool = True
    error: str = ''
    version: object = None
    version_source: object = None
    row: dict | None = None
    runnable: list = field(default_factory=list)
    losses: list = field(default_factory=list)
    refusals: list = field(default_factory=list)
    unrun: list = field(default_factory=list)  # (event, types) of listed rows that do not run: digest differs
    unrun_rows: list = field(default_factory=list)  # the same rows whole
    tests: dict = field(default_factory=dict)

    @property
    def watched(self) -> list:
        found = []
        for types in [r.types for r in self.runnable] + [r['types'] for r in self.refusals]:
            for name in types:
                if name not in found:
                    found.append(name)
        return found

    @property
    def known(self) -> list:
        return list(self.row.get('known', [])) if self.row else []

    @property
    def typed(self) -> dict:
        return dict(self.row.get('typed', {})) if self.row else {}

    @property
    def unfilled(self) -> list:
        filled = {spec.get('profile') for spec in self.typed.values()}
        return [name for name in self.watched if name not in filled]

    def type_of(self, tool: object) -> str | None:
        spec = self.typed.get(tool) if isinstance(tool, str) else None
        return spec.get('profile') if spec else None

    def chosen(self, event_name: str, kind: str | None, source: str | None = None) -> list:
        """The planned entries a call of `event_name` runs (see the module's docstring)."""
        return [r for r in self.runnable if picks(r.entry.event, r.entry.matcher, r.types, event_name, kind, source)]

    def unrun_for(self, event_name: str, kind: str | None, source: str | None = None) -> list:
        """The listed rows of `event_name` that would have run for this call but do not (their digest differs)."""
        return [row for row in self.unrun_rows
                if picks(row['event'], row.get('matcher', ''), row['types'], event_name, kind, source)]

    def answer(self) -> dict:
        return {
            'ok': self.ok,
            'harness_version': self.version,
            'harness_version_source': self.version_source,
            'entries': [{'entry': r.entry.id, 'event': r.entry.event, 'types': list(r.types),
                         'timeout_s': r.timeout_s} for r in self.runnable],
            'watched_types': self.watched,
            'known_tools': self.known,
            'unfilled_watched_types': self.unfilled,
            'losses': self.losses,
            'refusals': self.refusals,
            'test_options': self.tests,
            **({'error': self.error} if not self.ok else {}),
        }


def jobs_of(chosen: list, data: Path, body: dict, cwd: object) -> list[dict]:
    """The runner's jobs (the keyword arguments of `entries.run_entry`) for the chosen entries of one call: the
    payload on stdin, the runner's environment, the agent folder as the working folder when it exists, and each
    plugin's data folder under `<data_folder>/plugins/`."""
    text = json.dumps(body).encode('utf-8')
    env = dict(os.environ)
    process_cwd = cwd if isinstance(cwd, str) and Path(cwd).is_dir() else None
    return [{'entry': r.entry, 'root': r.plugin.root, 'data': Path(data) / 'plugins' / r.plugin.name, 'payload': text,
             'env': env, 'cwd': process_cwd, 'timeout_s': r.timeout_s} for r in chosen]


def entry_timeout(entry: entries.Entry, tests: dict) -> float:
    if entry.timeout is not None:
        return entry.timeout
    return tests.get('test_default_timeout_s', entries.DEFAULT_TIMEOUT_S)


NO_HOOKS_FILE = 'no hooks file'


def refuse(plan: Plan, plugin: entries.Plugin, listed: list[dict], listed_digest: str, digest: str,
           control: bool) -> None:
    """A digest refusal for the types a listed plugin's rows watch; outside test control their entries go unrun."""
    types: list = []
    for row in listed:
        types += [name for name in row['types'] if name not in types]
    plan.refusals.append({'plugin': plugin.name, 'version': plugin.version, 'digest': digest,
                          'listed_digest': listed_digest, 'types': types})
    if not control:
        plan.unrun += [(row['event'], list(row['types'])) for row in listed]
        plan.unrun_rows += [dict(row) for row in listed]


def build_plan(options: dict, version: object, version_source: object) -> Plan:
    tests = test_options(options)
    plan = Plan(version=version, version_source=version_source, tests=tests)
    control = tests.get('test_control', False)
    try:
        plan.row = table_row(version)
        rows = entries.read_list(Path(options['allowed_list']))
        plugins = [entries.read_plugin(Path(root)) for root in options['plugin_roots']]
    except (entries.ReadError, OSError, ValueError) as error:
        plan.ok, plan.error = False, str(error)
        return plan
    for plugin in plugins:
        named = [row for row in rows if row['plugin'] == plugin.name]
        listed = [row for row in named if row['plugin_version'] == plugin.version]
        if plugin.digest is None:
            # No hooks file. With no row for this name and version there is nothing to judge; with rows, the files
            # they were admitted for are gone, so the types they watch are refused like any other digest change.
            if listed:
                refuse(plan, plugin, listed, listed[0]['hooks_digest'], NO_HOOKS_FILE, control)
            continue

        def lose(entry: entries.Entry, why: str) -> None:
            plan.losses.append({'plugin': plugin.name, 'version': plugin.version, 'entry': entry.id, 'why': why})

        if not named:
            for entry in plugin.entries:
                lose(entry, 'the plugin has no row on the list')
            continue
        if not listed:
            versions = sorted({row['plugin_version'] for row in named})
            for entry in plugin.entries:
                lose(entry, f'version {plugin.version} has no row on the list (rows name {", ".join(versions)})')
            continue
        differs = [row for row in listed if row['hooks_digest'] != plugin.digest]
        if differs:
            refuse(plan, plugin, listed, differs[0]['hooks_digest'], plugin.digest, control)
        for entry in plugin.entries:
            row = next((row for row in listed if entries.row_matches(row, entry)), None)
            if row is None:
                lose(entry, 'not on the list')
            elif entry.event not in CARRIED:
                lose(entry, f'the adapter does not run {entry.event} entries yet')
            elif entry.event == 'SessionStart' and entries.matcher_covers(entry.matcher, 'startup')[1]:
                lose(entry, f'it never runs: {entries.matcher_covers(entry.matcher, "startup")[1]}')
            elif not differs or control:
                plan.runnable.append(Runnable(entry, plugin, list(row['types']), entry_timeout(entry, tests),
                                              row.get('marks_session') is True))
    return plan
