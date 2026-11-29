"""The facts about the binaries: `python probes/homes/binaries.py` writes three records.

- `p1-binaries`: each harness copy's sha256 and `--version`, checked against `BINARIES.json` beside the copies.
- `p1-subagent-tool`: the subagent tool's name as Claude Code 2.1.316 offers it to the model, read from the tools of
  the first model request of one session in a test home: the tool whose input schema has `subagent_type`.
- `p1-interpreter`: the interpreter `TOOLFRAME_PYTHON` names, which must be the one `BINARIES.json` names, in its own
  `cpython-3.14.3-` folder.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

MANIFEST = 'BINARIES.json'
MANIFEST_KEYS = {'claude': 'claude_code', 'opencode': 'opencode'}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def same_path(a: str, b: str) -> bool:
    return Path(a).resolve() == Path(b).resolve()


class Facts:
    def __init__(self) -> None:
        self.settings = homes.settings()
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id('binaries')
        self.folder = self.out / 'sessions' / self.run_dir.name
        self.folder.mkdir(parents=True, exist_ok=True)
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.manifest_path = self.settings.claude_bin.parent / MANIFEST
        self.manifest = json.loads(self.manifest_path.read_text(encoding='utf-8'))

    def rel(self, path: Path) -> str:
        return sessions.rel(self.settings, path)

    def write(self, data: dict) -> None:
        base = {'toolframe_sha': self.sha, 'craft_collection_sha': self.craft, 'stub_version': stub_model.STUB_VERSION,
                'resolved_pip_path': record.NA, 'rep_id': 1}
        data = base | data
        extra = {k: v for k, v in data.items() if k not in record.FIELDS} | {'toolframe_dirty': self.dirty}
        rec = record.Record(**{k: data[k] for k in record.FIELDS}, extra=extra)
        path = record.write(rec, self.out)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        print(f'{path.name}: {rec.verdict}' + (f' (INVALID: {"; ".join(problems)})' if problems else ''), flush=True)

    def binaries(self) -> dict:
        found, problems, lines = {}, [], []
        for harness in record.HARNESSES:
            binary = self.settings.binary(harness)
            entry = self.manifest[MANIFEST_KEYS[harness]]
            version, output = homes.read_version(binary, self.run_dir / 'version', harness,
                                                 log_path=self.folder / f'version-{harness}-stub.jsonl', keep=True)
            digest = sha256(binary)
            found[f'{harness}_version'] = version
            found[f'{harness}_sha256'] = digest
            found[f'{harness}_path'] = homes.binary_text(harness)
            lines.append(f'{homes.binary_text(harness)} --version: {output.strip()}\nsha256 {digest}\n')
            if not same_path(entry['path'], str(binary)):
                problems.append(f'{harness}: {MANIFEST} names {entry["path"]}, not {binary}')
            if digest != entry['sha256']:
                problems.append(f'{harness}: sha256 {digest} differs from {MANIFEST}\'s {entry["sha256"]}')
            if version != entry['version'] or version != record.PINNED[harness]:
                problems.append(f'{harness}: --version printed {version}, {MANIFEST} names {entry["version"]}')
        evidence = self.folder / 'binaries.txt'
        evidence.write_text(''.join(lines), encoding='utf-8')
        manifest_copy = self.folder / MANIFEST
        manifest_copy.write_bytes(self.manifest_path.read_bytes())
        self.write({
            'harness': record.NA, 'harness_version': record.NA, 'binary_path': record.NA,
            'probe_id': f'{self.prefix}-binaries', 'command': 'n/a',
            'expected': {k: {'sha256': self.manifest[v]['sha256'], 'version': self.manifest[v]['version']}
                         for k, v in MANIFEST_KEYS.items()},
            'observed': found | {'problems': problems}, 'verdict': 'fail' if problems else 'pass',
            'evidence_paths': {'versions': self.rel(evidence), 'manifest': self.rel(manifest_copy),
                               'version_stub_log': [self.rel(self.folder / f'version-{h}-stub.jsonl')
                                                    for h in record.HARNESSES]},
            'permission_setting': record.NA,
            'invocation': '; '.join(homes.command_line([homes.binary_text(h), '--version']) for h in record.HARNESSES),
            **{k: v for k, v in found.items() if not k.endswith('_path')},
        })
        return found

    def subagent_tool(self) -> None:
        opened = sessions.open_session(
            settings=self.settings, run_dir=self.run_dir, evidence_root=self.out, harness='claude', cell='Bash-main',
            label='subagent-tool', commands=[],
        )
        try:
            launch = sessions.launch_direct(opened.session)
        finally:
            log = opened.close()
        sessions.write_env(opened)
        name, listed = None, []
        for entry in stub_model.model_requests(log):
            for tool in entry['body'].get('tools') or []:
                listed.append(tool.get('name'))
                schema = (tool.get('input_schema') or {}).get('properties') or {}
                if 'subagent_type' in schema and name is None:
                    name = tool.get('name')
            if listed:
                break
        init_tools = None
        stdout = launch.evidence['harness_stdout']
        for line in stdout.read_text(encoding='utf-8', errors='replace').splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('subtype') == 'init':
                init_tools = event.get('tools')
                break
        verdict = 'pass' if name == record.SUBAGENT_TOOL else 'fail'
        self.write({
            'harness': 'claude', 'harness_version': record.PINNED['claude'], 'binary_path': homes.binary_text('claude'),
            'probe_id': f'{self.prefix}-subagent-tool', 'command': 'n/a',
            'expected': 'the tool of the first model request whose input schema has subagent_type',
            'observed': {'name': name, 'offered_tools': listed, 'init_event_tools': init_tools},
            'verdict': verdict, 'name': name,
            'evidence_paths': {'stub_log': self.rel(opened.stub.log_path), 'harness_stdout': self.rel(stdout),
                               'stub_script': self.rel(opened.session.evidence / 'script.json')},
            'permission_setting': record.permission_setting('claude'), 'invocation': launch.invocation,
            'hook_timeout_s': None, **homes.held_constant('claude'),
            'note': 'the init event of stream-json lists the same tool under its older name' if init_tools and
                    name and name not in init_tools else '',
        })

    def interpreter(self) -> None:
        path = homes.python_text()
        named = self.manifest['python']['path']
        code = 'import sys, platform; print(platform.python_version()); print(sys.base_prefix); print(sys.executable)'
        proc = subprocess.run([path, '-I', '-c', code], capture_output=True, text=True, timeout=60, check=False)
        lines = proc.stdout.splitlines()
        evidence = self.folder / 'interpreter.txt'
        evidence.write_text(proc.stdout + proc.stderr, encoding='utf-8')
        problems = []
        if not same_path(path, named):
            problems.append(f'TOOLFRAME_PYTHON {path} is not the {MANIFEST} interpreter {named}')
        if not lines or lines[0] != self.manifest['python']['version']:
            problems.append(f'it reports {lines[:1]}, not {self.manifest["python"]["version"]}')
        if len(lines) < 2 or 'cpython-3.14.3-' not in lines[1]:
            problems.append('its base prefix is not a cpython-3.14.3- folder')
        self.write({
            'harness': record.NA, 'harness_version': record.NA, 'binary_path': record.NA,
            'probe_id': f'{self.prefix}-interpreter', 'command': code,
            'expected': {'path': named, 'version': self.manifest['python']['version']},
            'observed': {'version': lines[0] if lines else None, 'base_prefix': lines[1] if len(lines) > 1 else None,
                         'problems': problems},
            'verdict': 'fail' if problems else 'pass', 'path': path,
            'evidence_paths': {'interpreter': self.rel(evidence), 'manifest': self.rel(self.folder / MANIFEST)},
            'permission_setting': record.NA, 'invocation': homes.command_line([path, '-I', '-c', code]),
        })


def main() -> int:
    facts = Facts()
    facts.binaries()
    facts.interpreter()
    facts.subagent_tool()
    return 0


if __name__ == '__main__':
    sys.exit(main())
