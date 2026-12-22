"""The start checks of the repositories a session reaches: their remotes and their local configuration.

Checked repositories: the start folder's repository and every repository under the start roots (a walk for `.git`
entries that never follows a link, submodule configurations included). Each check runs git under the session's
rendered configuration (`env`), so `insteadOf` rewriting and the included global file apply as in the session.

- every mode and profile: a repository whose local or worktree configuration (or a submodule's) sets a key that runs
  a program or reaches a credential (`LOCAL_KEYS`) is refused; a `core.hooksPath` naming a relative, tracked folder
  of the same work tree, clean against `HEAD` with no untracked file, is allowed;
- `test`: no remote may push;
- `real`, `none` and `token`: every effective remote URL and push URL (`git remote get-url [--push] --all`) is HTTPS
  or HTTP on a loopback address, so is every `insteadOf`/`pushInsteadOf` result (`git config --get-regexp`, includes
  followed), and no URL carries user information; in `none` no `credential.helper` and no `http.extraheader` may
  remain effective;
- `real`, `token` and `owner`: every remote is on a loopback address (the test path until the separate-user wave).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from toolframe.launcher import tree
from toolframe.launcher.policy import Refused, is_loopback_host

GIT_TIMEOUT_S = 30
NO_PUSH = ('no_push', 'no-push', 'disabled', '')
LOCAL_KEYS = re.compile(
    r'^(credential\..*|include.*|url\..*|http\.(.*\.)?extraheader|core\.sshcommand|core\.hookspath|core\.fsmonitor|'
    r'core\.pager|core\.editor|core\.askpass|sequence\.editor|filter\..*|diff\..*\.textconv)$',
    re.IGNORECASE,
)
SCP_LIKE = re.compile(r'^[^/\\:]+@[^/\\:]+:')


def git(args: list[str], cwd: Path, env: dict) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(['git', *args], cwd=str(cwd), env=env, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=GIT_TIMEOUT_S, check=False,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Refused(f'git could not run in {cwd}: {type(error).__name__}') from None


def listing(args: list[str], cwd: Path, env: dict) -> subprocess.CompletedProcess:
    """A `git config` listing: exit 0 (found) or 1 (nothing found); any other exit is refused."""
    proc = git(args, cwd, env)
    if proc.returncode not in (0, 1):
        raise Refused(f'git {" ".join(args[:2])} in {cwd} failed with exit {proc.returncode}')
    return proc


def work_tree_top(folder: Path, env: dict) -> Path | None:
    proc = git(['rev-parse', '--show-toplevel'], folder, env)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(os.path.abspath(proc.stdout.strip()))


def _git_dir_of(entry: Path) -> Path:
    """The git folder a `.git` entry names: itself when a folder, the `gitdir:` target when a file. Refused for a
    file that cannot be read or holds no `gitdir:` line, since git might still read it."""
    if entry.is_dir():
        return entry
    try:
        text = entry.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeDecodeError) as error:
        raise Refused(f'the git file {entry} cannot be read: {type(error).__name__}') from None
    if not text.startswith('gitdir:') or not text[len('gitdir:'):].strip():
        raise Refused(f'the git file {entry} is malformed (no gitdir: line)')
    target = Path(text[len('gitdir:'):].strip())
    return target if target.is_absolute() else (entry.parent / target).resolve()


def repositories(roots: list[Path], start: Path | None, refuse_links: bool = True) -> list[tuple[Path, Path]]:
    """(work tree, git folder) of every repository under `roots` and of the start folder's, in walk order. A link
    or junction under a root is refused, or, with `refuse_links` false, not followed."""
    found: dict[str, tuple[Path, Path]] = {}

    def add(top: Path, entry: Path) -> None:
        found.setdefault(tree.norm(top), (top, _git_dir_of(entry)))

    if start is not None and (start / '.git').exists():
        add(start, start / '.git')
    for root in roots:
        stack = [Path(root)]
        while stack:
            folder = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for item in entries:
                if tree._is_reparse(item):
                    if not refuse_links:
                        continue
                    raise Refused(f'a reparse point (link or junction) lies under the root {root}: {item.path}')
                if item.name == '.git':
                    add(folder, Path(item.path))
                elif item.is_dir(follow_symlinks=False):
                    stack.append(Path(item.path))
    return list(found.values())


def config_files(gitdir: Path) -> list[Path]:
    """The local configuration files of a git folder: `config`, `config.worktree`, the common folder's, and every
    submodule's under `modules/`."""
    out: list[Path] = []
    folders = [gitdir]
    common = gitdir / 'commondir'
    if common.is_file():
        try:
            target = Path(common.read_text(encoding='utf-8').strip())
            folders.append(target if target.is_absolute() else (gitdir / target).resolve())
        except OSError:
            pass
    for folder in folders:
        for name in ('config', 'config.worktree'):
            if (folder / name).is_file():
                out.append(folder / name)
        modules = folder / 'modules'
        if modules.is_dir():
            out += [p for p in tree.files(modules) if p.name in ('config', 'config.worktree')]
    return out


