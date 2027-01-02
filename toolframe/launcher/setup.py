"""`setup`: the owner's one-time work for the `real` profile, done by the launcher.

Under `<base>` (by default `~/opencode-daily`) it makes `daily/` (the roots: the clones a session starts in),
`tools/craft-collection/` (the plugins, cloned from the source at the commit `pins.toml` names, each plugin's version
checked against the table), `home/` (the home the launcher renders), `policy/` (the policy, its hash record and the
relay's ledger), `secrets/` (where the provider key's file goes) and `tools/ripgrep/` (the copy of `rg.exe` opencode's
`grep` and `glob` tools run: taken from opencode's own cache, `~/.cache/opencode/bin/rg.exe`, which is only read, when
its SHA-256 is the one `pins.toml` pins, else from PATH when it is a real executable whose `--version` says ripgrep;
nothing is downloaded, and with none taken it is listed as left to the owner, with the reason). A plugin that is a Python
project gets its environment synced. Then it writes `policy/policy.toml` with what it finds itself: the owner's folders
(`Documents` forbidden), the opencode binary, the Python interpreter the table names, the plugin roots, the global git
file (`~/.gitconfig`, else `~/.config/git/config`), the model clients the guard refuses (`fathom`, `ant`), and the
secrets: the whole `~/.config` folder and the secret files that exist, by path only (none is opened), and the ripgrep
copy with its SHA-256. It also writes the router, the longest answer and the spending ceilings `pins.toml`
proposes, and leaves the models, with their prices and providers, to the owner; but it records the text without them, so the first start shows those lines, and any edit of the owner's, as a diff
and asks for the typed confirmation: nothing is spent on a value the owner has not been shown. An existing policy is never
overwritten. It ends by listing what is left to the owner: the models, checking those values, and the key in its file.

git, uv and opencode are found on PATH by absolute entries only, never in the current folder, and never inside the
`daily/` folder (`programs`). A plugins clone with local changes, at the pinned commit or not, is left as it is and
setup stops.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from toolframe.launcher import pins as pins_mod
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import programs, pyenv, tree

DEFAULT_BASE = 'opencode-daily'
CLONE = Path('tools') / 'craft-collection'
KEY_FILE = 'provider-key.txt'
# Files and folders under the owner's profile that commonly hold credentials, beyond the launcher's own defaults
# (`~/.claude`, `~/.claude.json`, `~/.ssh`, `~/.git-credentials`, `~/.docker`, the gh folder). Each one that exists
# is listed in `owner_secrets` by its path; none is opened.
# `~/.config` is listed whole whether or not it exists (tool settings with credentials in them: a notify file, a CLI's
# login), so these exclude its subfolders.
CONFIG_FOLDER = '.config'
SECRET_CANDIDATES = ('.npmrc', '.pypirc', '.netrc', '_netrc', '.aws', '.azure', '.kube',
                     '.terraform.d', '.cargo/credentials', '.cargo/credentials.toml', '.m2/settings.xml',
                     '.gradle/gradle.properties', '.vault-token', '.pgpass', '.env')
# Hosts the session reaches directly, outside the relay: a public fetch from GitHub and uv's package downloads.
DEFAULT_HOSTS = ('github.com', 'pypi.org', 'files.pythonhosted.org')
# Model clients the guard refuses beyond its built-in list: a paid model matrix runner and the account CLI.
MODEL_CLIENTS = ('fathom', 'ant')
FILL_IN = 'FILL-IN'
CEILINGS = ('run_usd', 'day_usd', 'month_usd')
# The relay's values as the policy is first recorded, so the first start shows every value of the package as added.
UNSET = {'upstream': FILL_IN, **dict.fromkeys(CEILINGS, f'"{FILL_IN}"')}
RIPGREP = Path('tools') / 'ripgrep' / 'rg.exe'
GIT_TIMEOUT_S = 600
VERSION_TIMEOUT_S = 60


class SetupError(Exception):
    """Setup stopped; the message says why."""


@dataclass
class Result:
    base: Path
    clone: Path
    plugin_roots: list[Path]
    policy: Path
    policy_written: bool
    synced: list[Path] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    # The ripgrep copy and its SHA-256, or None when none was found.
    ripgrep: Path | None = None
    ripgrep_sha256: str | None = None


def posix(path: Path | str) -> str:
    return str(path).replace('\\', '/')


def program(name: str, environ: dict) -> str:
    """The program `name` on PATH, by absolute entries only and outside the roots setup makes; SetupError otherwise."""
    try:
        return str(programs.resolve(name, environ, _roots(environ)))
    except policy_mod.Refused as why:
        raise SetupError(str(why)) from None


def _roots(environ: dict) -> tuple[Path, ...]:
    base = environ.get(BASE_VARIABLE)
    return (Path(base) / 'daily',) if base else ()


# Set on the environment setup hands its own calls: the base folder, whose `daily/` no program may come from.
BASE_VARIABLE = 'TOOLFRAME_SETUP_BASE'


def _git(args: list[str], env: dict, cwd: Path | None = None) -> subprocess.CompletedProcess:
    git = program('git', env)
    try:
        done = subprocess.run([git, *args], cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S, check=False, encoding='utf-8',
                              errors='replace')
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SetupError(f'git {args[0]} failed: {error}') from None
    return done


def _checked(args: list[str], env: dict, cwd: Path | None = None) -> str:
    done = _git(args, env, cwd)
    if done.returncode != 0:
        raise SetupError(f'git {" ".join(args)} failed: {done.stderr.strip() or done.stdout.strip()}')
    return done.stdout


def clone(source: str, dest: Path, commit: str, env: dict) -> None:
    """The plugins' clone at `dest`, checked out at `commit`: cloned from `source`, or an earlier clone moved there.
    A clone with local changes is never touched."""
    if (dest / '.git').exists():
        if _checked(['status', '--porcelain', '--untracked-files=all'], env, dest).strip():
            raise SetupError(f'the plugins clone {posix(dest)} has local changes; setup leaves it as it is')
        head = _git(['rev-parse', 'HEAD'], env, dest).stdout.strip()
        if head == commit:
            return
        if _git(['cat-file', '-e', f'{commit}^{{commit}}'], env, dest).returncode != 0:
            _checked(['fetch', '--quiet', '--tags', source, '+refs/heads/*:refs/remotes/origin/*'], env, dest)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        _checked(['clone', '--quiet', '--no-checkout', source, posix(dest)], env)
    if _git(['cat-file', '-e', f'{commit}^{{commit}}'], env, dest).returncode != 0:
        raise SetupError(f'the plugin source {source} holds no commit {commit}')
    _checked(['-c', 'advice.detachedHead=false', 'checkout', '--quiet', '--detach', commit], env, dest)


def check_versions(clone_dir: Path, versions: dict) -> list[Path]:
    import json

    roots = []
    for name, version in versions.items():
        root = clone_dir / 'plugins' / name
        try:
            found = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')).get('version')
        except (OSError, ValueError, AttributeError):
            raise SetupError(f'the plugin {name} has no readable manifest at {posix(root)}') from None
        if found != version:
            raise SetupError(f'the plugin {name} is at {found} in the clone; the pinned version is {version}')
        roots.append(root)
    return roots


def sync(roots: list[Path], environ: dict, out: TextIO) -> list[Path]:
    synced = []
    for root in roots:
        if not pyenv.is_python_plugin(root):
            continue
        try:
            uv = program('uv', environ)
        except SetupError as why:
            raise SetupError(f'the plugin {pyenv.plugin_name(root)} is a Python project: {why}') from None
        command = pyenv.sync_command(root, uv)
        done = subprocess.run(command, env=environ, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=GIT_TIMEOUT_S, check=False, encoding='utf-8', errors='replace')
        if done.returncode != 0:
            raise SetupError(f'{pyenv.shown_command(root)} failed: {done.stderr.strip()[-2000:]}')
        out.write(f'setup: synced the environment of {pyenv.plugin_name(root)}\n')
        synced.append(root)
    return synced


def find_python(version: str | None, environ: dict) -> Path | None:
    if version and '.'.join(map(str, sys.version_info[:3])) == version:
        return Path(getattr(sys, '_base_executable', None) or sys.executable).resolve()
    try:
        uv = program('uv', environ)
    except SetupError:
        uv = None
    if not version or uv is None:
        return None
    done = subprocess.run([uv, 'python', 'find', version], env=environ, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120, check=False, encoding='utf-8', errors='replace')
    found = done.stdout.strip().splitlines()
    return Path(found[-1]) if done.returncode == 0 and found else None


def find_opencode(environ: dict) -> Path | None:
    """The opencode binary: the one on PATH, or, behind an npm shim, the binary in the shim's `node_modules`. The
    binary is never run."""
    try:
        path = Path(program('opencode', environ))
    except SetupError:
        return None
    if path.suffix.lower() == '.exe':
        return path
    for pattern in ('node_modules/*/*/bin/opencode.exe', 'node_modules/*/bin/opencode.exe'):
        hits = sorted(path.parent.glob(pattern))
        if hits:
            return hits[0]
    return None


def opencode_cache_ripgrep(profile: Path, environ: dict) -> Path:
    """Where opencode keeps the ripgrep it downloaded: `<cache>/opencode/bin/rg.exe`, the cache `XDG_CACHE_HOME` or
    `~/.cache`."""
    cache = environ.get('XDG_CACHE_HOME')
    return (Path(cache) if cache else profile / '.cache') / 'opencode' / 'bin' / 'rg.exe'


@dataclass
class Ripgrep:
    """The ripgrep copy setup took: its path, SHA-256 and the comment the policy carries above it."""

    path: Path
    sha256: str
    origin: str
    note: str


def ripgrep_version(program: Path, environ: dict) -> tuple[str | None, str]:
    """The first line of `program --version` when it starts with "ripgrep ", else None with the reason. The program
    is run by its absolute path, never searched for."""
    env = {**environ}
    programs.no_current_folder(env)
    try:
        done = subprocess.run([str(program), '--version'], cwd=str(program.parent), env=env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=VERSION_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f'{posix(program)} --version did not run ({type(error).__name__})'
    lines = done.stdout.decode('utf-8', errors='replace').splitlines()
    first = lines[0].strip() if lines else ''
    if done.returncode != 0 or not first.startswith('ripgrep '):
        return None, (f'{posix(program)} --version did not print a first line starting with "ripgrep " (exit '
                      f'{done.returncode})')
    return first, ''


def _is_executable(path: Path) -> str | None:
    """Why `path` is not a real executable (a `.cmd`, a `.bat`, a shortcut, a link, not a PE file), or None."""
    if path.suffix.lower() != '.exe':
        return f'{posix(path)}, which is not a real executable (.cmd, .bat or a shortcut)'
    if tree.is_reparse(path):
        return f'{posix(path)}, which is a link, not a real executable'
    with open(path, 'rb') as handle:
        if handle.read(2) != b'MZ':
            return f'{posix(path)}, which is not a real executable (no executable header)'
    return None


def _install(data: bytes, dest: Path, environ: dict) -> tuple[str | None, str]:
    """Write `data` beside `dest`, run its `--version` there, and move it to `dest` only when it says ripgrep; the
    version line, or None with the reason (the partial copy removed)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name('rg-partial.exe')
    partial.unlink(missing_ok=True)
    partial.write_bytes(data)
    version, why = ripgrep_version(partial, environ)
    if version is None:
        partial.unlink(missing_ok=True)
        return None, why
    os.replace(partial, dest)
    return version, ''


