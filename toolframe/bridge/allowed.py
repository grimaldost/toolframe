"""The list of hook entries the opencode adapter may run, and its check.

`python -m toolframe.bridge.allowed --check` (or `python allowed.py --check` in a copy of the bridge folder) reads
`allowed/opencode.toml`, the parity records under `allowed/parity/` and the adapter's files, all relative to this
module's own folder, so a copy of the bridge folder checks itself. It exits non-zero, naming each problem, when:

- a row's `parity_record` is not its own record's name, the entry id with `/` read as `--` and `.json` added, or
  that name is not one plain file name on both path styles (it holds a slash, a backslash or a colon, or is `.`
  or `..`);
- a row's parity record is absent, lacks a field the records carry, or did not pass;
- a row's `types` are not a non-empty list of the profiles the type table names for its record's opencode version
  (or, for a UserPromptSubmit, SessionStart, Stop or PostToolBatch row, which the plan picks by event, not the empty
  list), or its record's `table_row` does not name the type table's row for that version, or the table has no row for
  it; a `table_row` names the row either by its version label (the row's `opencode` key, a string) or as a table equal
  to the whole row;
- a row's `parity_classes` are not a non-empty list drawn from `decision`, `output` and `state`, each once and in that
  order, or differ from its record's;
- a row's `marks_session` is not a boolean, or is true on a row other than a UserPromptSubmit row;
- a row names an `acceptance_check` and its record's `acceptance_check` is not `{"name": <that name>, "record": <a
  live record>}`, or a record carries an acceptance check its row does not name. The live record is named by its file
  name, an acceptance task's guard cell `t1-` or `t2-guard-opencode-<name>[--<rep>].json` (a mutation record does not
  count); when `TOOLFRAME_RECORDS` names a records folder, the folder must hold a file of that name that is not marked
  `live: false` and, when it records both, whose `observed` equals its `expected`;
- a row's record names a plugin, plugin version or hooks digest other than the row's;
- the rows' records disagree among themselves on the craft-collection SHA, the opencode version or the adapter digest;
- the adapter's files no longer hash to the records' adapter digest, or one of them is absent, which leaves the digest
  unreadable.

With no row it prints that the list is empty and exits 0.

The adapter digest is taken by the hooks digest's rule (each file's path relative to this folder, a NUL byte, its
bytes with CRLF read as LF, a NUL byte, in path order) over every file that shapes a payload or a decision:
`ADAPTER_FILES`, listed by hand. They are every Python module the runner loads (its imports, absolute and relative,
followed through this folder), the tables it reads (`DATA_FILES`), and every JavaScript module the plugin's
`opencode/index.js` loads (its relative ES module imports, followed through `opencode/`). `loaded_files` reads that
set from the code and `module_graph_problems` names a loaded file the list lacks and a listed file nothing loads.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADAPTER_FILES = (
    'runner.py', 'bridge_plan.py', 'datafolder.py', 'entries.py', 'payload.py', 'shell_rule.py', 'canary.py',
    'patch_text.py', 'paths.py',
    'guard/__init__.py', 'guard/code.py', 'guard/env_files.py', 'guard/gitread.py', 'guard/lexers.py', 'guard/rules.py',
    'guard/shell.py',
    'status.py', 'content.py', 'events/__init__.py', 'events/shared.py', 'events/pre.py', 'events/post.py',
    'events/prompt.py',
    'events/session_start.py', 'events/stop.py', 'events/batch.py', 'tables/opencode.toml',
    'opencode/index.js', 'opencode/content.js', 'opencode/lib/runner_call.js', 'opencode/lib/roots.js',
    'opencode/lib/launch.js', 'opencode/events/pre.js', 'opencode/events/post.js', 'opencode/events/prompt.js',
    'opencode/events/session.js', 'opencode/events/idle.js', 'opencode/events/context.js',
    'opencode/events/batch.js',
)
# Files the runner reads that no import names.
DATA_FILES = ('tables/opencode.toml',)
JS_IMPORT = re.compile(r'''(?:^|[\s;])(?:import|export)\s(?:[^'";]*?\sfrom\s)?\s*['"]([^'"]+)['"]'''
                       r'''|\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)''', re.MULTILINE)
LIST = Path('allowed') / 'opencode.toml'
TABLE = Path('tables') / 'opencode.toml'
PARITY = Path('allowed') / 'parity'
COUNTS = ('calls', 'equal', 'listed', 'skip_file_tool', 'skip_unreadable', 'skip_no_session', 'skip_background',
          'skip_foreign_tool')
RECORD_FIELDS = ('craft_collection_sha', 'plugin', 'plugin_version', 'hooks_digest', 'opencode_version', 'table_row',
                 'adapter_digest', 'counts', 'listed_rows', 'elapsed_s', 'parity_classes', 'verdict')
CLASS_ORDER = ('decision', 'output', 'state')
# The events whose rows the plan picks by event, never by type: their rows carry no types.
UNTYPED_EVENTS = ('UserPromptSubmit', 'SessionStart', 'Stop', 'PostToolBatch')
SHARED = ('craft_collection_sha', 'opencode_version', 'adapter_digest')


def _entries(folder: Path):
    """The `entries` module of the bridge folder `folder`, loaded from its file, so a copy uses its own."""
    spec = importlib.util.spec_from_file_location(f'_toolframe_bridge_entries_{abs(hash(str(folder)))}',
                                                  folder / 'entries.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


def adapter_digest(folder: Path = HERE) -> str | None:
    """The adapter digest of the bridge folder, or None when one of its files is absent."""
    folder = Path(folder)
    if any(not (folder / name).is_file() for name in ADAPTER_FILES):
        return None
    return _entries(folder).digest(folder, list(ADAPTER_FILES))


def _resolve(base: Path, parts: list[str]) -> tuple[list[Path], Path | None]:
    """The files that importing the dotted `parts` from the folder `base` loads (each package's `__init__.py` on the
    way, and the module), and the package folder the last part names, or None when it names a module or nothing."""
    found, here = [], base
    for part in parts:
        package, module = here / part / '__init__.py', here / f'{part}.py'
        if package.is_file():
            found.append(package)
            here = here / part
        else:
            if module.is_file():
                found.append(module)
            return found, None
    return found, here


def _python_imports(folder: Path, path: Path) -> list[Path]:
    """The bridge folder's files that `path` imports, anywhere in its tree: absolute imports resolve against the
    bridge folder, which the runner puts first on its path, and relative ones against the importing package."""
    found: list[Path] = []
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found += _resolve(folder, alias.name.split('.'))[0]
        elif isinstance(node, ast.ImportFrom):
            base = folder
            if node.level:
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
            parts = node.module.split('.') if node.module else []
            files, package = _resolve(base, parts) if parts else ([], base)
            found += files
            if package is not None:
                for alias in node.names:
                    found += _resolve(package, [alias.name])[0]
    return [p.resolve() for p in found if folder in p.resolve().parents]


def _js_imports(folder: Path, path: Path) -> list[Path]:
    found = []
    for match in JS_IMPORT.finditer(path.read_text(encoding='utf-8')):
        spec = match.group(1) or match.group(2)
        if spec.startswith(('./', '../')):
            target = (path.parent / spec).resolve()
            if (folder / 'opencode') in target.parents and target.is_file():
                found.append(target)
    return found


def loaded_files(folder: Path = HERE) -> list[str]:
    """The files the runner and the plugin load, read from the code: `runner.py` and the Python modules it imports
    from the bridge folder, transitively; `DATA_FILES`; `opencode/index.js` and the JavaScript modules it imports
    from `opencode/`, transitively. Sorted POSIX paths relative to the bridge folder."""
    folder = Path(folder).resolve()
    seen: set[Path] = set()
    for start, reader in ((folder / 'runner.py', _python_imports), (folder / 'opencode' / 'index.js', _js_imports)):
        if not start.is_file():
            continue
        todo = [start]
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            todo += reader(folder, path)
    seen |= {folder / name for name in DATA_FILES if (folder / name).is_file()}
    return sorted(path.relative_to(folder).as_posix() for path in seen)


def module_graph_problems(folder: Path = HERE, listed: tuple = ADAPTER_FILES) -> list[str]:
    """A file the runner or the plugin loads that `ADAPTER_FILES` does not list, and a listed file nothing loads."""
    loaded = set(loaded_files(folder))
    problems = [f'{name} is loaded by the runner or the plugin and is not in ADAPTER_FILES'
                for name in sorted(loaded - set(listed))]
    problems += [f'{name} is in ADAPTER_FILES and nothing the runner or the plugin loads imports it'
                 for name in sorted(set(listed) - loaded)]
    return problems


def _table_problems(where: str, name: str, row: dict, record: dict, table_rows: dict) -> list[str]:
    """A row's types and its record's table row, read against the type table's row for the record's version.

    The record's `table_row` names that row when it is the row's version label or a table equal to the whole row.
    """
    version = record['opencode_version']
    wanted = table_rows.get(version)
    if wanted is None:
        return [f'{where}: the type table has no row for opencode {version}, which its parity record {name} names']
    problems = []
    named = record['table_row']
    by_label = isinstance(named, str) and named == wanted.get('opencode')
    by_row = isinstance(named, dict) and named == wanted
    if not (by_label or by_row):
        problems.append(f'{where}: its parity record {name} holds a table_row that is not the type table\'s row for '
                        f'opencode {version}')
    profiles = {spec.get('profile') for spec in wanted.get('typed', {}).values() if isinstance(spec, dict)}
    types = row['types']
    if row['event'] in UNTYPED_EVENTS:
        if types != []:
            problems.append(f'{where}: a {row["event"]} row has types {types}, where it must have none')
    elif not types or not all(isinstance(t, str) and t in profiles for t in types):
        problems.append(f'{where}: its types {types} are not a non-empty list of the profiles the type table '
                        f'names for opencode {version} ({", ".join(sorted(profiles))})')
    return problems


def _live_problem(name: str, cited: object) -> str | None:
    """Why `cited` names no live record of the acceptance check `name`, or None."""
    if not isinstance(cited, str) or not cited:
        return 'names no live record'
    form = rf'(?:t1|t2)-guard-opencode-{re.escape(name)}(--[^/\\]+)?\.json'
    if not re.fullmatch(form, cited) or '-mutation' in cited:
        return f'names {cited!r}, which is not the file name of a live record of the check {name}'
    root = os.environ.get('TOOLFRAME_RECORDS')
    if not (root and Path(root).is_dir()):
        return None
    held = []
    for path in Path(root).rglob(cited):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = None
        held.append(data)
    if not held:
        return f'names {cited!r}, which the records folder does not hold'
    if not any(isinstance(data, dict) and data.get('live') is not False and data.get('verdict', 'pass') == 'pass'
               and not ('expected' in data and 'observed' in data and data['expected'] != data['observed'])
               for data in held):
        return f'names {cited!r}, which the records folder holds marked live: false, with a verdict other than pass '\
               'or with observed unlike expected'
    return None


def _class_problems(where: str, name: str, row: dict, record: dict) -> list[str]:
    """A row's parity classes, session mark and acceptance check, read against its record."""
    problems = []
    classes = row.get('parity_classes')
    if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c in CLASS_ORDER for c in classes)
            and len(set(classes)) == len(classes) and classes == sorted(classes, key=CLASS_ORDER.index)):
        problems.append(f'{where}: its parity_classes {classes!r} are not a non-empty list drawn from '
                        f'{", ".join(CLASS_ORDER)}, each once and in that order')
    elif record.get('parity_classes') != classes:
        problems.append(f'{where}: its parity record {name} names parity_classes {record.get("parity_classes")!r}, the '
                        f'row {classes!r}')
    marks = row.get('marks_session')
    if not isinstance(marks, bool):
        problems.append(f'{where}: its marks_session {marks!r} is not a boolean')
    elif marks and row['event'] != 'UserPromptSubmit':
        problems.append(f'{where}: marks_session is true on a {row["event"]} row; only a prompt entry marks the '
                        'session')
    wanted = row.get('acceptance_check')
    cited = record.get('acceptance_check')
    if wanted is None:
        if cited is not None:
            problems.append(f'{where}: its parity record {name} carries an acceptance_check the row does not name')
    elif not isinstance(wanted, str) or not wanted:
        problems.append(f'{where}: its acceptance_check {wanted!r} is not a check\'s name')
    elif not isinstance(cited, dict) or cited.get('name') != wanted:
        problems.append(f'{where}: its parity record {name} does not cite the acceptance_check {wanted} by name')
    else:
        why = _live_problem(wanted, cited.get('record'))
        if why:
            problems.append(f'{where}: the acceptance_check {wanted} of its parity record {name} {why}')
    return problems


