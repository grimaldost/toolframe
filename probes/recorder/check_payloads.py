"""Check the committed payload files against their raw recordings:
`python -m probes.recorder.check_payloads [--records <folder>] [--payloads <folder>] [--name <name> ...]`.

Each payload file under `--payloads` (by default `probes/payloads/` of this repository) names, as `record`, the record
that cites its raw recording as evidence `recording`, both relative to `--records` (by default `TOOLFRAME_RECORDS`).
The file's `payload` must replace exactly the listed values of that recording: a value of a listed kind (the value of
a key of `LISTED_KEYS`, or a string that names a place on this machine or holds one of the machine's names as a word)
holds a placeholder, every other value equals the recording, and the keys are the recording's, in its order. The
machine's names are the user's and the computer's, with each `--name` added.

Prints one line per file, `<file>: ok` or `<file>: <departures>`, the file relative to the payloads folder. Exits 0
when every file replaces exactly the listed values, 1 otherwise (a file that departs, a record or recording that is
missing, no payload file, or no records folder).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from probes import recorder
from probes.recorder.run import machine_names

# The keys whose value a payload file replaces whatever it holds: the ids and the transcript path, and the values that
# are not paths but still take a placeholder (the computer and domain name, the processor's identifier, revision and
# count, the test home's credential values, the stub's URL).
LISTED_KEYS = frozenset({
    'session_id', 'prompt_id', 'agent_id', 'sessionID', 'messageID', 'transcript_path',
    'COMPUTERNAME', 'USERDOMAIN', 'PROCESSOR_IDENTIFIER', 'PROCESSOR_REVISION', 'NUMBER_OF_PROCESSORS',
    'ANTHROPIC_AUTH_TOKEN', 'STUB_API_KEY', 'OPENCODE_SERVER_PASSWORD',
    'ALL_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'ANTHROPIC_BASE_URL',
})
PLACEHOLDER = re.compile(r'<[a-z-]+>')


def departures(raw: Any, payload: Any, names: Iterable[str], where: str = '', key: str | None = None) -> list[str]:
    """Where `payload` departs from the rule against its raw recording `raw`; [] when it replaces exactly the listed
    values."""
    names = list(names)
    if isinstance(raw, dict):
        if not isinstance(payload, dict) or list(payload) != list(raw):
            return [f'{where}: the keys differ']
        return [d for k in raw for d in departures(raw[k], payload[k], names, f'{where}.{k}', k)]
    if isinstance(raw, list):
        if not isinstance(payload, list) or len(payload) != len(raw):
            return [f'{where}: the lists differ']
        return [d for i, (r, p) in enumerate(zip(raw, payload)) for d in departures(r, p, names, f'{where}[{i}]')]
    listed = isinstance(raw, str) and (key in LISTED_KEYS or bool(recorder.leftovers(raw, names)))
    if listed and not (isinstance(payload, str) and payload != raw and PLACEHOLDER.search(payload)):
        return [f'{where}: a value of a listed kind is kept as recorded']
    if not listed and payload != raw:
        return [f'{where}: a value of no listed kind differs from the recording ({payload!r})']
    return []


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


def check_file(path: Path, records: Path, names: Iterable[str]) -> list[str]:
    """The departures of one payload file from its raw recording, or why it could not be compared; [] when it
    replaces exactly the listed values."""
    try:
        data = _read(path)
    except (OSError, ValueError) as exc:
        return [f'unreadable: {exc}']
    if not isinstance(data, dict) or not isinstance(data.get('record'), str) or not data['record']:
        return ['the file names no record']
    if 'payload' not in data:
        return ['the file holds no payload']
    try:
        record = _read(records / data['record'])
    except (OSError, ValueError) as exc:
        return [f'record {data["record"]} unreadable: {exc}']
    evidence = record.get('evidence_paths') if isinstance(record, dict) else None
    recording = evidence.get('recording') if isinstance(evidence, dict) else None
    if not isinstance(recording, str) or not recording:
        return [f'record {data["record"]} cites no recording']
    try:
        raw = _read(records / recording)
    except (OSError, ValueError) as exc:
        return [f'recording {recording} unreadable: {exc}']
    return departures(raw, data['payload'], names)


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description='Check the committed payload files against their raw recordings.')
    parser.add_argument('--records', type=Path, help='the records folder (default: TOOLFRAME_RECORDS)')
    parser.add_argument('--payloads', type=Path, default=recorder.PAYLOADS, help='the payloads folder')
    parser.add_argument('--name', action='append', default=[], help='a machine name no payload may hold')
    args = parser.parse_args(argv)
    records = args.records or (Path(environ['TOOLFRAME_RECORDS']) if environ.get('TOOLFRAME_RECORDS') else None)
    if records is None:
        print('no records folder: TOOLFRAME_RECORDS is unset and --records is not given')
        return 1
    names = sorted(set(machine_names(environ)) | set(args.name))
    files = sorted(Path(args.payloads).glob('*/*.json'))
    if not files:
        print(f'{args.payloads}: no payload files')
        return 1
    bad = 0
    for path in files:
        problems = check_file(path, records, names)
        label = path.relative_to(args.payloads).as_posix()
        if problems:
            bad += 1
            print(f'{label}: {"; ".join(problems)}')
        else:
            print(f'{label}: ok')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
