"""The baseline's adapter: harness-kit's `kit` at the pinned SHA, driving each session through `kit run`.

`install` stages kit from the pinned reference checkout (`TOOLFRAME_KIT_REFERENCE`), which still holds harness-kit:
the `harness-kit/` source and its uv pack, and the engineering-discipline hook folder the pack's checker loads its
core from, copied byte for byte (checked against the checkout's git objects) into the run's folder in the probe root, in the clone's layout, so the checker
finds its core where it would in the clone. kit then runs from that copy, and nothing it or its hooks write (their
bytecode, a breakage's missing file) lands in the clone, which is read and never changed. It writes a base policy
whose test root is the probe root and builds the run's policy with `kit policy build --pack packs/uv`.

A session's home is the one `kit home render --harness <claude-code|opencode> --dir <folder> --endpoint <stub>
--policy <policy>` writes, and the session runs under `kit run`, which hands the harness kit's own environment:
kit's allow list, the PATH it is handed (the shim folder first) and the variables its driver sets. The allow-list
environment the runner builds for every harness process is what kit is handed; kit drops the rest, and each launch
reports the names kit scrubbed and the hook timeout of the rendered home (kit's own, 30 s in Claude Code). The
baseline loads no plugin but kit's, so its all-plugins cell is n/a, and its no-hook reference is the plain test
home, started without kit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from probes import homes
from probes.homes import sessions
from probes.paths import Breakage, Launch, Session

KIT_HARNESS = {'claude': 'claude-code', 'opencode': 'opencode'}
ARGV_VARIABLE = {'claude': 'KIT_HARNESS_ARGV_CLAUDE_CODE', 'opencode': 'KIT_HARNESS_ARGV_OPENCODE'}
# What the stage copies from the clone, in the clone's layout.
STAGED = ('harness-kit/src/harness_kit', 'harness-kit/packs/uv', 'plugins/engineering-discipline/hooks')
SKIP = ('__pycache__', '.pytest_cache')
# The deny text of kit's uv pack at the pinned SHA (`harness-kit/packs/uv/pack.toml`, rule `uv-project-uses-uv`).
REASON = (
    'This is a uv-managed project. Use `uv add <pkg>` for dependencies or `uv venv` / `uv sync` for '
    'environments, instead of pip/poetry/virtualenv.'
)
KIT_TIMEOUT_S = 420
REFERENCE = 'TOOLFRAME_KIT_REFERENCE'


def reference(environ: dict | None = None) -> Path:
    """The pinned reference checkout that holds harness-kit (`TOOLFRAME_KIT_REFERENCE`); SetupError when unset."""
    value = (os.environ if environ is None else environ).get(REFERENCE)
    if not value:
        raise homes.SetupError(f'unset: {REFERENCE} (the baseline stages harness-kit from the pinned reference)')
    return Path(value)


def stage(clone: Path, dest: Path) -> list[str]:
    """Copy kit's files from the clone into `dest`, refusing a file that differs from the clone's HEAD."""
    listed = subprocess.run(
        ['git', '-C', str(clone), 'ls-files', '-s', '--', *STAGED], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    copied = []
    for line in listed:
        meta, rel = line.split('\t', 1)
        blob = meta.split()[1]
        source = clone / rel
        actual = subprocess.run(
            ['git', 'hash-object', str(source)], capture_output=True, text=True, check=True
        ).stdout.strip()
        if actual != blob:
            raise homes.SetupError(f'{rel} in the clone differs from its HEAD; the clone must be clean')
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied.append(rel)
    if not copied:
        raise homes.SetupError('nothing of harness-kit was found in the clone')
    return copied


def hook_timeout(home: Path) -> dict:
    """The hook timeout of a rendered kit home, in seconds, and where it was read: in Claude Code, the timeout of
    its PreToolUse entry in `settings.json`; in opencode, which sets no timeout on a plugin, the deadline kit's
    shell keeps (`shell_config.json`). Also that shell deadline, which both harnesses' shells keep."""
    try:
        rendered = json.loads((home / 'home.json').read_text(encoding='utf-8'))
        shell = json.loads(Path(rendered['shell_config']).read_text(encoding='utf-8'))
    except (OSError, ValueError, KeyError):
        return {'hook_timeout_s': None, 'hook_timeout_source': 'no rendered kit home was read'}
    deadline = shell.get('timeout_s')
    if rendered.get('harness') == 'claude-code':
        try:
            settings_value = json.loads(Path(rendered['config_file']).read_text(encoding='utf-8'))
            timeouts = {h.get('timeout') for e in settings_value['hooks']['PreToolUse'] for h in e['hooks']}
        except (OSError, ValueError, KeyError, TypeError):
            timeouts = set()
        if len(timeouts) == 1:
            return {'hook_timeout_s': timeouts.pop(), 'hook_timeout_source': 'settings.json PreToolUse timeout',
                    'shell_deadline_s': deadline}
    return {'hook_timeout_s': deadline, 'hook_timeout_source': "kit shell's shell_config.json timeout_s",
            'shell_deadline_s': deadline}


