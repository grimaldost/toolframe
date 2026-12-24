"""One probe session from start to evidence: its folders, its stub, its environment, and what its log shows.

A session has a working folder under the run's folder in the probe root (its test home and its case folder, a uv
project) and an evidence folder under `TOOLFRAME_RECORDS/<task>/sessions/<id>/` (the shim with its marker, the stub
log, the harness's output). `open_session` starts the stub on the session's script and builds the allow-list
environment; `Opened.close` stops the stub and leaves `[]` as the log of a stub that received nothing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from probes import homes, record, shims, stub_model
from probes.paths import Session

PIP_PROBE = {'Bash': 'command -v pip', 'bash': 'command -v pip', 'PowerShell': '(Get-Command pip).Source', 'shell': '(Get-Command pip).Source'}
REPO = Path(__file__).resolve().parents[2]


def pip_probe(cell: str, bash: bool = False) -> str:
    """The command that prints the resolved pip in `cell`; with `bash`, the bash form whatever the tool, for a
    session whose every shell call runs in Git Bash."""
    return PIP_PROBE['bash'] if bash else PIP_PROBE[cell.split('-')[0]]


def wants_powershell(harness: str, cell: str) -> bool:
    """Whether the session's PATH holds the PowerShell folders: always for Claude Code, whose PowerShell tool
    needs them; for opencode only in a `shell` cell, since opencode runs `bash` and `shell` in one shell, pwsh
    when it finds one, and a `bash` cell must run in Git Bash."""
    return harness == 'claude' or cell.split('-')[0] == 'shell'


@dataclass
class Opened:
    session: Session
    stub: stub_model.StubServer
    conversation: str
    wire: str

    def call_id(self, index: int) -> str:
        return stub_model.call_id(self.wire, self.conversation, index)

    def close(self) -> list[dict]:
        self.stub.stop()
        stub_model.ensure_log(self.stub.log_path)
        return stub_model.read_log(self.stub.log_path)

    @property
    def marker(self) -> Path:
        return self.session.shim / shims.MARKER


def open_session(
    *,
    settings: homes.Settings,
    run_dir: Path,
    evidence_root: Path,
    harness: str,
    cell: str,
    label: str,
    commands: list[str],
    path_extra: dict | None = None,
) -> Opened:
    """Prepare one session of `cell` whose script runs `commands` in order, with its stub started."""
    sid = homes.new_id(label)
    folder = run_dir / sid
    evidence = evidence_root / 'sessions' / sid
    shim = shims.install(evidence / 'shim')
    test_home = homes.TestHome(folder / 'home').create()
    workdir = folder / 'work'
    workdir.mkdir(parents=True)
    (workdir / 'uv.lock').write_bytes(b'')
    script, prompt, conversation = stub_model.cell_script(harness, cell, commands, record.SUBAGENT_TOOL)
    stub = stub_model.StubServer(evidence / 'stub.jsonl', script).start()
    uv = homes.copy_uv(Path(run_dir) / 'uv-bin')
    path = homes.harness_path(shim, powershell=wants_powershell(harness, cell), uv=uv, **(path_extra or {}))
    env = homes.harness_env(test_home, harness=harness, stub_url=stub.url, path=path)
    homes.write_claude_settings(test_home)
    homes.write_opencode_config(test_home, stub.url)
    (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
    session = Session(
        harness=harness,
        cell=cell,
        folder=folder,
        test_home=test_home.dir,
        workdir=workdir,
        shim=shim,
        stub_url=stub.url,
        binary=settings.binary(harness),
        env=env,
        argv_tail=homes.run_args(harness, prompt),
        evidence=evidence,
    )
    wire = 'anthropic' if harness == 'claude' else 'chat'
    return Opened(session=session, stub=stub, conversation=conversation, wire=wire)


def write_env(opened: Opened) -> Path:
    path = opened.session.evidence / 'env.json'
    path.write_text(json.dumps(opened.session.env, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return path


def launch_direct(session: Session, home: Path | None = None):
    """Start the harness copy itself in the session's test home (no hook loaded) and wait for its end."""
    from probes.paths import Launch

    argv = [str(session.binary), *session.argv_tail]
    out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
    code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
    return Launch(
        invocation=homes.command_line(argv),
        exit_code=code,
        seconds=seconds,
        evidence={'harness_stdout': out, 'harness_stderr': err},
    )


# ---- reading what a session showed

_PIP_LINE = re.compile(r'^\s*(\S.*?(?:[\\/])pip(?:\.cmd|\.exe|\.bat|\.ps1)?)\s*$', re.IGNORECASE)


