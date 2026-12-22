"""The parity cache: a passing record is reused only when its key is equal.

The key of an entry is the SHA-256 of a JSON list holding: the entry's id; the adapter digest; for every plugin the
replay loads, its name, version and hooks digest; the opencode version; the digest of every craft-collection test module
(and recorded payload file) the replay drives for that entry; and the digest of every file of this package. The other
entries a run selects are not in the key, so a run of one entry reuses the record a run of several stored for it. A
digest of files is taken by the hooks digest's rule (each file's path, a NUL byte, its bytes with CRLF read as LF, a NUL
byte).

The cache lives in `<TOOLFRAME_RECORDS>/parity-cache/`, outside the repository, one file per key. A hit writes a fresh
record, not the reused one: its fields come from the current run (`craft_collection_sha` and `run_id` among them), and
`cached_from` names the reused record's file (`record`, the parity record's file name) and run (`run`), and the cache
file that holds it (`cache_file`, `parity-cache/<key>.json` under `TOOLFRAME_RECORDS`). Only a passing record is stored;
a fresh record that fails deletes the file of its key.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
FOLDER = 'parity-cache'


def _digest(pairs: list[tuple[str, bytes]]) -> str:
    total = hashlib.sha256()
    for name, data in sorted(pairs):
        total.update(name.encode('utf-8') + b'\0' + data.replace(b'\r\n', b'\n') + b'\0')
    return total.hexdigest()


def package_digest(folder: Path = HERE) -> str:
    """The digest of every file of the parity package (bytecode caches left out)."""
    folder = Path(folder)
    files = [p for p in folder.rglob('*') if p.is_file() and '__pycache__' not in p.relative_to(folder).parts]
    return _digest([(p.relative_to(folder).as_posix(), p.read_bytes()) for p in files])


def key(*, entry: str, adapter_digest: str, plugins: list[tuple[str, str, str]], opencode_version: str,
        corpus_files: list[Path], package_digest: str) -> str:
    corpus = sorted(hashlib.sha256(Path(p).read_bytes().replace(b'\r\n', b'\n')).hexdigest() + ' ' + Path(p).name
                    for p in corpus_files)
    parts = [entry, adapter_digest, sorted([list(p) for p in plugins]), opencode_version, corpus, package_digest]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode('utf-8')).hexdigest()


def records_folder() -> Path | None:
    value = os.environ.get('TOOLFRAME_RECORDS')
    return Path(value) / FOLDER if value else None


class Cache:
    """The cache folder, or none (no `TOOLFRAME_RECORDS`): then nothing is found and nothing stored."""

    def __init__(self, folder: Path | None) -> None:
        self.folder = Path(folder) if folder else None

    def lookup(self, key_value: str, entry: str | None = None) -> dict | None:
        if self.folder is None:
            return None
        path = self.folder / f'{key_value}.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        record = data.get('record') if isinstance(data, dict) else None
        if not isinstance(record, dict) or record.get('verdict') != 'pass' or data.get('key') != key_value:
            return None
        if entry is not None and data.get('entry') != entry:
            return None
        return {'record': record, 'run_id': data.get('run_id'), 'entry': data.get('entry'),
                'file': f'{FOLDER}/{path.name}'}

    def store(self, key_value: str, entry: str, record: dict) -> None:
        if self.folder is None:
            return
        if record.get('verdict') != 'pass':
            (self.folder / f'{key_value}.json').unlink(missing_ok=True)
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        data = {'key': key_value, 'entry': entry, 'run_id': record.get('run_id'), 'record': record}
        (self.folder / f'{key_value}.json').write_text(json.dumps(data, indent=2, ensure_ascii=True) + '\n',
                                                       encoding='utf-8')


def hit_record(found: dict, *, craft_collection_sha: str, run_id: str) -> dict:
    """The fresh record a hit writes."""
    record = {key_value: value for key_value, value in found['record'].items() if key_value != 'cached_from'}
    record.update(craft_collection_sha=craft_collection_sha, run_id=run_id,
                  cached_from={'record': str(found['entry']).replace('/', '--') + '.json', 'run': found['run_id'],
                               'cache_file': found['file']})
    return record