def _file_entries(path: Path, env: dict) -> list[tuple[str, str]]:
    proc = git(['config', '--file', str(path), '--list', '--null'], path.parent, env)
    if proc.returncode not in (0, 1):
        raise Refused(f'git could not read the configuration {path}')
    out = []
    for item in proc.stdout.split('\0'):
        if item:
            key, _, value = item.partition('\n')
            out.append((key, value))
    return out


def hooks_path_problem(top: Path, value: str, env: dict) -> str | None:
    """Why a local `core.hooksPath` is refused, or None for a relative, tracked, clean folder of the work tree."""
    if not value or os.path.isabs(value) or value.startswith(('~', '/', '\\')) or re.match(r'^[A-Za-z]:', value):
        return f'core.hooksPath {value!r} is not a relative folder of the work tree'
    folder = (top / value).resolve()
    if not tree.within(folder, top) or not folder.is_dir():
        return f'core.hooksPath {value!r} lies outside the work tree or is not a folder'
    tracked = git(['ls-files', '--', value], top, env)
    if tracked.returncode != 0 or not tracked.stdout.strip():
        return f'core.hooksPath {value!r} is not a tracked folder'
    # Line endings only are not a change: a clone made under the machine's core.autocrlf=true holds CRLF files over
    # LF blobs, and the session reads no system file. Any change of content still shows.
    status = git(['--no-optional-locks', '-c', 'core.autocrlf=true', 'status', '--porcelain', '--untracked-files=all',
                  '--', value], top, env)
    if status.returncode != 0 or status.stdout.strip():
        said = (status.stdout.strip() or status.stderr.strip()).splitlines()[:1]
        return (f'core.hooksPath {value!r} is not clean against HEAD (a change or an untracked file; git status exit '
                f'{status.returncode}: {said[0] if said else "no output"})')
    return None


def local_problems(top: Path, gitdir: Path, env: dict) -> list[str]:
    problems = []
    for path in config_files(gitdir):
        for key, value in _file_entries(path, env):
            if not LOCAL_KEYS.match(key):
                continue
            if key.lower() == 'core.hookspath' and path.parent == gitdir:
                why = hooks_path_problem(top, value, env)
                if why is None:
                    continue
                problems.append(f'{why} ({path})')
                continue
            problems.append(f'{path} sets {key}')
    return problems


def remote_names(top: Path, env: dict) -> list[str]:
    proc = git(['remote'], top, env)
    if proc.returncode != 0:
        raise Refused(f'git could not list the remotes of {top}')
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def effective_urls(top: Path, env: dict) -> dict[str, dict[str, list[str]]]:
    """Per remote, its effective fetch and push URLs, after `insteadOf` rewriting."""
    out = {}
    for name in remote_names(top, env):
        fetch = git(['remote', 'get-url', '--all', name], top, env)
        push = git(['remote', 'get-url', '--push', '--all', name], top, env)
        if fetch.returncode != 0 or push.returncode != 0:
            raise Refused(f'git could not read the URLs of remote {name!r} of {top}')
        out[name] = {'url': fetch.stdout.split(), 'push': push.stdout.split()}
    return out


def rewrites(top: Path, env: dict) -> list[str]:
    """The URL bases every `insteadOf` and `pushInsteadOf` rewrites to, includes followed."""
    proc = listing(['config', '--get-regexp', r'^url\..*\.(insteadof|pushinsteadof)$'], top, env)
    out = []
    for line in proc.stdout.splitlines():
        key = line.split(' ', 1)[0]
        lowered = key.lower()
        suffix = '.pushinsteadof' if lowered.endswith('.pushinsteadof') else '.insteadof'
        out.append(key[len('url.'):len(key) - len(suffix)])
    return out