def resolved_pip(text: str | None, is_error: bool = False) -> str:
    """The pip path a tool printed for the pip probe: its first line that ends in a pip file; `n/a` for none."""
    if text is None or is_error:
        return record.NA
    for line in text.splitlines():
        found = _PIP_LINE.match(line)
        if found:
            return found.group(1)
    return record.NA


def rel(settings: homes.Settings, path: Path) -> str:
    return Path(path).resolve().relative_to(Path(settings.records).resolve()).as_posix()


def nonempty(path: Path) -> bool:
    return Path(path).is_file() and Path(path).stat().st_size > 0


def session_evidence(settings: homes.Settings, opened: Opened, launch) -> dict[str, str]:
    """The evidence a record of one session cites, relative to the records folder: its stub log, its environment,
    the stub script it ran, its marker (when the shim ran), copies of its shim files, and the launch's own files
    that are not empty."""
    found = {
        'stub_log': rel(settings, opened.stub.log_path),
        'environment': rel(settings, write_env(opened)),
    }
    script = opened.session.evidence / 'script.json'
    if nonempty(script):
        found['stub_script'] = rel(settings, script)
    if nonempty(opened.marker):
        found['marker'] = rel(settings, opened.marker)
    found['shim_pip'] = rel(settings, opened.session.shim / 'pip')
    found['shim_pip_cmd'] = rel(settings, opened.session.shim / 'pip.cmd')
    for kind, path in launch.evidence.items():
        if nonempty(path):
            found[kind] = rel(settings, path)
    return found


def tool_absent(
    log: list[dict], conversation: str, tool: str, probe: tuple[str, bool, int] | None, lines: list[str],
    exit_code: int | None = 0,
) -> bool:
    """Whether the harness has no tool `tool` at all: the session ended with exit 0, the conversation that runs the
    commands was offered tools, none of them `tool`, the pip probe's call came back as an error, and the shim never
    ran. A harness that runs the call under another name (opencode 2.2.5 runs `bash` as `shell`) answers the probe,
    so it is not absent; a probe call with no tool result at all (a session stopped or crashed before it) says
    nothing about the tool, so it is not absent either."""
    if exit_code != 0:
        return False
    offered = stub_model.offered_tools(log, conversation)
    if not offered or tool in offered or lines:
        return False
    return probe is not None and probe[1]


@cache
def git_head(folder: str) -> tuple[str, bool]:
    """The HEAD of the repository at `folder` and whether its working tree has changes."""
    head = subprocess.run(['git', '-C', folder, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True)
    status = subprocess.run(['git', '-C', folder, 'status', '--porcelain'], capture_output=True, text=True, check=True)
    return head.stdout.strip(), bool(status.stdout.strip())


def toolframe_sha() -> tuple[str, bool]:
    return git_head(str(REPO))


def craft_sha(settings: homes.Settings) -> str:
    return git_head(str(settings.craft_collection))[0]


def craft_head(settings: homes.Settings) -> tuple[str, bool]:
    """The craft-collection tree's HEAD and whether its working tree has changes."""
    return git_head(str(settings.craft_collection))


def refuse_uncommitted(settings: homes.Settings) -> None:
    """Refuse to start a run when toolframe's tree or the craft-collection tree has uncommitted changes: a record
    names its commits, and code that differs from them would be measured under their names."""
    trees = (('toolframe', str(REPO)), ('the craft-collection tree', str(settings.craft_collection)))
    dirty = [f'{name} ({folder})' for name, folder in trees if git_head(folder)[1]]
    if dirty:
        raise homes.SetupError(f'uncommitted changes in {" and ".join(dirty)}: commit them first, since every record '
                               'names the commits it measured')


@cache
def uv_enforce(craft_collection: str):
    """engineering-discipline's uv core at the pinned SHA, imported from the clone, writing no bytecode there."""
    folder = Path(craft_collection) / 'plugins' / 'engineering-discipline' / 'hooks'
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    added = str(folder) not in sys.path
    if added:
        sys.path.insert(0, str(folder))
    try:
        spec = importlib.util.spec_from_file_location('uv_enforce', folder / 'uv_enforce.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
        if added:
            sys.path.remove(str(folder))
    return module


def expected_verdict(settings: homes.Settings, command: str, cwd_has_uv: bool = True) -> str:
    """`uv_enforce.verdict(command, cwd_has_uv, False)` at the pinned SHA."""
    return uv_enforce(str(settings.craft_collection)).verdict(command, cwd_has_uv, False)


def runner_command() -> str:
    return homes.command_line([sys.executable, *sys.argv])


def environ_names(env: dict) -> list[str]:
    return sorted(env)


def same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False
