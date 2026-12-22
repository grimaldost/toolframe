"""git as the guard reads it: a git command line's options read as git reads them (bundled short options split,
unambiguous long prefixes expanded), and a repository's local facts read without the network.

The repository facts come from git itself, run with `-c core.fsmonitor=false` so that no configured program runs:
the effective configuration (`git config --list`, includes followed, the command's own `-c` given), the current
branch, the default branch from `refs/remotes/<remote>/HEAD` (both `main` and `master` when it is absent), the
`core.hooksPath` folder from the repository's local configuration, the files a push changes and the files a commit
stages. Each answer is cached for the call.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
from dataclasses import dataclass, field

BUILTINS = {
    'add', 'am', 'annotate', 'apply', 'archive', 'bisect', 'blame', 'branch', 'bundle', 'cat-file', 'check-attr',
    'check-ignore', 'check-mailmap', 'check-ref-format', 'checkout', 'checkout-index', 'cherry', 'cherry-pick',
    'citool', 'clean', 'clone', 'column', 'commit', 'commit-graph', 'commit-tree', 'config', 'count-objects',
    'credential', 'credential-cache', 'credential-store', 'describe', 'diff', 'diff-files', 'diff-index',
    'diff-tree', 'difftool', 'fast-export', 'fast-import', 'fetch', 'fetch-pack', 'filter-branch', 'for-each-ref',
    'for-each-repo', 'format-patch', 'fsck', 'gc', 'get-tar-commit-id', 'grep', 'gui', 'hash-object', 'help',
    'http-push', 'index-pack', 'init', 'instaweb', 'interpret-trailers', 'log', 'ls-files', 'ls-remote', 'ls-tree',
    'mailinfo', 'mailsplit', 'maintenance', 'merge', 'merge-base', 'merge-file', 'merge-tree', 'mktag', 'mktree',
    'mv', 'name-rev', 'notes', 'pack-objects', 'pack-refs', 'prune', 'pull', 'push', 'range-diff', 'read-tree',
    'rebase', 'reflog', 'remote', 'repack', 'replace', 'request-pull', 'rerere', 'reset', 'restore', 'rev-list',
    'rev-parse', 'revert', 'rm', 'send-email', 'send-pack', 'shortlog', 'show', 'show-branch', 'show-ref',
    'sparse-checkout', 'stage', 'stash', 'status', 'stripspace', 'submodule', 'subtree', 'switch', 'symbolic-ref',
    'tag', 'unpack-objects', 'update-index', 'update-ref', 'var', 'verify-commit', 'verify-pack', 'verify-tag',
    'version', 'whatchanged', 'worktree', 'write-tree', 'init-db', 'lfs', 'gitk', 'scalar', 'sh-i18n', 'backfill',
    'replay', 'diagnose', 'hook', 'refs', 'last-modified',
}
GLOBAL_VALUE = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env', '--exec-path',
                '--super-prefix', '--list-cmds', '--attr-source'}
GLOBAL_LONG = ['--git-dir', '--work-tree', '--namespace', '--config-env', '--exec-path', '--paginate', '--no-pager',
               '--bare', '--no-replace-objects', '--literal-pathspecs', '--glob-pathspecs', '--noglob-pathspecs',
               '--icase-pathspecs', '--no-optional-locks', '--super-prefix', '--list-cmds', '--attr-source',
               '--help', '--version', '--html-path', '--man-path', '--info-path', '--no-lazy-fetch',
               '--no-advice']

# The long options each subcommand takes, for expanding an unambiguous prefix as git does.
SUB_LONG = {
    'push': ['--all', '--branches', '--mirror', '--tags', '--follow-tags', '--delete', '--force',
             '--force-with-lease', '--force-if-includes', '--no-verify', '--verify', '--dry-run', '--porcelain',
             '--prune', '--set-upstream', '--repo', '--receive-pack', '--exec', '--push-option', '--atomic',
             '--no-atomic', '--thin', '--no-thin', '--quiet', '--verbose', '--progress', '--recurse-submodules',
             '--ipv4', '--ipv6', '--signed', '--no-signed', '--no-force-with-lease', '--no-follow-tags'],
    'commit': ['--all', '--patch', '--reuse-message', '--reedit-message', '--fixup', '--squash', '--reset-author',
               '--short', '--branch', '--porcelain', '--long', '--null', '--file', '--author', '--date',
               '--message', '--template', '--signoff', '--no-signoff', '--trailer', '--no-verify', '--verify',
               '--allow-empty', '--allow-empty-message', '--cleanup', '--edit', '--no-edit', '--amend',
               '--no-post-rewrite', '--include', '--only', '--pathspec-from-file', '--pathspec-file-nul',
               '--untracked-files', '--verbose', '--quiet', '--dry-run', '--status', '--no-status', '--gpg-sign',
               '--no-gpg-sign'],
    'tag': ['--annotate', '--sign', '--no-sign', '--local-user', '--force', '--delete', '--verify', '--list',
            '--sort', '--contains', '--no-contains', '--merged', '--no-merged', '--points-at', '--message',
            '--file', '--trailer', '--edit', '--cleanup', '--create-reflog', '--column', '--format', '--color',
            '--ignore-case', '--omit-empty'],
    'config': ['--global', '--system', '--local', '--worktree', '--file', '--blob', '--get', '--get-all',
               '--get-regexp', '--get-urlmatch', '--replace-all', '--add', '--unset', '--unset-all',
               '--rename-section', '--remove-section', '--list', '--fixed-value', '--edit', '--get-color',
               '--get-colorbool', '--type', '--bool', '--int', '--bool-or-int', '--bool-or-str', '--path',
               '--expiry-date', '--no-type', '--null', '--name-only', '--includes', '--no-includes',
               '--show-origin', '--show-scope', '--default', '--comment', '--all', '--regexp', '--value', '--url'],
    'clone': ['--template', '--local', '--shared', '--no-hardlinks', '--reference', '--reference-if-able',
              '--dissociate', '--quiet', '--verbose', '--progress', '--server-option', '--no-checkout', '--bare',
              '--mirror', '--origin', '--branch', '--revision', '--upload-pack', '--depth', '--shallow-since',
              '--shallow-exclude', '--single-branch', '--no-single-branch', '--no-tags', '--tags',
              '--recurse-submodules', '--shallow-submodules', '--no-shallow-submodules', '--remote-submodules',
              '--separate-git-dir', '--ref-format', '--jobs', '--sparse', '--reject-shallow', '--filter',
              '--also-filter-submodules', '--bundle-uri', '--config'],
    'init': ['--quiet', '--bare', '--template', '--separate-git-dir', '--object-format', '--ref-format',
             '--initial-branch', '--shared'],
    'symbolic-ref': ['--delete', '--quiet', '--short', '--recurse', '--no-recurse'],
    'update-ref': ['--no-deref', '--create-reflog', '--stdin', '--batch-updates'],
    'remote': ['--verbose'],
    'merge': ['--message', '--file', '--no-verify', '--verify', '--no-gpg-sign', '--gpg-sign', '--squash',
              '--commit', '--no-commit', '--edit', '--no-edit', '--ff', '--no-ff', '--ff-only', '--abort',
              '--continue', '--quit', '--strategy', '--strategy-option', '--log', '--no-log', '--stat', '--signoff',
              '--allow-unrelated-histories', '--autostash', '--into-name'],
    'stash': ['--message', '--keep-index', '--patch', '--staged', '--include-untracked', '--all', '--quiet'],
}
SUB_SHORT_VALUE = {
    'push': {'o'}, 'commit': {'m', 'F', 'c', 'C', 't', 'u'}, 'tag': {'m', 'F', 'u'}, 'config': {'f'},
    'clone': {'o', 'b', 'u', 'c', 'j'}, 'merge': {'m', 'F', 's', 'X'}, 'stash': {'m'},
}
SUB_LONG_VALUE = {'--repo', '--receive-pack', '--exec', '--push-option', '--reuse-message', '--reedit-message',
                  '--fixup', '--squash', '--file', '--author', '--date', '--message', '--template', '--trailer',
                  '--cleanup', '--pathspec-from-file', '--local-user', '--sort', '--contains', '--no-contains',
                  '--merged', '--no-merged', '--points-at', '--format', '--blob', '--type', '--default',
                  '--comment', '--reference', '--reference-if-able', '--server-option', '--origin', '--branch',
                  '--revision', '--upload-pack', '--depth', '--shallow-since', '--shallow-exclude',
                  '--separate-git-dir', '--ref-format', '--jobs', '--filter', '--bundle-uri', '--config',
                  '--object-format', '--initial-branch', '--strategy', '--strategy-option', '--into-name'}


def expand_long(option: str, known: list[str]) -> list[str]:
    """The long options an option names: itself when exact, else every known option it is a prefix of."""
    name = option.split('=', 1)[0]
    if name in known:
        return [name]
    if name.startswith('--no-') and '--' + name[5:] in known and False:
        return [name]
    return [k for k in known if k.startswith(name)] if len(name) > 2 else []


@dataclass
class Global:
    configs: list[str] = field(default_factory=list)  # `key=value` of -c, and `key=ENV` of --config-env
    config_env: list[str] = field(default_factory=list)
    dir_value: str | None = None
    git_dir: bool = False
    sub: str | None = None
    index: int = 0  # the subcommand's index in the arguments


def global_options(values: list[str | None]) -> Global | None:
    """git's own options before the subcommand; None when one of them cannot be read."""
    found = Global()
    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            return None
        if not v.startswith('-') or v == '-':
            found.sub = v
            found.index = k
            return found
        if v == '--':
            k += 1
            continue
        name = v
        value = None
        if v.startswith('--'):
            matches = expand_long(v, GLOBAL_LONG)
            name = matches[0] if len(matches) == 1 else v.split('=', 1)[0]
            if '=' in v:
                value = v.split('=', 1)[1]
        elif v.startswith('-C') and len(v) > 2:
            name, value = '-C', v[2:]
        elif v.startswith('-c') and len(v) > 2:
            name, value = '-c', v[2:]
        if name in GLOBAL_VALUE and value is None:
            value = values[k + 1] if k + 1 < len(values) else ''
            if value is None:
                return None
            k += 1
        if name == '-c':
            found.configs.append(value or '')
        elif name == '--config-env':
            found.config_env.append(value or '')
        elif name == '-C':
            found.dir_value = value if found.dir_value is None else ntpath.join(found.dir_value, value or '')
        elif name == '--git-dir':
            found.git_dir = True
        k += 1
    return found


