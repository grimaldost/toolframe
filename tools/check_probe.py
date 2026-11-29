"""Check probe records: `python tools/check_probe.py <record.json> [<record.json> ...]`.

Exits 1 when any record misses a field, carries a verdict outside pass, fail and inconclusive, points at a missing or
empty evidence file, names a harness version that differs from the pinned target or from the binary's `--version`
(or a binary that is not a file, so its `--version` cannot be compared), carries a permission setting other than the
fixed one on a record of a session the runner drives through the harness's run command (any other record carries
`n/a` and names the invocation it used), is a refusal record whose resolved pip path is not the shim, has a
`toolframe_sha` that is not an ancestor of this repository's HEAD, or is not named `<probe_id>--<rep_id>.json`;
prints one line per problem. Exits 0 when every record is valid. `--no-binary-check` leaves the binaries alone.

Evidence paths are relative to `TOOLFRAME_RECORDS`, else to the folder above the record's task folder. The pinned
head is the HEAD of `TOOLFRAME_CRAFT_COLLECTION` when it is set, else the pinned `833b568`.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record  # noqa: E402 - the repository root is on sys.path from here

PINNED_SHORT = '833b568'


def harness_of_binary(path: str) -> str:
    """The harness a binary is a copy of: the one whose `TOOLFRAME_*_BIN` names it, else by its file name."""
    for harness, name in (('claude', 'TOOLFRAME_CLAUDE_BIN'), ('opencode', 'TOOLFRAME_OPENCODE_BIN')):
        value = os.environ.get(name)
        if value and Path(value) == Path(path):
            return harness
    return homes.harness_of(path)


@cache
def binary_version(path: str) -> str | None:
    """The first dotted triple the binary's `--version` prints, run in the allow-list environment of its harness."""
    root = os.environ.get('TOOLFRAME_PROBE_ROOT')
    scratch = Path(root) / 'check-probe-scratch' if root else None
    version, _ = homes.read_version(Path(path), scratch, harness_of_binary(path))
    return version


def pinned_head() -> str:
    clone = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if clone:
        proc = subprocess.run(
            ['git', '-C', clone, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return PINNED_SHORT


def ancestry_errors(data: dict, repo: Path) -> list[str]:
    sha = data.get('toolframe_sha')
    if not isinstance(sha, str):
        return []
    proc = subprocess.run(
        ['git', '-C', str(repo), 'merge-base', '--is-ancestor', sha, 'HEAD'],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return []
    return [f'toolframe_sha: {sha} is not an ancestor of HEAD in {repo.name}']


def records_root_for(path: Path) -> Path:
    env = os.environ.get('TOOLFRAME_RECORDS')
    return Path(env) if env else path.resolve().parent.parent


def check_file(
    path: Path,
    *,
    version_of=binary_version,
    pinned_head: str | None = None,
    repo: Path | None = None,
) -> list[str]:
    """The problems of one record file; [] when it is valid."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [f'unreadable: {exc}']
    errors = record.validate(
        data, records_root=records_root_for(path), version_of=version_of, pinned_head=pinned_head
    )
    if isinstance(data, dict) and 'probe_id' in data and 'rep_id' in data:
        want = f'{data["probe_id"]}--{data["rep_id"]}.json'
        if path.name != want:
            errors.append(f'file name: {path.name} is not {want}')
    if repo is not None and isinstance(data, dict):
        errors += ancestry_errors(data, repo)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Check probe records.')
    parser.add_argument('records', nargs='+', type=Path)
    parser.add_argument('--no-binary-check', action='store_true', help='do not run the binaries for --version')
    parser.add_argument('--no-ancestry-check', action='store_true', help='do not check toolframe_sha in git')
    parser.add_argument('--pinned-head', help='the pinned craft-collection SHA (default: the clone\'s HEAD)')
    args = parser.parse_args(argv)
    head = args.pinned_head or pinned_head()
    version_of = None if args.no_binary_check else binary_version
    repo = None if args.no_ancestry_check else REPO
    bad = 0
    for path in args.records:
        problems = check_file(path, version_of=version_of, pinned_head=head, repo=repo)
        if problems:
            bad += 1
            for problem in problems:
                print(f'{path}: {problem}')
        else:
            print(f'{path}: ok')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