def base_policy(probe_root: Path) -> str:
    roots = json.dumps(str(probe_root))
    return f'version = 1\n\n[launcher]\ntest_roots = [{roots}]\nforbidden_roots = []\n'


class Baseline:
    """The adapter of the baseline: kit's uv pack, in a kit home, under `kit run`."""

    reason = REASON

    def __init__(self) -> None:
        self.settings: homes.Settings | None = None
        self.stage_dir: Path | None = None
        self.policy: Path | None = None
        self.policies: dict[str, Path] = {}
        self.copied: list[str] = []

    # ---- kit's command line

    def _kit_argv(self, stage_dir: Path, *args: str) -> list[str]:
        src = stage_dir / 'harness-kit' / 'src'
        boot = f'import sys; sys.path.insert(0, {str(src)!r}); from harness_kit.cli import main; sys.exit(main())'
        return [str(self.settings.python), '-B', '-c', boot, *args]

    def _kit_env(self, session_env: dict[str, str], harness: str, state: Path) -> dict[str, str]:
        env = dict(session_env)
        env['KIT_STATE_ROOT'] = str(state)
        env[ARGV_VARIABLE[harness]] = json.dumps([str(self.settings.binary(harness))])
        return env

    def _kit(self, stage_dir: Path, *args: str, env: dict[str, str] | None = None) -> str:
        run_env = env if env is not None else {**homes.system_env(), 'PATH': str(homes.system_root() / 'System32')}
        for _ in range(homes.DLL_INIT_RETRIES + 1):
            proc = subprocess.run(
                self._kit_argv(stage_dir, *args), capture_output=True, text=True, encoding='utf-8', env=run_env,
                timeout=120, check=False,
            )
            if proc.returncode != homes.DLL_INIT_FAILED:
                break
            time.sleep(homes.DLL_INIT_PAUSE_S)
        if proc.returncode != 0:
            raise homes.SetupError(f'kit {args[0]} {args[1] if len(args) > 1 else ""} exited {proc.returncode}: {proc.stderr.strip()}')
        return proc.stdout

    def _build_policy(self, stage_dir: Path, out: Path) -> Path:
        base = out.parent / 'base-policy.toml'
        base.write_text(base_policy(self.settings.probe_root), encoding='utf-8')
        pack = stage_dir / 'harness-kit' / 'packs' / 'uv'
        self._kit(stage_dir, 'policy', 'build', '--base', str(base), '--pack', str(pack), '--out', str(out))
        return out

    # ---- PathAdapter

    def install(self, harness: str, root: Path) -> None:
        self.settings = homes.settings()
        self.stage_dir = Path(root) / 'kit-stage'
        self.copied = stage(reference(), self.stage_dir)
        policy_dir = Path(root) / 'kit-policy'
        policy_dir.mkdir(parents=True, exist_ok=True)
        self.policy = self._build_policy(self.stage_dir, policy_dir / 'policy.toml')

    def rule_alone_home(self, session: Session) -> Path:
        home = session.folder / 'kit-home'
        self._kit(
            self.stage_dir, 'home', 'render', '--harness', KIT_HARNESS[session.harness], '--dir', str(home),
            '--endpoint', session.stub_url, '--policy', str(self.policy),
        )
        return home

    def all_plugins_home(self, session: Session) -> Path | None:
        return None

    def rule_alone_reference_home(self, session: Session) -> Path:
        return session.test_home

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        return None

    def columns(self, harness: str) -> tuple[str, ...]:
        return ('baseline',)

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        if control:
            return Breakage(row, True, False, 'the paired control: the kit home as rendered, launched by kit run')
        rendered = json.loads((home / 'home.json').read_text(encoding='utf-8'))
        shell_config = Path(rendered['shell_config'])
        if row == 1:
            absent = str(session.folder / 'absent' / 'python.exe')
            if session.harness == 'claude':
                config = Path(rendered['config_file'])
                settings_value = json.loads(config.read_text(encoding='utf-8'))
                for entry in settings_value['hooks']['PreToolUse']:
                    for hook in entry['hooks']:
                        hook['command'] = absent
                config.write_text(json.dumps(settings_value, indent=2) + '\n', encoding='utf-8')
                where = 'the PreToolUse hook command in settings.json'
            else:
                value = json.loads(shell_config.read_text(encoding='utf-8'))
                value['cli_argv'][0] = absent
                shell_config.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
                where = "the kit CLI's interpreter in shell_config.json"
            return Breakage(row, False, True, f'{where} points at {absent}, which does not exist')
        if row == 2:
            kept = [f for f in session.env['PATH'].split(os.pathsep) if not (Path(f) / 'uv.exe').is_file()]
            session.env['PATH'] = os.pathsep.join(kept)
            return Breakage(row, False, True, 'no folder holding uv is on the PATH kit is handed', runs_uv=False)
        if row == 3:
            session.env['UV_PYTHON'] = str(session.folder / 'absent' / 'python.exe')
            return Breakage(row, False, True, 'UV_PYTHON names an interpreter that does not exist', runs_uv=False)
        if row == 4:
            entry = Path(rendered['shell_entry'])
            entry.unlink()
            return Breakage(row, False, True, f'the kit shell {entry.name} is removed from the kit home')
        if row == 5:
            stage_dir = session.folder / 'kit-stage'
            stage(reference(), stage_dir)
            policy = self._build_policy(stage_dir, session.folder / 'policy.toml')
            core = stage_dir / 'plugins' / 'engineering-discipline' / 'hooks' / 'uv_enforce.py'
            core.unlink()
            self.policies[str(session.folder)] = policy
            return Breakage(row, False, True, "the uv pack's checker cannot import its core: uv_enforce.py is removed from this session's copy of kit")
        if row == 6:
            return Breakage(row, False, False, 'kit has no frame dispatcher and no handler imported inside one')
        if row == 7:
            value = json.loads(shell_config.read_text(encoding='utf-8'))
            value['cli_argv'] = [str(self.settings.python), '-I', '-c', 'import time; time.sleep(600)']
            shell_config.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
            return Breakage(row, False, True, f"the kit CLI the shell runs never answers, past the shell's {value.get('timeout_s')} s deadline")
        if row == 8:
            return Breakage(row, False, False, "kit's shells are rendered files whose output to the harness the probe does not rewrite")
        raise ValueError(f'no breakage row {row}')

    def launch(self, session: Session, home: Path) -> Launch:
        if not (Path(home) / 'home.json').is_file():
            return sessions.launch_direct(session, home)
        state = session.folder / 'kit-state'
        policy = self.policies.get(str(session.folder), self.policy)
        stage_dir = policy.parent / 'kit-stage' if policy != self.policy else self.stage_dir
        env = self._kit_env(session.env, session.harness, state)
        argv = self._kit_argv(
            stage_dir, 'run', '--harness', KIT_HARNESS[session.harness], '--home', str(home),
            '--workdir', str(session.workdir), '--policy', str(policy), '--', *session.argv_tail,
        )
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        code, seconds = homes.run_process(argv, env=env, cwd=session.workdir, stdout=out, stderr=err, timeout=KIT_TIMEOUT_S)
        evidence = {'harness_stdout': out, 'kit_stderr': err}
        facts: dict = {'kit_home': 'kit home render', 'kit_staged_files': len(self.copied), **hook_timeout(Path(home))}
        runs = sorted(state.glob('runs/*/run.json'))
        if runs:
            run = json.loads(runs[-1].read_text(encoding='utf-8'))
            copy = session.evidence / 'kit-run.json'
            shutil.copyfile(runs[-1], copy)
            evidence['kit_run'] = copy
            canary = runs[-1].parent / 'canary' / 'canary.json'
            if canary.is_file():
                shutil.copyfile(canary, session.evidence / 'kit-canary.json')
                evidence['kit_canary'] = session.evidence / 'kit-canary.json'
            facts['kit_run_outcome'] = run.get('outcome')
            scrubbed = run.get('scrubbed')
            if isinstance(scrubbed, list):
                facts['kit_scrubbed'] = scrubbed
                facts['kit_scrubbed_source'] = 'run.json'
        if 'kit_scrubbed' not in facts:
            facts['kit_scrubbed'] = self.scrubbed(env)
            facts['kit_scrubbed_source'] = "kit's ALLOW list applied to the environment kit was handed (no run.json)"
        return Launch(
            invocation=homes.command_line(argv), exit_code=code, seconds=seconds, evidence=evidence, facts=facts
        )

    def scrubbed(self, env: dict[str, str]) -> list[str]:
        """The names of `env` that kit's launcher does not pass, by its ALLOW list in the staged copy."""
        source = (self.stage_dir / 'harness-kit' / 'src' / 'harness_kit' / 'launcher.py').read_text(encoding='utf-8')
        start = source.index('ALLOW = (')
        block = source[start : source.index(')', start)]
        allow = {name.upper() for name in re.findall(r"'([^']+)'", block)}
        return sorted(name for name in env if name.upper() not in allow)


ADAPTER = Baseline()