def copy_ripgrep(base: Path, cache: Path, environ: dict, *, pinned: str | None = None,
                 pinned_version: str | None = None) -> tuple[Ripgrep | None, str]:
    """The ripgrep copy under `base`, or None with the reason none was taken. A copy already there is kept when its
    SHA-256 is `pinned` or its `--version` says ripgrep. Else the copy in opencode's cache `cache` (only read), only
    when its SHA-256 is `pinned`; else the `rg` PATH resolves by absolute entries only, outside the roots setup makes,
    only when it is a real executable whose copy's `--version` first line starts with "ripgrep ". Nothing is
    downloaded."""
    dest = base / RIPGREP
    pin_note = (f'ripgrep {pinned_version}, the copy opencode extracts, whose SHA-256 is the one toolframe pins'
                if pinned_version else 'the copy opencode extracts, whose SHA-256 is the one toolframe pins')
    reasons = []
    if dest.is_file() and not tree.is_reparse(dest):
        data = dest.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest == pinned:
            return Ripgrep(dest, digest, 'kept', pin_note), ''
        version, why = ripgrep_version(dest, environ)
        if version is not None:
            return Ripgrep(dest, digest, 'kept', f'{version}, the first line of its --version; kept'), ''
        reasons.append(f'the copy already at {posix(dest)} is neither the pinned one nor ripgrep ({why})')
    cache = Path(cache)
    if cache.is_file():
        data = cache.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest == pinned:
            dest.parent.mkdir(parents=True, exist_ok=True)
            partial = dest.with_name('rg-partial.exe')
            partial.unlink(missing_ok=True)
            partial.write_bytes(data)
            os.replace(partial, dest)
            return Ripgrep(dest, digest, posix(cache), pin_note), ''
        reasons.append(f'the copy in opencode\'s cache ({posix(cache)}) has the SHA-256 {digest}, not the pinned '
                       f'SHA-256 {pinned}')
    else:
        reasons.append(f'none in opencode\'s cache ({posix(cache)})')
    try:
        source = programs.resolve('rg', environ, _roots(environ))
    except policy_mod.Refused as refusal:
        reasons.append(str(refusal))
        return None, '; '.join(reasons)
    problem = _is_executable(source)
    if problem:
        reasons.append(f'PATH holds {problem}')
        return None, '; '.join(reasons)
    data = source.read_bytes()
    version, why = _install(data, dest, environ)
    if version is None:
        reasons.append(f'PATH holds {posix(source)}, refused: {why}')
        return None, '; '.join(reasons)
    note = f'{version}, the first line of its --version; taken from PATH ({posix(source)})'
    return Ripgrep(dest, hashlib.sha256(data).hexdigest(), posix(source), note), ''


