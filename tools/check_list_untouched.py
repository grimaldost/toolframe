"""Check that a branch leaves the list of hook entries alone: no change under `toolframe/bridge/allowed/`.

    python tools/check_list_untouched.py --base-from-branch
    python tools/check_list_untouched.py --base <ref>

A build branch never rewrites the list or its parity records; only an acceptance branch's parity replay does. The
check reads the repository holding the current folder (else the one holding this file), takes the merge base of the
base and HEAD, and reads every path that differs from it: committed, staged, unstaged and untracked files git does
not ignore. It exits 1, naming each path, when one lies under `toolframe/bridge/allowed/`, and 0 otherwise.

`--base-from-branch` takes as the base the integration branch the current branch was cut from: the one named in the
branch's creation entry of its reflog when that names an `integration/` branch, else the `integration/` branch (local
or on a remote) whose merge base with HEAD is nearest to HEAD. With none it exits 2.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

LIST_FOLDER = 'toolframe/bridge/allowed/'
INTEGRATION = 'integration/'


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, encoding='utf-8',
                          check=check)


def repository() -> Path:
    for start in (Path.cwd(), Path(__file__).resolve().parent):
        done = git(start, 'rev-parse', '--show-toplevel', check=False)
        if done.returncode == 0 and done.stdout.strip():
            return Path(done.stdout.strip())
    raise SystemExit('check_list_untouched: no git repository holds the current folder or this file')


def _from_reflog(repo: Path) -> str | None:
    branch = git(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False).stdout.strip()
    if not branch:
        return None
    entries = git(repo, 'reflog', 'show', '--format=%gs', f'refs/heads/{branch}', '--', check=False)
    lines = [line for line in entries.stdout.splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[-1]
    prefix = 'branch: Created from '
    if first.startswith(prefix):
        source = first[len(prefix):].strip()
        for name in (source, source.removeprefix('refs/heads/')):
            if INTEGRATION in name and git(repo, 'rev-parse', '--verify', '--quiet', name, check=False).returncode == 0:
                return name
    return None


def _nearest_integration(repo: Path) -> str | None:
    refs = git(repo, 'for-each-ref', '--format=%(refname:short)', f'refs/heads/{INTEGRATION}',
               f'refs/remotes/*/{INTEGRATION}').stdout.split()
    best: tuple[int, str] | None = None
    for ref in refs:
        base = git(repo, 'merge-base', ref, 'HEAD', check=False).stdout.strip()
        if not base:
            continue
        distance = int(git(repo, 'rev-list', '--count', f'{base}..HEAD').stdout.strip())
        if best is None or distance < best[0]:
            best = (distance, ref)
    return best[1] if best else None


def base_from_branch(repo: Path) -> str | None:
    return _from_reflog(repo) or _nearest_integration(repo)


def changed_paths(repo: Path, base: str) -> list[str]:
    merge_base = git(repo, 'merge-base', base, 'HEAD').stdout.strip()
    # NUL-separated output: paths come verbatim, never quoted or escaped (a non-ASCII name included).
    tracked = git(repo, 'diff', '--name-only', '--no-renames', '-z', merge_base).stdout.split('\0')
    untracked = git(repo, 'ls-files', '--others', '--exclude-standard', '-z').stdout.split('\0')
    return sorted({path for path in tracked + untracked if path})


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--base-from-branch', action='store_true',
                       help='the integration branch the current branch was cut from')
    group.add_argument('--base', help='a ref to read the branch against')
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding='utf-8')  # Paths are printed as git gives them, in UTF-8.
    repo = repository()
    base = args.base or base_from_branch(repo)
    if not base:
        print('check_list_untouched: no integration branch lies behind the current branch, so there is no base')
        return 2
    try:
        paths = changed_paths(repo, base)
    except subprocess.CalledProcessError as error:
        print(f'check_list_untouched: git could not read the branch against {base}: {error.stderr.strip()}')
        return 2
    touched = [path for path in paths if path.startswith(LIST_FOLDER)]
    if touched:
        print(f'FAIL list-untouched: the branch changes {LIST_FOLDER} against {base}, which only an acceptance '
              'branch\'s parity replay rewrites:')
        for path in touched:
            print(f'  {path}')
        return 1
    print(f'ok: no change under {LIST_FOLDER} against {base} ({len(paths)} changed path'
          f'{"s" if len(paths) != 1 else ""} read)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
