"""git as the guard reads it: a git command line's options read as git reads them (bundled short options split,
unambiguous long prefixes expanded), and a repository's local facts read without the network.

The repository facts come from git itself, run with `-c core.fsmonitor=false` so that no configured program runs:
the effective configuration (`git config --list`, includes followed, the command's own `-c` given), the current
branch, the default branch from `refs/remotes/<remote>/HEAD` (both `main` and `master` when it is absent), the
`core.hooksPath` folder from the repository's local configuration, the files a push changes, the files a commit
stages, and the working tree's changes (staged, unstaged, untracked and not ignored), every file list read with `-z`.
Each answer is cached for the call.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import ntpath
import os
import re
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
    # git-subtree reads its options before or after its command (`git subtree --prefix docs push ...`)
    'subtree': ['--prefix', '--branch', '--message', '--onto', '--annotate', '--squash', '--no-squash', '--rejoin',
                '--ignore-joins', '--no-ignore-joins', '--quiet', '--debug', '--gpg-sign', '--no-gpg-sign'],
}
SUB_SHORT_VALUE = {
    'push': {'o'}, 'commit': {'m', 'F', 'c', 'C', 't', 'u'}, 'tag': {'m', 'F', 'u'}, 'config': {'f'},
    'clone': {'o', 'b', 'u', 'c', 'j'}, 'merge': {'m', 'F', 's', 'X'}, 'stash': {'m'}, 'apply': {'p', 'C'},
    'am': {'p', 'C'}, 'subtree': {'P', 'b', 'm'},
}
SUB_LONG_VALUE = {'--repo', '--receive-pack', '--exec', '--push-option', '--reuse-message', '--reedit-message',
                  '--fixup', '--squash', '--file', '--author', '--date', '--message', '--template', '--trailer',
                  '--cleanup', '--pathspec-from-file', '--local-user', '--sort', '--contains', '--no-contains',
                  '--merged', '--no-merged', '--points-at', '--format', '--blob', '--type', '--default',
                  '--comment', '--reference', '--reference-if-able', '--server-option', '--origin', '--branch',
                  '--revision', '--upload-pack', '--depth', '--shallow-since', '--shallow-exclude',
                  '--separate-git-dir', '--ref-format', '--jobs', '--filter', '--bundle-uri', '--config',
                  '--object-format', '--initial-branch', '--strategy', '--strategy-option', '--into-name',
                  '--prefix', '--onto', '--annotate'}


@dataclass(frozen=True)
class Runner:
    """How a git subcommand takes a command from its own arguments and runs it."""
    # the operand every word after which is the command (`foreach`, `run`), with the options git takes before that
    # operand and between it and the command
    word: str | None = None
    before_word: frozenset = frozenset()
    after_word: frozenset = frozenset()
    # the short and the long options whose value is the command; for each long one, the shortest abbreviation git
    # accepts (none: git takes the name only whole)
    short: str | None = None
    long: dict = field(default_factory=dict)
    attached: bool = False  # the value only ever stands attached (`-O<pager>`, `--open-files-in-pager=<pager>`)
    short_values: frozenset = frozenset()  # the other short options that take a value: the bundle's rest or the next word
    short_optional: frozenset = frozenset()  # the short options whose value is only the bundle's rest
    every_value: bool = False  # every option takes the next word as its value, and the first operand ends them
    no_value: frozenset = frozenset()  # under `every_value`, the options that take none
    loop: bool = False  # the command runs again and again (per commit, per submodule, per bisection step)
    # the words after the options are the arguments of this program, which it runs (`git for-each-repo`: git)
    program: str | None = None
    elsewhere: bool = False  # the command runs in other repositories, which the guard does not read


# The git subcommands that run a command taken from their own arguments, read from git 2.53's option parsing:
# `rebase -h` and its errors (`--e` is ambiguous between `--empty` and `--exec`, so `--ex` is the shortest prefix),
# `difftool`, which keeps unknown options for `diff` and so takes no abbreviation, `grep -h` (`--o` is ambiguous with
# `--or`), and the shell scripts `git-submodule` and `git-filter-branch`, which compare whole words.
RUNS_COMMAND = {
    'submodule': Runner(word='foreach', before_word=frozenset({'-q', '--quiet', '--cached'}),
                        after_word=frozenset({'-q', '--quiet', '--recursive'}), loop=True, elsewhere=True),
    'bisect': Runner(word='run', loop=True),
    'rebase': Runner(short='x', long={'--exec': '--ex'}, short_values=frozenset('CsXx'),
                     short_optional=frozenset('Sr'), loop=True),
    'difftool': Runner(short='x', long={'--extcmd': None}, short_values=frozenset('tx')),
    'filter-branch': Runner(long={name: None for name in (
        '--setup', '--env-filter', '--tree-filter', '--index-filter', '--parent-filter', '--msg-filter',
        '--commit-filter', '--tag-name-filter')}, every_value=True,
        no_value=frozenset({'-f', '--force', '--remap-to-ancestor', '--prune-empty'}), loop=True),
    'grep': Runner(short='O', long={'--open-files-in-pager': '--op'}, attached=True,
                   short_values=frozenset('efABCm')),
    'for-each-repo': Runner(every_value=True, no_value=frozenset({'--keep-going'}), program='git', loop=True,
                            elsewhere=True),
}
ELSEWHERE = 'git submodule foreach'  # the mark a command run in other repositories carries among the wrappers it sits in


def long_named(runner: Runner, name: str) -> bool:
    """Whether a long option word names one of the runner's command options, whole or by an abbreviation git takes."""
    for option, shortest in runner.long.items():
        if name == option or shortest and len(name) >= len(shortest) and option.startswith(name):
            return True
    return False