def ripgrep_lines(path: Path, digest: str, note: str | None = None) -> list[str]:
    return [*([f'# {note}'] if note else []), f'ripgrep = {_q(path)}', f'ripgrep_sha256 = "{digest}"']


def owner_secrets(profile: Path) -> list[Path]:
    """`~/.config`, whole, and each secret candidate that exists, by path; none is opened."""
    return [profile / CONFIG_FOLDER, *(profile / name for name in SECRET_CANDIDATES if os.path.lexists(profile / name))]


def git_global_config(profile: Path) -> Path | None:
    """The owner's global git file: `~/.gitconfig`, else git's other place for it, `~/.config/git/config` (inside the
    closed `~/.config`: the launcher reads it and renders a copy, the session never reads it)."""
    for path in (profile / '.gitconfig', profile / CONFIG_FOLDER / 'git' / 'config'):
        if path.is_file():
            return path
    return None


def forbidden_roots(profile: Path, environ: dict) -> list[Path]:
    found = [profile / 'Documents']
    temp = environ.get('TEMP') or environ.get('TMP')
    if temp and (Path(temp) / 'claude').is_dir():
        found.append(Path(temp) / 'claude')
    return found


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b''


def names_ripgrep(path: Path) -> bool:
    """Whether the policy at `path` sets the `ripgrep` field (a comment naming ripgrep, as every policy setup writes
    has, does not count); a policy that is not TOML does not."""
    try:
        return 'ripgrep' in tomllib.loads(_read(path).decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False


def _q(value: Path | str) -> str:
    import json

    return json.dumps(posix(value), ensure_ascii=False)


def _list(values: list) -> str:
    if not values:
        return '[]'
    return '[\n' + ''.join(f'  {_q(v)},\n' for v in values) + ']'


def _relay_lines(key_file: Path, relay: dict | None) -> list[str]:
    """The `[relay]` table's lines and a price table to fill in: the values of `relay`, or places for them. No model is
    proposed: which ones a session may use is the owner's choice."""
    relay = relay or {'upstream': FILL_IN, 'run_usd': 8, 'day_usd': 10, 'month_usd': 25}
    return [
        f'upstream = {_q(relay["upstream"])}   # the provider\'s base URL; the relay calls <upstream>/v1/chat/completions',
        f'key_file = {_q(key_file)}   # a file holding only the provider key',
        f'model = {_q(FILL_IN)}      # the id of the model a session starts with, one of the tables below',
        *([f'max_output_tokens = {relay["max_output_tokens"]}   # the longest answer, in tokens']
          if 'max_output_tokens' in relay else []),
        *(f'{name} = {relay[name]}' for name in CEILINGS),
        '',
        '# One table for each model a session may use, named after its id. The prices are in USD per million tokens, from',
        "# the model's page; the input price is the one of a cache write, when it has one, since it is the dearest. With a",
        '# router as the upstream, providers names the only companies it may send the model to: the one you pay.',
        f'[relay.prices.{_q(FILL_IN)}]',
        'input_usd_per_mtok = -1',
        'output_usd_per_mtok = -1',
        f'providers = [{_q(FILL_IN)}]',
    ]


def policy_text(*, base: Path, profile: Path, environ: dict, plugin_roots: list[Path], python: Path | None,
                opencode: Path | None, ripgrep: Ripgrep | None = None, relay: dict | None = None,
                filled: bool = True) -> str:
    """The policy setup writes. `relay` is the table of `pins.toml` with the values it proposes; `filled=False` gives
    the same text with those values left to fill in, which is what setup records."""
    gitconfig = git_global_config(profile)
    first = ('# Name your models in the [relay] tables below and check the values; the first start shows them and asks you to type "record".' if relay else
             '# Fill in the [relay] table below; the first start shows your changes and asks you to type "record".')
    lines = [
        '# The launcher\'s policy for daily use (profile "real"), written by toolframe setup.',
        first,
        '# Every later change is shown and confirmed the same way.',
        '',
        'profile = "real"',
        'boundary = "same-user"   # the only boundary built',
        'credential = "none"      # no push credential: push and gh fail inside a session',
        '',
        '# Where a session may start: the clones made for daily use.',
        f'roots = {_list([base / "daily"])}',
        '',
        '# Folders no session reads or starts in.',
        f'forbidden_roots = {_list(forbidden_roots(profile, environ))}',
        '',
        '# Added to the launcher\'s default secrets; setup lists the files it found, by path. Add any other.',
        f'owner_secrets = {_list(owner_secrets(profile))}',
        '',
    ]
    if gitconfig is not None:
        lines += [f'git_global_config = {_q(gitconfig)}', '']
    lines += [
        '# Hosts the session reaches directly, outside the relay (each one is traffic the relay neither logs nor',
        '# refuses).',
        f'hosts = {_list(list(DEFAULT_HOSTS))}',
        '',
        '# Model clients the guard refuses beyond its own list: fathom runs paid model matrices, ant is the account CLI.',
        f'model_clients = {_list(list(MODEL_CLIENTS))}',
        '',
        f'opencode_bin = {_q(opencode) if opencode else _q(FILL_IN + ": the opencode binary")}',
        f'python = {_q(python) if python else _q(FILL_IN + ": the Python interpreter")}',
        '',
        '# The copy of ripgrep opencode\'s grep and glob run, and its SHA-256; a start refuses when the copy changed.',
        *(ripgrep_lines(ripgrep.path, ripgrep.sha256, ripgrep.note) if ripgrep
          else ['# (no ripgrep was taken: see what setup lists as left to you)']),
        '',
        f'plugin_roots = {_list(plugin_roots)}',
        '',
        '# Variables taken from your environment into the session, for plugins that need them; none by default. Each',
        '# is <NAME>_HOME for a plugin of plugin_roots (fathom reads FATHOM_HOME). The searches of mantis-research need',
        '# MANTIS_HOME, an absolute path of a folder outside the plugin folders and under one of the roots above, since',
        "# the session's file tools cannot read the results elsewhere. A folder beside the clones does, for example",
        f'# {posix(base / "daily" / "mantis")}',
        '# Add that plugin to plugin_roots, set the variable and take the line out of its comment.',
        '# session_env = ["MANTIS_HOME"]',
        '',
        '# Plugin MCP servers, tool by tool; all are denied without this table. A listed tool\'s calls are not',
        '# judged by the guard.',
        '# [mcp_servers]',
        '# convoy = ["convoy_status"]',
        '',
        '# The relay keeps the provider key and stops spending at the ceilings below (USD; day and month in UTC).',
        '[relay]',
        *_relay_lines(base / 'secrets' / KEY_FILE, relay if filled or relay is None else UNSET),
        '',
    ]
    return '\n'.join(lines)


def run(base: Path | None = None, *, source: str | None = None, environ: dict | None = None, pins: dict | None = None,
        python: Path | None = None, opencode_bin: Path | None = None, out: TextIO | None = None,
        ripgrep_cache: Path | None = None) -> Result:
    environ = dict(os.environ if environ is None else environ)
    out = sys.stdout if out is None else out
    pins = pins_mod.load() if pins is None else pins
    source = source or pins['source']
    profile_value = environ.get('USERPROFILE') or environ.get('HOME')
    if not profile_value:
        raise SetupError('neither USERPROFILE nor HOME is set, so the owner\'s folders are unknown')
    profile = Path(profile_value)
    base = Path(os.path.abspath(base if base is not None else profile / DEFAULT_BASE))
    environ[BASE_VARIABLE] = str(base)
    for folder in ('daily', 'home', 'policy', 'secrets', 'tools'):
        (base / folder).mkdir(parents=True, exist_ok=True)
    git_env = {**environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never'}
    dest = base / CLONE
    out.write(f'setup: cloning the plugins from {source} at {pins["commit"][:12]} into {posix(dest)}\n')
    clone(source, dest, pins['commit'], git_env)
    roots = check_versions(dest, pins['plugins'])
    out.write('setup: plugins ' + ', '.join(f'{name} {version}' for name, version in pins['plugins'].items()) + '\n')
    synced = sync(roots, environ, out)
    python = Path(python) if python else find_python(pins.get('python'), environ)
    opencode = Path(opencode_bin) if opencode_bin else find_opencode(environ)
    cache = Path(ripgrep_cache) if ripgrep_cache else opencode_cache_ripgrep(profile, environ)
    rg, rg_why = copy_ripgrep(base, cache, environ, pinned=pins.get('ripgrep_sha256'),
                              pinned_version=pins.get('ripgrep_version'))
    if rg is not None:
        origin = 'kept' if rg.origin == 'kept' else f'taken from {rg.origin}'
        out.write(f'setup: ripgrep for opencode\'s grep and glob: {posix(rg.path)} ({origin}; {rg.note})\n')
    policy_file = base / 'policy' / 'policy.toml'
    home = base / 'home'
    result = Result(base=base, clone=dest, plugin_roots=roots, policy=policy_file, policy_written=False,
                    synced=synced, ripgrep=rg.path if rg else None, ripgrep_sha256=rg.sha256 if rg else None)
    if policy_file.exists() or policy_file.is_symlink():
        out.write(f'setup: the policy {posix(policy_file)} exists; left as it is\n')
        if rg is not None and not names_ripgrep(policy_file):
            out.write('setup: add these lines to it, so opencode\'s grep and glob work (the next start shows '
                      'the change and asks you to type "record"):\n')
            for line in ripgrep_lines(rg.path, rg.sha256, rg.note):
                out.write(f'  {line}\n')
        return result
    relay = pins.get('relay')
    text, blank = (policy_text(base=base, profile=profile, environ=environ, plugin_roots=roots, python=python,
                               opencode=opencode, ripgrep=rg, relay=relay, filled=filled) for filled in (True, False))
    with open(policy_file, 'xb') as handle:  # never over a file that appeared meanwhile
        handle.write(text.encode('utf-8'))
    policy_mod.record_bytes(policy_file, blank.encode('utf-8'))
    result.policy_written = True
    out.write(f'setup: wrote the policy {posix(policy_file)}\n' if relay else
              f'setup: wrote and recorded the policy {posix(policy_file)}\n')
    command = ('toolframe run' if base == Path(os.path.abspath(profile / DEFAULT_BASE))
               else f'toolframe run --policy "{posix(policy_file)}" --home "{posix(home)}"')
    out.write(f'setup: start a session from a clone: cd into it under {posix(base / "daily")}, then\n'
              f'  {command}\n'
              + ('  (the first start shows the provider, the models, the prices and the ceilings, and asks you to type '
                 '"record")\n' if relay else
                 '  (the first start shows your changes to the policy and asks you to type "record")\n'))
    left = [
        *(['the models: relay.model, and one relay.prices table for each model a session may use, with its two prices '
           'and the companies that may serve it (providers)',
           f'the values: check the provider {relay["upstream"]} and the '
           f'ceilings of {relay["run_usd"]} USD a run, {relay["day_usd"]} a day and {relay["month_usd"]} a month; '
           f'change any of them in {posix(policy_file)}'] if relay else
          ['the provider: relay.upstream, the provider\'s base URL',
           'the model: relay.model, and the same id as the name of the relay.prices table',
           'the price: input_usd_per_mtok and output_usd_per_mtok, from the provider\'s price page, and with a router '
           'the providers']),
        (f'the key: the provider key alone in {posix(base / "secrets" / KEY_FILE)} (give the key a credit limit at '
         'the provider)'),
    ]
    if opencode is None:
        left.append('the opencode binary: opencode_bin (none was found on PATH)')
    if python is None:
        left.append(f'the Python interpreter: python (no Python {pins.get("python")} was found)')
    if rg is None:
        left.append(f'ripgrep: opencode\'s grep and glob need rg.exe, and setup took none: {rg_why}; install ripgrep '
                    'so rg.exe is on PATH (for example winget install BurntSushi.ripgrep.MSVC), then run toolframe '
                    'setup again and add the lines it prints to the policy')
    result.left = left
    out.write(f'setup: what is left to you, in {posix(policy_file)}:\n')
    for number, item in enumerate(left, 1):
        out.write(f'  {number}. {item}\n')
    return result
