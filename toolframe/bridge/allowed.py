"""The list of hook entries the opencode adapter may run, and its check.

`python -m toolframe.bridge.allowed --check` (or `python allowed.py --check` in a copy of the bridge folder) reads
`allowed/opencode.toml`, the parity records under `allowed/parity/` and the adapter's files, all relative to this
module's own folder, so a copy of the bridge folder checks itself. It exits non-zero, naming each problem, when:

- a row's `parity_record` is not its own record's name, the entry id with `/` read as `--` and `.json` added, or
  that name is not one plain file name on both path styles (it holds a slash, a backslash or a colon, or is `.`
  or `..`);
- a row's parity record is absent, lacks a field the records carry, or did not pass;
- a row's `types` are not a non-empty list of the profiles the type table names for its record's opencode version
  (or, for a UserPromptSubmit row, not the empty list), or its record's `table_row` does not name the type table's
  row for that version, or the table has no row for it; a `table_row` names the row either by its version label (the
  row's `opencode` key, a string) or as a table equal to the whole row;
- a row's record names a plugin, plugin version or hooks digest other than the row's;
- the rows' records disagree among themselves on the craft-collection SHA, the opencode version or the adapter digest;
- the adapter's files no longer hash to the records' adapter digest, or one of them is absent, which leaves the digest
  unreadable.

With no row it prints that the list is empty and exits 0.

The adapter digest is taken by the hooks digest's rule (each file's path relative to this folder, a NUL byte, its
bytes with CRLF read as LF, a NUL byte, in path order) over every file that shapes a payload or a decision:
`ADAPTER_FILES`.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADAPTER_FILES = ('runner.py', 'payload.py', 'entries.py', 'shell_rule.py', 'canary.py', 'tables/opencode.toml',
                 'opencode/index.js')
LIST = Path('allowed') / 'opencode.toml'
TABLE = Path('tables') / 'opencode.toml'
PARITY = Path('allowed') / 'parity'
COUNTS = ('calls', 'equal', 'listed', 'skip_file_tool', 'skip_unreadable', 'skip_no_session', 'skip_background',
          'skip_foreign_tool')
RECORD_FIELDS = ('craft_collection_sha', 'plugin', 'plugin_version', 'hooks_digest', 'opencode_version', 'table_row',
                 'adapter_digest', 'counts', 'listed_rows', 'elapsed_s', 'verdict')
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
    if row['event'] == 'UserPromptSubmit':
        if types != []:
            problems.append(f'{where}: a UserPromptSubmit row has types {types}, where it must have none')
    elif not types or not all(isinstance(t, str) and t in profiles for t in types):
        problems.append(f'{where}: its types {types} are not a non-empty list of the profiles the type table '
                        f'names for opencode {version} ({", ".join(sorted(profiles))})')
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