def names_command(runner: Runner, raw: str) -> bool:
    """Whether a word whose value cannot be read stands in the command's place: its literal start, up to the first
    expansion, is an option that takes the command (`--exec=$(...)`, `-x$X`) or may still become one. A word in an
    operand's place (`$(git merge-base HEAD main)`) does not; a variable that hides a whole option is not read."""
    literal = re.split(r'[$`%]', raw.lstrip('"\''), maxsplit=1)[0]
    cut = len(literal) < len(raw.lstrip('"\''))
    if literal.startswith('--'):
        name, eq, _ = literal.partition('=')
        if eq:
            return long_named(runner, name)
        return cut and any(option.startswith(name) for option in runner.long)
    if literal.startswith('-') and not runner.every_value:
        for letter in literal[1:]:
            if letter == runner.short:
                return True
            if letter in runner.short_values or letter in runner.short_optional:
                return False
        return cut and runner.short is not None
    return False


def run_commands(sub: str, values: list[str | None],
                 raws: list[str] | None = None) -> tuple[list[tuple[int, int]], bool] | None:
    """Where the command a subcommand runs stands among the words after the subcommand, None for a subcommand that runs
    none: each as (index, cut), the words from `index` on when `cut` is -1, else the one word at `index` from its
    character `cut` on; and whether a word whose value cannot be read stands in the command's place (`raws`, the
    words as written, tell it from an operand)."""
    runner = RUNS_COMMAND.get(sub)
    if runner is None:
        return None
    raws = raws if raws is not None else ['' for _ in values]
    found: list[tuple[int, int]] = []
    if runner.word is not None:
        k = 0
        while k < len(values) and values[k] != runner.word:
            if values[k] is None:
                return found, False  # in the subcommand's place: a variable that hides `foreach` is not read
            if values[k] not in runner.before_word:
                return found, False  # another command of the subcommand, or a word git refuses
            k += 1
        k += 1
        while k < len(values) and values[k] in runner.after_word:
            k += 1
        if k < len(values):
            found.append((k, -1))
        return found, False
    unread = False
    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            if names_command(runner, raws[k]):
                unread = True
            elif runner.every_value and not raws[k].lstrip('"\'').startswith('-'):
                if runner.program:
                    found.append((k, -1))
                break  # an operand ends the options of a subcommand that reads options first
        elif v == '--' or runner.every_value and not v.startswith('-'):
            start = k + 1 if v == '--' else k
            if runner.program and start < len(values):
                found.append((start, -1))  # the program's arguments: every word from here on
            break  # the options end: at `--`, or at the first operand of a subcommand that reads options first
        elif v.startswith('--'):
            name, eq, _ = v.partition('=')
            if long_named(runner, name):
                if eq:
                    found.append((k, len(name) + 1))
                elif not runner.attached and k + 1 < len(values):
                    found.append((k + 1, 0))
                    k += 1
            elif runner.every_value and not eq and v not in runner.no_value:
                k += 1
        elif v.startswith('-') and len(v) > 1:
            if runner.every_value:
                if v not in runner.no_value:
                    k += 1
            else:
                for j in range(1, len(v)):
                    letter = v[j]
                    if letter == runner.short:
                        if j + 1 < len(v):
                            found.append((k, j + 1))
                        elif not runner.attached and k + 1 < len(values):
                            found.append((k + 1, 0))
                            k += 1
                        break
                    if letter in runner.short_values:
                        if j + 1 == len(v):
                            k += 1
                        break
                    if letter in runner.short_optional:
                        break
        k += 1
    return found, unread


