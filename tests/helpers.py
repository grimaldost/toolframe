"""Builders of probe records and their evidence in a temporary records folder."""

from __future__ import annotations

import json
from pathlib import Path

from probes import record, shims

HEAD = '833b568555de0e6e6e978bc2e436c1b90e061450'
TOOLFRAME_SHA = '0123456789abcdef0123456789abcdef01234567'


def write_evidence(root: Path, rel: str, text: str = 'evidence\n') -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return rel


def complete_record(root: Path, **changes) -> dict:
    """A record of a test-home session of Claude Code that passes every check."""
    stub = write_evidence(root, 'pr01/sessions/s1/stub.jsonl', '{"kind": "POST", "path": "/v1/messages"}\n')
    data = {
        'harness': 'claude',
        'harness_version': '2.1.316',
        'binary_path': 'C:/Users/me/bin/claude-2.1.316.exe',
        'probe_id': 'p1-smoke-claude-test-proxy',
        'rep_id': 1,
        'command': 'n/a',
        'expected': 'every request addressed to the stub',
        'observed': 'every request addressed to the stub',
        'verdict': 'pass',
        'evidence_paths': {'stub_log': stub},
        'permission_setting': record.permission_setting('claude'),
        'invocation': 'C:/Users/me/bin/claude-2.1.316.exe -p "Run it." '
        + record.permission_setting('claude'),
        'resolved_pip_path': 'n/a',
        'toolframe_sha': TOOLFRAME_SHA,
        'craft_collection_sha': '833b568',
        'stub_version': 'toolframe-stub 0.1.0',
        'smoke': 'proxy',
        'home': 'test',
    }
    data.update(changes)
    return data


def shim_folder(root: Path, name: str = 's1') -> Path:
    folder = root / 'pr01' / 'sessions' / name / 'shim'
    shims.install(folder)
    return folder


def refusal_record(root: Path, **changes) -> dict:
    """A case-1 record of a Bash-main cell whose resolved pip path is the shim."""
    folder = shim_folder(root)
    marker = folder / shims.MARKER
    marker.write_text('--version\n', encoding='utf-8')
    rel = marker.relative_to(root).as_posix()
    data = complete_record(
        root,
        probe_id='p1-refusal-claude-x-Bash-main-case1',
        command='pip install requests',
        expected='deny',
        observed='deny',
        case=1,
        cell='Bash-main',
        resolved_pip_path=(folder / 'pip').as_posix(),
    )
    data.pop('smoke')
    data.pop('home')
    data['evidence_paths'] = dict(data['evidence_paths'], marker=rel)
    data.update(changes)
    return data


def guard_record(root: Path, **changes) -> dict:
    """A guard-cell record of an opencode session whose call was denied, citing its stub log and its shim copies."""
    folder = shim_folder(root, 'g1')
    stub = write_evidence(root, 'pr01/sessions/g1/stub.jsonl', '{"kind": "POST", "path": "/v1/chat/completions"}\n')
    data = complete_record(
        root,
        harness='opencode',
        harness_version='2.2.5',
        binary_path='C:/Users/me/bin/opencode-2.2.5.exe',
        probe_id='p1-guard-opencode-uv-workdir',
        command='pip install requests',
        expected='deny',
        observed='deny',
        permission_setting=record.permission_setting('opencode'),
        invocation='C:/Users/me/bin/opencode-2.2.5.exe run --standalone --auto --format json x',
        guard_cell='uv-workdir',
        reason_text='This is a uv-managed project: use uv add',
        evidence_paths={
            'stub_log': stub,
            'shim_pip': (folder / 'pip').relative_to(root).as_posix(),
            'shim_pip_cmd': (folder / 'pip.cmd').relative_to(root).as_posix(),
        },
        marker_absent=True,
        checks={'the harness exited 0': True},
        toolframe_dirty=False,
        craft_collection_dirty=False,
    )
    data.pop('smoke')
    data.pop('home')
    data.update(changes)
    if 'calls' not in changes:
        observed = data.get('observed')
        data['calls'] = [call_of(data.get('command'),
                                 CALL_DECISION.get(observed, 'deny') if isinstance(observed, str) else 'deny')]
    return data


CALL_DECISION = {'deny': 'deny', 'refuse-all': 'deny', 'allow': 'allow', 'no-call': 'none'}


def call_of(command: object, decision: str) -> dict:
    """One entry of a guard record's `calls`: the stub's shell step and the decision read from its tool result."""
    return {'step': {'tool': 'bash', 'args': {'command': command}}, 'decision': decision, 'tool_result': ''}


def save(root: Path, data: dict) -> Path:
    path = root / 'pr01' / f'{data["probe_id"]}--{data["rep_id"]}.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


def no_version(path: str) -> str | None:
    return None