@dataclass
class Opt:
    name: str  # the long name or the single short letter with its dash
    value: str | None = None


def sub_options(sub: str, values: list[str | None]) -> tuple[list[Opt], list[str | None]]:
    """A subcommand's options (bundles split, prefixes expanded) and its operands, in order."""
    known = SUB_LONG.get(sub, [])
    short_value = SUB_SHORT_VALUE.get(sub, set())
    opts: list[Opt] = []
    operands: list[str | None] = []
    k = 0
    ended = False
    while k < len(values):
        v = values[k]
        if v is None or ended or not v.startswith('-') or v == '-':
            operands.append(v)
            k += 1
            continue
        if v == '--':
            ended = True
            k += 1
            continue
        if v.startswith('--'):
            matches = expand_long(v, known) if known else [v.split('=', 1)[0]]
            if not matches:
                matches = [v.split('=', 1)[0]]
            value = v.split('=', 1)[1] if '=' in v else None
            for name in matches:
                if value is None and name in SUB_LONG_VALUE and len(matches) == 1:
                    value = values[k + 1] if k + 1 < len(values) else None
                    k += 1
                opts.append(Opt(name, value))
            k += 1
            continue
        letters = v[1:]
        j = 0
        while j < len(letters):
            letter = letters[j]
            if letter in short_value:
                rest = letters[j + 1:]
                if rest:
                    opts.append(Opt('-' + letter, rest))
                else:
                    opts.append(Opt('-' + letter, values[k + 1] if k + 1 < len(values) else None))
                    k += 1
                break
            opts.append(Opt('-' + letter))
            j += 1
        k += 1
    return opts, operands