def expand_long(option: str, known: list[str]) -> list[str]:
    """The long options an option names: itself when exact, else every known option it is a prefix of."""
    name = option.split('=', 1)[0]
    if name in known:
        return [name]
    return [k for k in known if k.startswith(name)] if len(name) > 2 else []


@dataclass
class Global:
    configs: list[str] = field(default_factory=list)  # `key=value` of -c, and `key=ENV` of --config-env
    config_env: list[str] = field(default_factory=list)
    dir_value: str | None = None
    dir_unknown: bool = False  # a `-C` value the reader cannot read: the folder git runs in is not known
    git_dir: bool = False
    sub: str | None = None
    index: int = 0  # the subcommand's index in the arguments


def global_options(values: list[str | None]) -> Global | None:
    """git's own options before the subcommand; None when one of them cannot be read. A `-C` value that cannot be
    read leaves the subcommand known (the word after it) and the folder unknown."""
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
                if name != '-C':
                    return None
                found.dir_unknown = True
                k += 2
                continue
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


def moves_branch(values: list[str | None]) -> bool:
    """Whether a git command may change the branch HEAD is on or the commit it names: `switch`, `rebase`, `bisect`,
    `update-ref`, `checkout` and `reset` but in their path forms (after `--`, or `reset` with no operand), `branch -m`
    and `symbolic-ref HEAD <ref>`. A word before the subcommand that cannot be read may name any of them."""
    g = global_options(values)
    if g is None or g.sub in ('switch', 'rebase', 'bisect', 'update-ref'):
        return True
    rest = values[g.index + 1:]
    opts, operands = sub_options(g.sub or '', rest)
    if g.sub in ('checkout', 'reset'):
        return '--' not in rest and bool(operands)
    if g.sub == 'branch':
        return any(o.name in ('-m', '-M', '--move') for o in opts)
    return g.sub == 'symbolic-ref' and len(operands) > 1


def repo_folder(cwd: str | None, dir_value: str | None) -> str | None:
    if cwd is None:
        return None
    if dir_value is None:
        return cwd
    return ntpath.normpath(ntpath.join(cwd, dir_value))


class Unread(str):
    """The answer of a git read that failed or timed out: distinct from "not set", so a rule that needs the fact
    refuses the act."""

    def __bool__(self) -> bool:
        return True


UNREAD = Unread('')
# git's lines for a folder that holds no repository or no work tree: "not there" on the `top` read only
NO_REPOSITORY = ('fatal: not a git repository (or any of the parent directories)',
                 'fatal: this operation must be run in a work tree')


def unread(value) -> bool:
    return value is UNREAD


def names(out: str | None) -> list[str]:
    """The file names of a listing git wrote with `-z`: separated by NUL, never quoted."""
    return [name for name in (out or '').split('\0') if name]


C_ESCAPES = {'a': 7, 'b': 8, 't': 9, 'n': 10, 'v': 11, 'f': 12, 'r': 13, '"': 34, '\\': 92}


def c_unquote(text: str) -> tuple[str, str] | None:
    """A name git wrote C-quoted (`"a\\303\\247"`) at the start of `text`, read back as UTF-8, and the text after the
    closing quote; None when the quote does not close, an escape is not git's, or the bytes are not UTF-8."""
    if not text.startswith('"'):
        return None
    out = bytearray()
    i = 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            try:
                return out.decode('utf-8'), text[i + 1:]
            except UnicodeDecodeError:
                return None
        if ch != '\\':
            out += ch.encode('utf-8', 'surrogatepass')
            i += 1
            continue
        nxt = text[i + 1:i + 2]
        if nxt in C_ESCAPES:
            out.append(C_ESCAPES[nxt])
            i += 2
        elif all(c in '01234567' for c in text[i + 1:i + 4]) and len(text) >= i + 4 and text[i + 1] in '0123':
            out.append(int(text[i + 1:i + 4], 8))
            i += 4
        else:
            return None
    return None