def has_userinfo(url: str) -> bool:
    parts = urlsplit(url)
    return bool(parts.scheme and parts.netloc and '@' in parts.netloc) or bool(SCP_LIKE.match(url))


def https_or_loopback(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme == 'https' and parts.hostname:
        return True
    return parts.scheme == 'http' and is_loopback_host(parts.hostname)


def on_loopback(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ('http', 'https') and is_loopback_host(parts.hostname)


def is_local_url(url: str) -> bool:
    """Whether git reaches `url` as a local path or a `file:` URL, where a push needs no credential."""
    text = url.strip()
    if text.lower().startswith('file:'):
        return True
    if '://' in text:
        return False
    if re.match(r'^[A-Za-z]:[\\/]', text):
        return True
    if re.match(r'^[^/\\]+:', text):
        return False
    return bool(text)


def pushable(urls: dict[str, list[str]]) -> bool:
    return any(u.strip().lower() not in NO_PUSH for u in urls['push'])


def effective_values(top: Path, env: dict, pattern: str, plain: str) -> list[str]:
    """The keys matching `pattern` that stay set, read in git's order (includes and the command scope followed): an
    empty value of the plain key `plain` clears every value before it, an empty value of a URL-scoped key clears
    that key's."""
    proc = listing(['config', '--get-regexp', pattern], top, env)
    values: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition(' ')
        key = key.lower()
        if value.strip() == '':
            if key == plain:
                values = {}
            else:
                values[key] = []
        else:
            values.setdefault(key, []).append(value)
    return sorted(k for k, v in values.items() if v)


def check(policy, start: Path, env: dict) -> list[dict]:
    """Every repository check of `policy` for a start in `start`; Refused naming the repository. The repositories
    checked, with their remotes' push capability."""
    top = work_tree_top(start, env)
    # The real profile checks every repository under its roots. The test profile checks the start's work tree in
    # full, and in the other trees under the test roots refuses only a remote that pushes without a credential (a
    # local path or file: URL): a test session carries none, so a network remote there cannot push.
    if not policy.real:
        for repo, _ in repositories(list(policy.test_roots), None, refuse_links=False):
            if top is not None and tree.norm(repo) == tree.norm(top):
                continue
            for name, found in effective_urls(repo, env).items():
                for url in found['url'] + found['push']:
                    if is_local_url(url):
                        raise Refused(f'the repository {repo}: remote {name!r} ({url}) pushes without a credential')
    checked = repositories(list(policy.start_roots) if policy.real else [], top)
    seen = []
    for repo, gitdir in checked:
        problems = local_problems(repo, gitdir, env)
        if problems:
            raise Refused(f'the repository {repo}: {problems[0]}')
        urls = effective_urls(repo, env)
        seen.append({'repository': str(repo), 'remotes': {n: pushable(u) for n, u in urls.items()}})
        if not policy.real:
            for name, found in urls.items():
                if pushable(found):
                    raise Refused(f'the repository {repo}: remote {name!r} can push')
            continue
        every = [u for found in urls.values() for u in found['url'] + found['push']]
        for url in every:
            if has_userinfo(url):
                raise Refused(f'the repository {repo}: a remote URL carries user information')
        if policy.credential in ('none', 'token'):
            for url in every:
                if not https_or_loopback(url):
                    raise Refused(f'the repository {repo}: remote URL {url} is neither HTTPS nor HTTP on a loopback '
                                  'address')
            for base in rewrites(repo, env):
                if not https_or_loopback(base):
                    raise Refused(f'the repository {repo}: an insteadOf rewrites to {base}, which is neither HTTPS '
                                  'nor HTTP on a loopback address')
        if policy.credential in ('token', 'owner'):
            for url in every:
                if not on_loopback(url):
                    raise Refused(f'the repository {repo}: credential {policy.credential!r} is the test path, and '
                                  f'remote URL {url} is not on a loopback address')
        if policy.credential == 'none':
            helpers = effective_values(repo, env, r'^credential\.(.*\.)?helper$', 'credential.helper')
            if helpers:
                raise Refused(f'the repository {repo}: {helpers[0]} stays set under credential "none"')
            headers = effective_values(repo, env, r'^http\.(.*\.)?extraheader$', 'http.extraheader')
            if headers:
                raise Refused(f'the repository {repo}: {headers[0]} stays set under credential "none"')
    if top is not None and not policy.real:
        if not any(tree.within(start, r) for r in policy.test_roots):
            raise Refused(f'the working folder {start} is outside the test roots')
    return seen