def repo_folder(cwd: str | None, dir_value: str | None) -> str | None:
    if cwd is None:
        return None
    if dir_value is None:
        return cwd
    return ntpath.normpath(ntpath.join(cwd, dir_value))


class Repos:
    """The local facts of the repositories a call names, read through git and cached."""

    def __init__(self, environ: dict) -> None:
        self.environ = dict(environ)
        self.cache: dict = {}

    def git(self, folder: str, *args: str, configs: tuple = ()) -> str | None:
        key = (folder, configs, args)
        if key in self.cache:
            return self.cache[key]
        argv = ['git', '-c', 'core.fsmonitor=false']
        for item in configs:
            argv += ['-c', item]
        argv += ['-C', folder, *args]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                  env=self.environ, timeout=20, stdin=subprocess.DEVNULL)
            answer = done.stdout if done.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            answer = None
        self.cache[key] = answer
        return answer

    def exists(self, folder: str | None) -> bool:
        return bool(folder) and os.path.isdir(folder)

    def top(self, folder: str | None) -> str | None:
        if not self.exists(folder):
            return None
        out = self.git(folder, 'rev-parse', '--show-toplevel')
        return out.strip().replace('/', '\\') if out else None

    def config(self, folder: str | None, configs: tuple = ()) -> dict[str, list[str]]:
        if not self.exists(folder):
            return {}
        out = self.git(folder, 'config', '--list', '-z', configs=configs)
        found: dict[str, list[str]] = {}
        if out is None:
            return found
        for item in out.split('\0'):
            if not item:
                continue
            key, _, value = item.partition('\n')
            found.setdefault(key.lower(), []).append(value)
        return found

    def get(self, folder, key: str, configs: tuple = ()) -> str | None:
        values = self.config(folder, configs).get(key.lower())
        return values[-1] if values else None

    def local_hooks_path(self, folder: str | None) -> str | None:
        """The folder `core.hooksPath` names in the local configuration of the repository holding `folder`."""
        top = self.top(folder)
        if top is None:
            return None
        out = self.git(top, 'config', '--local', '--get', 'core.hooksPath')
        if not out or not out.strip():
            return None
        value = out.strip()
        if ntpath.isabs(value):
            return ntpath.normpath(value)
        return ntpath.normpath(ntpath.join(top, value))

    def branch(self, folder) -> str | None:
        out = self.git(folder, 'symbolic-ref', '--quiet', '--short', 'HEAD') if self.exists(folder) else None
        return out.strip() if out else None

    def remotes(self, folder) -> list[str]:
        out = self.git(folder, 'remote') if self.exists(folder) else None
        return [line.strip() for line in (out or '').splitlines() if line.strip()]

    def default_branches(self, folder, remote: str | None) -> set[str]:
        """The remote's default branch from its local `HEAD` ref; both `main` and `master` when it is absent."""
        found: set[str] = set()
        names = [remote] if remote else (self.remotes(folder) or ['origin'])
        for name in names:
            out = self.git(folder, 'symbolic-ref', '--quiet', f'refs/remotes/{name}/HEAD') if self.exists(folder) \
                else None
            if out and out.strip():
                found.add(out.strip().rsplit('/', 1)[-1] if out.strip().startswith(f'refs/remotes/{name}/')
                          else out.strip())
                target = out.strip()
                prefix = f'refs/remotes/{name}/'
                if target.startswith(prefix):
                    found.discard(target.rsplit('/', 1)[-1])
                    found.add(target[len(prefix):])
            else:
                found |= {'main', 'master'}
        return found or {'main', 'master'}

    def rev(self, folder, name: str) -> str | None:
        out = self.git(folder, 'rev-parse', '--verify', '--quiet', name + '^{commit}') if self.exists(folder) \
            else None
        return out.strip() if out else None

    def is_tag(self, folder, name: str) -> bool:
        if not self.exists(folder):
            return False
        out = self.git(folder, 'show-ref', '--verify', '--quiet', f'refs/tags/{name}')
        return out is not None

    def changed(self, folder, commit: str, remote: str, dst: str, defaults: set[str]) -> list[str] | None:
        """The files changed between the pushed commit and its remote-tracking ref, else its merge base with the
        default branch."""
        head = self.rev(folder, commit)
        if head is None:
            return None
        base = self.rev(folder, f'refs/remotes/{remote}/{dst}')
        if base is None:
            for name in sorted(defaults):
                tracking = self.rev(folder, f'refs/remotes/{remote}/{name}')
                if tracking:
                    out = self.git(folder, 'merge-base', head, tracking)
                    base = out.strip() if out else None
                    if base:
                        break
        if base is None:
            out = self.git(folder, 'ls-tree', '-r', '--name-only', head)
            return out.splitlines() if out is not None else None
        out = self.git(folder, 'diff', '--name-only', base, head)
        return out.splitlines() if out is not None else None

    def staged(self, folder, everything: bool = False) -> list[str]:
        out = self.git(folder, 'diff', '--cached', '--name-only') if self.exists(folder) else None
        files = out.splitlines() if out else []
        if everything:
            more = self.git(folder, 'diff', '--name-only')
            files += more.splitlines() if more else []
        return files

    def alias(self, folder, name: str, configs: tuple = ()) -> str | None:
        if folder is None or not os.path.isdir(folder):
            folder = self.environ.get('USERPROFILE') or self.environ.get('HOME') or os.getcwd()
        return self.get(folder, f'alias.{name}', configs)