class Repos:
    """The local facts of the repositories a call names, read through git and cached. A read that fails or times out
    answers `UNREAD`; an exit code a command gives for "not there" (`absent`) answers None."""

    def __init__(self, environ: dict) -> None:
        self.environ = dict(environ)
        # git's messages in English, so its "not a git repository" reads as such whatever the owner's locale
        self.environ.pop('LC_ALL', None)
        self.environ.update(LC_MESSAGES='C', LANGUAGE='C')
        self.cache: dict = {}
        self.refusals: set = set()  # reads git answered with an error exit, not a timeout

    def git(self, folder: str, *args: str, configs: tuple = (), absent: tuple = (),
            no_repository: bool = False, absent_lines: tuple = ()) -> str | None:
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
            if done.returncode == 0:
                answer: str | None = done.stdout
            elif done.returncode in absent or done.returncode == 128 and (done.stderr or '').startswith(
                    (NO_REPOSITORY if no_repository else ()) + absent_lines):
                answer = None
            else:
                answer = UNREAD
                self.refusals.add(key)
        except (OSError, subprocess.SubprocessError):
            answer = UNREAD
        self.cache[key] = answer
        return answer

    def exists(self, folder: str | None) -> bool:
        return bool(folder) and os.path.isdir(folder)

    def top(self, folder: str | None) -> str | None:
        if not self.exists(folder):
            return None
        out = self.git(folder, 'rev-parse', '--show-toplevel', no_repository=True)
        if unread(out):
            return UNREAD
        return out.strip().replace('/', '\\') if out else None

    def config(self, folder: str | None, configs: tuple = ()) -> dict[str, list[str]]:
        if not self.exists(folder):
            return {}
        out = self.git(folder, 'config', '--list', '-z', configs=configs)
        found: dict[str, list[str]] = {}
        if unread(out):
            return UNREAD  # type: ignore[return-value]
        if out is None:
            return found
        for item in out.split('\0'):
            if not item:
                continue
            key, _, value = item.partition('\n')
            found.setdefault(key.lower(), []).append(value)
        return found

    def config_breaks_git(self, folder, configs: tuple) -> bool:
        """Whether git refuses the call's own `-c` options (a relative `include.path`, say), so the call never runs:
        the configuration read with them failed with an error exit, and without them it reads."""
        if not configs or (folder, configs, ('config', '--list', '-z')) not in self.refusals:
            return False
        return not unread(self.config(folder, ()))

    def get(self, folder, key: str, configs: tuple = ()) -> str | None:
        found = self.config(folder, configs)
        if unread(found):
            return UNREAD
        values = found.get(key.lower())
        return values[-1] if values else None

    def local_hooks_path(self, folder: str | None) -> str | None:
        """The folder `core.hooksPath` names in the local configuration of the repository holding `folder`."""
        top = self.top(folder)
        if top is None:
            return None
        if unread(top):
            return UNREAD
        out = self.git(top, 'config', '--local', '--get', 'core.hooksPath', absent=(1,))
        if unread(out):
            return UNREAD
        if not out or not out.strip():
            return None
        value = out.strip()
        if ntpath.isabs(value):
            return ntpath.normpath(value)
        return ntpath.normpath(ntpath.join(top, value))

    def branch(self, folder) -> str | None:
        """The checked-out branch; None when HEAD is detached or the folder holds no repository."""
        if not self.exists(folder):
            return None
        out = self.git(folder, 'symbolic-ref', '--quiet', '--short', 'HEAD', absent=(1,))
        if unread(out):
            return UNREAD
        return out.strip() if out else None

    def remotes(self, folder) -> list[str]:
        """The repository's remotes; `UNREAD` when git cannot list them."""
        if not self.exists(folder):
            return []
        out = self.git(folder, 'remote')
        if unread(out):
            return UNREAD  # type: ignore[return-value]
        return [line.strip() for line in (out or '').splitlines() if line.strip()]

    def default_branches(self, folder, remote: str | None) -> set[str]:
        """The remote's default branch from its local `HEAD` ref; both `main` and `master` when that ref is absent;
        `UNREAD` when git cannot say."""
        found: set[str] = set()
        names = [remote] if remote else self.remotes(folder)
        if unread(names):
            return UNREAD  # type: ignore[return-value]
        for name in names or ['origin']:
            ref = f'refs/remotes/{name}/HEAD'
            if not self.exists(folder):
                found |= {'main', 'master'}
                continue
            out = self.git(folder, 'symbolic-ref', '--quiet', ref, absent=(1,),
                           absent_lines=('fatal: No such ref: ',))
            if unread(out):
                return UNREAD  # type: ignore[return-value]
            target = out.strip() if out else ''
            prefix = f'refs/remotes/{name}/'
            if target.startswith(prefix):
                found.add(target[len(prefix):])
            else:
                found |= {'main', 'master'}
        return found or {'main', 'master'}

    def rev(self, folder, name: str) -> str | None:
        if not self.exists(folder):
            return None
        out = self.git(folder, 'rev-parse', '--verify', '--quiet', name + '^{commit}', absent=(1,))
        if unread(out):
            return UNREAD
        return out.strip() if out else None

    def is_tag(self, folder, name: str) -> bool:
        """Whether the name is a local tag; true too when that cannot be read."""
        if not self.exists(folder):
            return False
        out = self.git(folder, 'show-ref', '--verify', '--quiet', f'refs/tags/{name}', absent=(1,))
        return out is not None

    def changed(self, folder, commit: str, remote: str, dst: str, defaults: set[str]) -> list[str] | None:
        """The files changed between the pushed commit and its remote-tracking ref, else its merge base with the
        default branch."""
        head = self.rev(folder, commit)
        if head is None or unread(head):
            return head
        base = self.rev(folder, f'refs/remotes/{remote}/{dst}')
        if unread(base):
            return UNREAD
        if base is None:
            for name in sorted(defaults):
                tracking = self.rev(folder, f'refs/remotes/{remote}/{name}')
                if unread(tracking):
                    return UNREAD
                if tracking:
                    out = self.git(folder, 'merge-base', head, tracking, absent=(1,))
                    if unread(out):
                        return UNREAD
                    base = out.strip() if out else None
                    if base:
                        break
        if base is None:
            out = self.git(folder, 'ls-tree', '-r', '-z', '--full-tree', '--name-only', head)
            return UNREAD if out is None or unread(out) else names(out)
        out = self.git(folder, 'diff', '--name-only', '-z', '--no-renames', base, head)
        return UNREAD if out is None or unread(out) else names(out)

    def tracks(self, top: str, folder: str) -> bool:
        """Whether the repository at `top` tracks any file under `folder`; true too when that cannot be read."""
        out = self.git(top, 'ls-files', '--', folder) if self.exists(top) else None
        if unread(out):
            return True
        return bool(out and out.strip())

    def staged(self, folder, everything: bool = False) -> list[str]:
        """The files a commit would take; `UNREAD` when git cannot say."""
        if not self.exists(folder):
            return []
        out = self.git(folder, 'diff', '--cached', '--name-only', '-z', '--no-renames')
        if unread(out):
            return UNREAD  # type: ignore[return-value]
        files = names(out)
        if everything:
            more = self.git(folder, 'diff', '--name-only', '-z', '--no-renames')
            if unread(more):
                return UNREAD  # type: ignore[return-value]
            files += names(more)
        return files

    def working(self, top: str, watched: tuple[str | None, ...] = ()) -> list[str]:
        """The working tree's changes at the repository's top: staged, unstaged, and untracked files that are not
        ignored, and under each folder of `watched` (relative to the top) the untracked files ignored too, since a
        forced add or a `.gitignore` the call changes takes them; `UNREAD` when git cannot say."""
        files = self.staged(top, everything=True)
        if unread(files) or not self.exists(top):
            return files
        out = self.git(top, 'ls-files', '--others', '--exclude-standard', '-z')
        if unread(out):
            return UNREAD  # type: ignore[return-value]
        files = files + names(out)
        folders = [f':(icase){w.strip("/") or "."}' for w in watched if w is not None]
        if folders:
            # without `--exclude-standard`, ls-files lists the ignored untracked files as well
            more = self.git(top, 'ls-files', '--others', '-z', '--', *folders)
            if unread(more):
                return UNREAD  # type: ignore[return-value]
            files += names(more)
        return files

    def alias(self, folder, name: str, configs: tuple = ()) -> str | None:
        if folder is None or not os.path.isdir(folder):
            folder = self.environ.get('USERPROFILE') or self.environ.get('HOME') or os.getcwd()
        return self.get(folder, f'alias.{name}', configs)
