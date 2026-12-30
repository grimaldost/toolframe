"""The capability matrix of the typed bridge, built from the live records: `python tools/capability_matrix.py --out
<file> [--records <folder>]`.

It writes one JSON object, `{"<plugin>": {"<capability>": {"<harness>": {"state": ..., "records": [...]}}}}`, for
every capability of `CAPABILITIES`:

- `tested`: each probe the capability names has a record that passes, and a mutation record that passes too, so the
  capability was seen working in opencode and seen gone when the adapter's plugin entry left the test home; `records`
  holds the file names of each record and of its mutation record;
- `degraded`: some of that is there and some is not (a probe with no passing record, or a passing record with no
  passing mutation run); `records` holds what passed;
- `absent`: nothing passed, or the capability is a written loss of the adapter; `records` is empty.

Only a probe's latest rep counts, and only when `probes.record.validate` finds nothing wrong with it; a mutation
record counts only when `of` names that latest rep. The records are read from `--records`, else from the task folder
of the probe root (`TOOLFRAME_RECORDS/<last segment of TOOLFRAME_PROBE_ROOT>`).

The harness of every cell is opencode, where the adapter runs. Claude Code runs the plugins natively: no adapter
leaves its home, so no mutation run can back a `tested` there, and the matrix states nothing about it.

Beside the plugins, the key `from` lists what the records were made from, each `{"toolframe_sha",
"craft_collection_sha", "list_sha256"}`. The matrix states what one tree does, so more than one is a failure.

It prints one line per capability, with the reason for a state other than `tested`, and exits 0 when every
capability that is no written loss is `tested` and the records come from one tree, 1 when not (the file is written all
the same), 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record  # noqa: E402 - the repository root is on sys.path from here

HARNESS = 'opencode'
TESTED, DEGRADED, ABSENT = 'tested', 'degraded', 'absent'


@dataclass(frozen=True)
class Capability:
    """The probes that show a capability (each a probe id without its task prefix), or, for one the adapter does not
    carry, why (`loss`)."""

    probes: tuple[str, ...] = ()
    loss: str | None = None


def cell(name: str) -> str:
    return record.guard_probe_tail(name, HARNESS).lstrip('-')


def step(name: str) -> str:
    return f'e2e-{name}'


SKILLS = Capability((step('skills-listed'),))
TRANSCRIPT = "it reads Claude Code's plugin cache and the transcript's skill loads, which opencode does not keep"
NO_OWNER_PROMPT = 'no prompt on opencode is read as the one the person typed'

CAPABILITIES: dict[str, dict[str, Capability]] = {
    'engineering-discipline': {
        'uv rule': Capability((step('uv-rule'),)),
        'ruff format after file writes': Capability((cell('ruff-after-write'), step('ruff-format'))),
        'no format of a refused write': Capability((step('refused-write'),)),
        'skills listed': SKILLS,
        'plugin variables in a one-plugin session': Capability((step('variables'),)),
    },
    'experiment-discipline': {'skills listed': SKILLS},
    'humblepowers': {
        'dispatch hint': Capability((cell('dispatch-hint'), step('dispatch-hint'))),
        'skills listed': SKILLS,
    },
    'session-workflow': {
        'series gate': Capability((step('series-gate'),)),
        'owner-acts gate, shell': Capability((step('owner-acts-shell'),)),
        'owner-acts gate, file tools': Capability((cell('owner-acts-file-deny'), step('owner-acts-file'))),
        'owner-acts gate, typed authorization': Capability(
            loss=f'{NO_OWNER_PROMPT}, so an authorizing sentence authorizes nothing'),
        'anchor re-injection': Capability((cell('anchor-reinjection'), step('anchor-startup'), step('anchor-resume'),
                                           step('anchor-compact'))),
        'anchor size warning': Capability((step('anchor-size'),)),
        'governance notice': Capability((step('governance-notice'),)),
        'pending-asks advice': Capability((cell('final-block-advice'), step('final-block'))),
        'pending asks owed again at a new prompt': Capability(
            loss=f'{NO_OWNER_PROMPT}, so the advice names an open ask once and not again after a later prompt'),
        'feedback nudge': Capability(loss=TRANSCRIPT),
        'stale skill notice': Capability(loss=TRANSCRIPT),
        'skills listed': SKILLS,
        'skill loaded by id': Capability((step('skill-loaded'),)),
        'commands': Capability((step('anchor-command'), step('command-text'))),
        'output style': Capability((step('output-style'),)),
    },
}


TREE = ('toolframe_sha', 'craft_collection_sha', 'list_sha256')


def passing(folder: Path, probe: str, root: Path) -> tuple[dict | None, str]:
    """The latest rep of `probe` in `folder` when it is valid and passes, else None; and its file name, or why it does
    not count."""
    rep = record.latest_rep(folder, probe)
    if rep is None:
        return None, f'no record {probe}'
    name = f'{probe}--{rep}.json'
    try:
        data = json.loads((folder / name).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return None, f'{name} is unreadable: {error}'
    problems = record.validate(data, records_root=root)
    if not problems and data.get('probe_id') != probe:
        problems = [f'probe_id: {data.get("probe_id")!r} is not {probe}']
    if problems:
        return None, f'{name} is not valid: {problems[0]}'
    if data.get('verdict') != 'pass':
        return None, f'{name} did not pass'
    return data, name


def state_of(capability: Capability, folder: Path, prefix: str, root: Path,
             trees: set[tuple] | None = None) -> tuple[dict, str | None]:
    """The matrix cell of a capability, and why it is not `tested`; `trees` gains what its records were made from."""
    if capability.loss is not None:
        return {'state': ABSENT, 'records': []}, f'written loss: {capability.loss}'
    names, why, commits, lists = [], [], set(), set()
    for tail in capability.probes:
        probe = f'{prefix}-{tail}'
        found, name = passing(folder, probe, root)
        if found is None:
            why.append(name)
            continue
        names.append(name)
        commits.add((found.get('toolframe_sha'), found.get('craft_collection_sha')))
        lists.add(found.get('list_sha256'))
        if trees is not None:
            trees.add(tuple(found.get(field) for field in TREE))
        mutated, mutation = passing(folder, f'{probe}-mutation', root)
        if mutated is not None and mutated.get('of') != name:
            mutated, mutation = None, f'{mutation} mutates {mutated.get("of")}, not {name}'
        if mutated is None:
            why.append(mutation)
        else:
            names.append(mutation)
            commits.add((mutated.get('toolframe_sha'), mutated.get('craft_collection_sha')))
    if len(commits) > 1 or len(lists) > 1:
        why.append('its records come from more than one commit or list, so no one tree showed it')
    if not names:
        return {'state': ABSENT, 'records': []}, '; '.join(why) or 'no probe shows it'
    if why:
        return {'state': DEGRADED, 'records': names}, '; '.join(why)
    return {'state': TESTED, 'records': names}, None


def build(folder: Path, prefix: str, root: Path) -> tuple[dict, list[tuple[str, str, str, str | None]], bool]:
    """The matrix, one (plugin, capability, state, reason) per row, and whether every capability that is no written
    loss is tested and every record comes from one tree."""
    matrix: dict = {}
    trees: set[tuple] = set()
    rows, whole = [], True
    for plugin, capabilities in CAPABILITIES.items():
        for name, capability in capabilities.items():
            made, why = state_of(capability, folder, prefix, root, trees)
            matrix.setdefault(plugin, {})[name] = {HARNESS: made}
            rows.append((plugin, name, made['state'], why))
            whole = whole and (capability.loss is not None or made['state'] == TESTED)
    matrix['from'] = [dict(zip(TREE, tree, strict=True)) for tree in sorted(trees, key=str)]
    return matrix, rows, whole and len(trees) == 1


def records_folder(given: Path | None, environ=os.environ) -> tuple[Path, Path]:
    """The task's records folder and the records root its evidence paths are relative to."""
    if given is None:
        root, probe_root = environ.get('TOOLFRAME_RECORDS'), environ.get('TOOLFRAME_PROBE_ROOT')
        if not root or not probe_root:
            raise homes.SetupError('set TOOLFRAME_RECORDS and TOOLFRAME_PROBE_ROOT, or name the folder with --records')
        given = Path(root) / homes.task_of(Path(probe_root))
    folder = Path(given)
    if not folder.is_dir():
        raise homes.SetupError(f'no records folder {folder}')
    root = environ.get('TOOLFRAME_RECORDS')
    inside = root and folder.resolve().is_relative_to(Path(root).resolve())
    return folder, Path(root) if inside else folder.resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Build the capability matrix from the live records.')
    parser.add_argument('--out', type=Path, required=True, help='the JSON file to write')
    parser.add_argument('--records', type=Path, help="the task's records folder (default: the probe root's task's)")
    args = parser.parse_args(argv)
    try:
        folder, root = records_folder(args.records)
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2
    matrix, rows, whole = build(folder, homes.probe_prefix(folder.name), root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(matrix, indent=2) + '\n', encoding='utf-8', newline='\n')
    for plugin, name, state, why in rows:
        print(f'{plugin}: {name}: {state}' + (f' ({why})' if why else ''))
    for tree in matrix['from']:
        print('from ' + ', '.join(f'{field} {value}' for field, value in tree.items()))
    if len(matrix['from']) > 1:
        print(f'its records come from {len(matrix["from"])} trees, so no one tree showed the whole')
    counts = {state: sum(1 for row in rows if row[2] == state) for state in (TESTED, DEGRADED, ABSENT)}
    print(', '.join(f'{n} {state}' for state, n in counts.items()))
    return 0 if whole else 1


if __name__ == '__main__':
    sys.exit(main())