def check(folder: Path = HERE) -> tuple[list[str], int]:
    """The problems found, and the number of rows read."""
    folder = Path(folder)
    rows = _entries(folder).read_list(folder / LIST)
    if not rows:
        return [], 0
    table = tomllib.loads((folder / TABLE).read_text(encoding='utf-8'))
    table_rows = {row.get('opencode'): row for row in table.get('version', []) if isinstance(row, dict)}
    problems: list[str] = []
    records: list[tuple[dict, dict]] = []
    for row in rows:
        name = row['parity_record']
        where = f'row {row["entry"]} ({row["plugin"]} {row["plugin_version"]})'
        expected = str(row['entry']).replace('/', '--') + '.json'
        if name != expected:
            problems.append(f'{where}: its parity_record {name!r} is not its own record, {expected}')
            continue
        if any(mark in name for mark in ('/', '\\', ':')) or name in ('.', '..'):
            problems.append(f'{where}: its parity_record {name!r} is not one plain file name under '
                            f'{PARITY.as_posix()}/')
            continue
        path = folder / PARITY / name
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            problems.append(f'{where}: its parity record {name} cannot be read: {error}')
            continue
        missing = [key for key in RECORD_FIELDS if key not in record]
        counts = record.get('counts')
        missing += [f'counts.{key}' for key in COUNTS if not isinstance(counts, dict) or key not in counts]
        if missing:
            problems.append(f'{where}: its parity record {name} lacks {", ".join(missing)}')
            continue
        if record['verdict'] != 'pass':
            problems.append(f'{where}: its parity record {name} has verdict {record["verdict"]!r}, not pass')
        for key in ('plugin', 'plugin_version', 'hooks_digest'):
            if record[key] != row[key]:
                problems.append(f'{where}: its parity record {name} names {key} {record[key]}, the row {row[key]}')
        problems += _table_problems(where, name, row, record, table_rows)
        problems += _class_problems(where, name, row, record)
        records.append((row, record))
    for key in SHARED:
        values = sorted({str(record[key]) for _, record in records})
        if len(values) > 1:
            named = '; '.join(f'{row["parity_record"]}: {record[key]}' for row, record in records)
            problems.append(f'the rows\' records disagree on {key}: {named}')
    absent = [name for name in ADAPTER_FILES if not (folder / name).is_file()]
    if absent:
        problems.append(f'the adapter digest is unreadable: {", ".join(absent)} is absent')
    elif records:
        current = adapter_digest(folder)
        for wanted in sorted({str(record['adapter_digest']) for _, record in records}):
            if wanted != current:
                problems.append(f'the adapter files hash to {current}, not to the records\' adapter digest {wanted}; '
                                'a change to an adapter file runs the parity test again')
    return problems, len(rows)


def main(argv: list[str]) -> int:
    if argv != ['--check']:
        print('usage: python -m toolframe.bridge.allowed --check', file=sys.stderr)
        return 2
    try:
        problems, count = check(HERE)
    except Exception as error:  # noqa: BLE001 - an unreadable list fails the check, with its cause.
        print(f'the list cannot be checked: {type(error).__name__}: {error}')
        return 1
    if count == 0 and not problems:
        print(f'the list {LIST.as_posix()} is empty: no entry may run')
        return 0
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f'ok: {count} row{"s" if count != 1 else ""}, each with a passing parity record that agrees with it')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
