"""The shell reader: a `shell` call's command read as the commands it runs, in each reading its dialect allows.

`read(text, ctx)` answers, per reading (bash, PowerShell, cmd), the invocations the command makes: each program with
its arguments expanded as far as the reader can read them, its redirections, the assignments before it, the working
folder it runs in, and where it stands in its pipeline. Wrappers and prefixes are opened and their bodies read in
their own dialect, nested: `bash -c`, `sh -c`, `env`, `cmd /c` and `cmd //c`, `pwsh` and `powershell -Command`,
`eval`, `Start-Process`, `sudo`, `timeout`, `iex` and `Invoke-Expression`, the package runners (`npx`, `bunx`,
`bun x`, `uvx`, `uv tool run`, `uv run`, `pipx run`, `npm exec`, `npm x`, `pnpm dlx`, `yarn dlx`, `deno run npm:`),
`wsl`, `find -exec`, `xargs`, `nohup`, `time`, `command`, `exec`, `nice`, PowerShell's `&` and `.`, the bodies of
`$( )`, backticks and script blocks, and a script fed to a shell by a heredoc, a here-string or literal text piped
from `printf` or `echo`.

In PowerShell and cmd text, a program the rules judge by its name (`JUDGED_BY_NAME`, the model clients) that stands
anywhere but in a program position the reader judges already (after an `if` condition, in a `for /f` set, in a method's
script block, in a string or a table) is read from there on as a command, to the end of its statement or of the string
it stands in, and judged with the rest of the call (`hidden_programs`). A comment, a word among the arguments of a
judged program (judged by that program's rule) and a word that ends a path are not read. So a text search for the
word or an `echo` of such a command is judged as that command too: the reader keeps no list of the forms that run
their text.

Variables are read by value: from the session's environment, which the runner inherits from opencode as the model's
shell does, or from a literal assignment earlier in the call; a name assigned by any other form is unreadable from
then on. `cd`, `pushd`, `Set-Location` and `sl` move the working folder; after one whose operand cannot be read the
folder is unknown. A `cd` to a variable known to be unset (`cd "$X"`) stays where it is, as bash's `cd ""` does.
The Git Bash mount table (`/c` to `C:/`, `/tmp` to the owner's temporary folder, any other `/X` to Git's install
folder) and the `/X` reading of PowerShell and cmd live here; the canonical form of a path is
`paths.py`'s.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import itertools
import math
import ntpath
import os
import re
import shutil
from dataclasses import dataclass, field, replace

from . import gitread, lexers
from .lexers import Part, Word

MAX_DEPTH = 8
UNREADABLE = None
PIPE_NAME = '/dev/fd/63'  # what bash puts in place of a process substitution
PIPED_SCRIPT = ('a script handed to the shell from another program (`<( )`) or on stdin (`source /dev/stdin`) cannot '
                'be read: write its commands in the call itself, or split the call')
UNKNOWN_OPTION = ('the option {} of {} is not one the reader knows, so the command it runs cannot be told: drop the '
                  'option, or split the call')


# the function bodies one call's reading may read, its function calls counted across every nested reading
MAX_FUNCTION_READS = 100
FUNCTION_CALLS = (f'the functions in the command call each other more than {MAX_FUNCTION_READS} times, too many to '
                  'follow: run the commands without the functions')


# the passes over loop bodies one call's reading reads, nested loops included; past it a loop is read once
MAX_LOOP_READINGS = 64
BRANCH = '@branch'  # the branch HEAD is on, as the last branch move left it: a variable no word can name
PATTERN_PROGRAM = ('a command name holds a brace or a glob, which the shell expands to a name the reader does not '
                   'read: write the command name as a plain word')
GLOB_WORD = re.compile(r'[*?]|\[[^\]]*\]')
STDIN_FILES = ('/dev/stdin', '/dev/fd/0', '/proc/self/fd/0')


def advised(problem: str) -> bool:
    """Whether a reader's problem says what the model can do instead, so the refusal carries it as its second line."""
    return problem in (lexers.UNCLOSED, lexers.FUNCTION_BODY, lexers.FUNCTION_PLAIN, PATTERN_PROGRAM, PIPED_SCRIPT,
                       FUNCTION_CALLS, ALIASES, MANY_BRACES) or \
        problem.endswith(UNKNOWN_OPTION.split('{}')[-1])


NON_PATHS = {'/dev/null', '/dev/stdout', '/dev/stderr', '/dev/tty', 'nul', '$null', '/dev/stdin'}
POSIX_SHELLS = {'bash', 'sh', 'zsh', 'dash', 'ksh'}
PS_SHELLS = {'pwsh', 'powershell'}
PREFIXES = {
    'sudo': ({'-u', '-g', '-h', '-p', '-C', '-D', '-R', '-T', '-U', '-r', '-t', '--user', '--group', '--host',
              '--prompt', '--chdir', '--chroot', '--close-from', '--command-timeout', '--other-user', '--role',
              '--type'}, 0),
    'doas': ({'-u', '-C'}, 0),
    'nohup': (set(), 0), 'builtin': (set(), 0), 'setsid': (set(), 0), 'call': (set(), 0), 'coproc': (set(), 0),
    'command': (set(), 0),
    'exec': ({'-a'}, 0),
    'time': ({'-f', '-o', '--format', '--output'}, 0),
    'nice': ({'-n', '--adjustment'}, 0),
    'ionice': ({'-c', '-n', '-p', '-P', '-u', '--class', '--classdata'}, 0),
    'timeout': ({'-s', '-k', '--signal', '--kill-after'}, 1),
    'stdbuf': ({'-i', '-o', '-e', '--input', '--output', '--error'}, 0),
    'xargs': ({'-I', '-n', '-P', '-d', '-E', '-L', '-s', '-a', '--max-args', '--max-procs', '--delimiter',
               '--max-chars', '--arg-file', '--process-slot-var'}, 0),
    'winpty': (set(), 0),
    'watch': ({'-n', '--interval', '-q', '--equexit'}, 0),
}
# The wrappers whose every option the reader knows: (short flags, short options taking the bundle's rest or the next
# word, short options taking only the bundle's rest, long flags, long options taking `=value` or the next word, long
# options taking only `=value`). Another option refuses the call: it may take a value and hide the command.
WRAPPER_OPTIONS = {
    'xargs': ('0oprtx', 'adEILnPs', 'eil',
              {'--null', '--open-tty', '--interactive', '--no-run-if-empty', '--show-limits', '--verbose', '--exit',
               '--help', '--version'},
              {'--arg-file', '--delimiter', '--max-args', '--max-procs', '--max-chars', '--process-slot-var'},
              {'--eof', '--replace', '--max-lines'}),
    'timeout': ('fpv', 'ks', '', {'--foreground', '--preserve-status', '--verbose', '--help', '--version'},
                {'--kill-after', '--signal'}, set()),
    'time': ('apqv', 'fo', '', {'--append', '--portability', '--quiet', '--verbose', '--help', '--version'},
             {'--format', '--output'}, set()),
    'nice': ('', 'n', '', {'--help', '--version'}, {'--adjustment'}, set()),
    'nohup': ('', '', '', {'--help', '--version'}, set(), set()),
    'stdbuf': ('', 'ioe', '', {'--help', '--version'}, {'--input', '--output', '--error'}, set()),
    'setsid': ('cfw', '', '', {'--ctty', '--fork', '--wait', '--help', '--version'}, set(), set()),
}
LITERAL_FEEDS = ('heredoc', 'herestring', 'literal')
PS_CMDLET_ALIASES = {
    'gc', 'cat', 'type', 'ls', 'dir', 'gci', 'sl', 'cd', 'chdir', 'ri', 'rm', 'del', 'erase', 'rmdir', 'rd', 'cp',
    'copy', 'cpi', 'mv', 'move', 'mi', 'ni', 'sc', 'ac', 'echo', 'write', 'tee', 'iwr', 'irm', 'curl', 'wget', 'sls',
    'select', '%', '?', 'foreach', 'where', 'saps', 'start', 'sp', 'gp', 'gi', 'ii', 'pushd', 'popd', 'md', 'mkdir',
    'rni', 'ren', 'clc', 'iex', 'icm', 'sajb', 'ndr', 'mount', 'gl', 'pwd', 'measure', 'sort', 'ft', 'fl', 'oh',
    'diff', 'compare', 'ogv', 'h', 'r', 'kill', 'spps', 'ps', 'gps', 'sv', 'set', 'gv', 'rv', 'nv', 'cls', 'clear',
}
PS_VERB = re.compile(r'^[a-z]+-[a-z]+$', re.IGNORECASE)
PACKAGE_RUNNERS = {'npx', 'bunx', 'uvx', 'pnpx'}
# the options of a package runner that take the next word as their value (uv 0.13, npm 11)
RUNNER_VALUES = {'-p', '--package', '--with', '--python', '--directory', '--project', '--from', '--env-file', '--spec',
                 '--script', '--index-url', '--pip-args', '--cwd'}
UV_VALUES = {
    '-w', '-i', '-f', '-P', '-C', '-c', '-b', '--extra', '--no-extra', '--group', '--no-group', '--only-group',
    '--no-editable-package', '--with-editable', '--with-requirements', '--python-platform', '--index', '--default-index',
    '--extra-index-url', '--find-links', '--index-strategy', '--keyring-provider', '--upgrade-package', '--upgrade-group',
    '--resolution', '--prerelease', '--prerelease-package', '--fork-strategy', '--exclude-newer',
    '--exclude-newer-package', '--no-sources-package', '--reinstall-package', '--link-mode', '--config-setting',
    '--config-settings', '--config-settings-package', '--no-build-isolation-package', '--no-build-package',
    '--no-binary-package', '--cache-dir', '--refresh-package', '--color', '--allow-insecure-host', '--config-file',
    '--constraints', '--build-constraints', '--overrides', '--torch-backend'}
NPM_VALUES = {
    '-c', '--call', '-w', '--workspace', '-C', '--prefix', '--loglevel', '--registry', '--cache', '--userconfig',
    '--globalconfig', '--node-options', '--script-shell', '--shell', '--tag', '--omit', '--include', '--only', '--otp',
    '--user-agent', '--https-proxy', '--proxy', '--noproxy', '--cafile', '--ca', '--cert', '--key', '--maxsockets',
    '--fetch-retries', '--fetch-timeout', '--fetch-retry-factor', '--fetch-retry-maxtimeout', '--before',
    '--fetch-retry-mintimeout', '--install-strategy', '--logs-dir', '--logs-max', '--location', '--libc', '--cpu', '--os',
    '--local-address', '--scope', '--min-release-age', '--git', '--node-gyp', '--cache-min', '--cache-max', '--dir',
    '--filter', '--reporter', '--auth-type', '--audit-level', '--allow-git', '--viewer', '--editor'}
SHELL_CREATE_NAMES = {'TERM', 'OPENCODE_TERMINAL', 'CLAUDE_PLUGIN_ROOT', 'CLAUDE_PLUGIN_DATA'}
NONLITERAL_ASSIGNERS = {'read', 'mapfile', 'readarray', 'getopts', 'let', 'select'}
LITERAL_DECLARERS = {'export', 'declare', 'typeset', 'local', 'readonly'}
MODEL_CLIENTS = {'claude', 'opencode', 'codex', 'mantis'}
# the programs the rules judge by their name, besides the model clients and `git-credential-*`
JUDGED_BY_NAME = {'git', 'gh', 'cmdkey', 'vaultcmd', 'curl', 'wget', 'irm', 'iwr', 'invoke-restmethod',
                  'invoke-webrequest'}


def program_name(value: str | None, environ: dict | None = None) -> str | None:
    """A program word's case-folded basename without any extension `PATHEXT` lists (and `.ps1`), at any path."""
    if value is None:
        return None
    name = re.split(r'[\\/]', value.strip())[-1].lower()
    exts = {'.exe', '.cmd', '.bat', '.ps1', '.com'}
    pathext = (environ or os.environ).get('PATHEXT') if environ is not None else os.environ.get('PATHEXT')
    if isinstance(pathext, str):
        exts |= {e.strip().lower() for e in pathext.split(';') if e.strip().startswith('.')}
    stripped = True
    while stripped:  # `claude.cmd.exe` names the same program as `claude`
        stripped = False
        for ext in sorted(exts, key=len, reverse=True):
            if name.endswith(ext) and len(name) > len(ext):
                name = name[:-len(ext)]
                stripped = True
                break
    return name


def is_cmdlet(name: str | None) -> bool:
    return bool(name) and (name in PS_CMDLET_ALIASES or bool(PS_VERB.match(name)))


@dataclass
class Arg:
    raw: str
    value: str | None
    var_led: bool = False
    quoted: bool = False
    literal: bool = True  # no expansion in the word
    unset_led: bool = False  # led by a variable neither the session's environment nor the call sets
    unread: tuple = ()  # the parts it holds that cannot be resolved: a substitution, an unset variable
    # an unquoted expansion in it whose value is not known: the shell may drop the word or split it into several
    fields_unknown: bool = False
    fields_unset: bool = False  # so only because nothing, in the call or in the session, sets a variable of it
    led: str = ''  # the text it starts with, up to the first part whose value is not known
    piped: bool = False  # a process substitution: its value names a pipe, whose text is not known
    # where the value's text came from, in order: (text, the session variable whose inherited value brought it, or
    # None for what the call writes and for what cannot be traced). A part that cannot be read stands as `HOLE`, so a
    # value of None still says what is written around it (`traced`)
    origins: tuple = field(default=(), compare=False, repr=False)
    braced: bool = False  # bash: an unquoted brace expansion (`{a,b}`, `{1..3}`), which the shell makes several words

    def text(self) -> str:
        return self.value if self.value is not None else self.raw


PS_AUTOMATIC = {'null', 'true', 'false', '_', '$', '^', '?', 'args', 'input', 'matches', 'psscriptroot',
                'pscommandpath', 'lastexitcode', 'error', 'myinvocation', 'psitem', 'home', 'pwd'}


def lit(value: str) -> Arg:
    return Arg(value, value)


HOLE = '\0'  # in an `origins`: text that cannot be read; no command holds the character
UNREAD = ((HOLE, None),)
MAX_ORIGINS = 512


def joined_text(origins: tuple) -> str:
    return ''.join(text for text, _ in origins)


def traced(value: str | None, origins: tuple) -> tuple:
    """The origins, or where they do not join to the value, the value as text the call writes."""
    if value is None:
        return origins if HOLE in joined_text(origins) else UNREAD
    if joined_text(origins) == value:
        return origins
    return ((value, None),) if value else ()


def either(*choices: tuple) -> tuple:
    """The origins of a value that is one of several: none is known to be it, and each stands as entries of a list."""
    found = tuple(dict.fromkeys(choice for choice in choices if choice))
    out = UNREAD + tuple(run for choice in found for run in ((':', None), *choice, (':', None))) + UNREAD
    return out if len(out) <= MAX_ORIGINS else UNREAD


def cut(origins: tuple, start: int, end: int) -> tuple:
    """The origins of the text between two offsets."""
    out = []
    at = 0
    for text, name in origins:
        kept = text[max(start - at, 0):max(end - at, 0)]
        if kept:
            out.append((kept, name))
        at += len(text)
    return tuple(out)


def plain_text(word: Word) -> str | None:
    """A word's text when nothing in it is quoted, escaped or expanded, else None."""
    if len(word.parts) == 1 and word.parts[0].kind == 'lit' and not word.parts[0].quoted:
        return word.parts[0].text
    return None


def plain_assignment(word: Word) -> bool:
    """Whether a word starts with a `NAME=` or `NAME+=` in which nothing is quoted, escaped or expanded."""
    first = word.parts[0] if word.parts else None
    return first is not None and first.kind == 'lit' and not first.quoted and \
        lexers.ASSIGNMENT.match(first.text) is not None


def after_prefix(arg: Arg, count: int) -> tuple:
    """The origins of a `NAME=value` word's value, once its first `count` characters are dropped: none when the
    session's environment brought any of those, since the name is then not one the call writes."""
    if any(name is not None for _, name in cut(arg.origins, 0, count)):
        return ()
    return cut(arg.origins, count, len(joined_text(arg.origins)))


def braced_words(text: str) -> list[str]:
    """The words an unquoted text with braces becomes, or the text where they are too many."""
    made = lexers.braces(Word([Part('lit', text)], text))
    return [''.join(part.text for part in word.parts) for word in made] if made else [text]


def arg_words(arg: Arg) -> list[Arg]:
    """The words bash makes of an argument it splits at blanks, each with its origins."""
    text = joined_text(arg.origins)
    return [Arg(arg.raw, None if HOLE in m.group(0) else m.group(0), arg.var_led, arg.quoted, False,
                origins=cut(arg.origins, m.start(), m.end())) for m in re.finditer(r'\S+', text)]


# an assignment as bash writes it: `NAME=`, `NAME+=`, `NAME[0]=`
ASSIGNED = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=')
ALIASES = ('bash expands aliases in this call (`expand_aliases`), so a word may run another program: run the program '
           'by its name')
# what the shell itself sets, to a text the call may not write out
AUTOMATIC = {'REPLY', 'MAPFILE', 'OPTARG', 'OPTIND', 'BASH_REMATCH', 'BASH_COMMAND', '_'}
VALUED = {'read': 'adiNnptu', 'mapfile': 'CcdnOsu', 'readarray': 'CcdnOsu'}  # their options that take a value
ACTIVATE = re.compile(r'(?:^|[\\/])(?:bin|scripts)[\\/]activate$', re.IGNORECASE)  # a virtual environment's script
EVERY = '*'  # in `State.written`: any variable, set by a file or under a name that cannot be read
INTEGERS = frozenset(('0', '1'))  # what stands in a path for an integer the call computes
MAX_PLACES = 4  # the folders a call may be in, kept where the paths of a branch meet
MAX_ARM_STARTS = 4  # the states a `case` arm is read from one by one, before they are joined
MANY_BRACES = 'the braces of an assignment make too many words to be read: write them out'

CD_NAMES = ('cd', 'pushd', 'set-location', 'sl', 'chdir', 'push-location')


def cd_operands(args: list[Arg], dialect: str) -> list[Arg]:
    """The operands of a `cd`: cmd takes the rest of the line as one folder (`cd C:\\My Repo`), the other shells
    each word as an operand."""
    operands = [a for a in args if not ((a.value or '').startswith('-') and a.value != '-')
                and (a.value or '').lower() not in ('/d',)]
    for k, a in enumerate(args):
        if (a.value or '').lower() in ('-path', '-literalpath', '-lp') and k + 1 < len(args):
            operands = [args[k + 1]]
    if dialect == 'cmd' and len(operands) > 1:
        values = [a.value for a in operands]
        value = ' '.join(values) if None not in values else None  # type: ignore[arg-type]
        operands = [Arg(' '.join(a.raw for a in operands), value, operands[0].var_led, False,
                        all(a.literal for a in operands), operands[0].unset_led)]
    return operands


@dataclass
class Inv:
    reading: str
    dialect: str
    name: str | None
    program: Arg
    args: list[Arg]
    redirs: list[tuple[str, Arg | None]] = field(default_factory=list)
    assigns: list[tuple[str, Arg, str]] = field(default_factory=list)
    cwd: str | None = None
    env: dict = field(default_factory=dict)
    exported: dict = field(default_factory=dict)  # the variables the call itself exported to it: NAME -> value
    stage: int = 0
    pipeline: object = None
    feeders: list[Inv] = field(default_factory=list)
    xargs: Inv | None = None
    xargs_unreadable: bool = False
    paren: bool = False
    assigned: bool = False
    wrapped: list[str] = field(default_factory=list)
    stdin: str | None = None  # 'heredoc', 'herestring', 'literal', 'file', 'pipe'
    stdin_text: str | None = None
    stdin_unread: tuple = ()  # the parts of a literal stdin that cannot be resolved
    stdin_partial: str | None = None  # literal text that reaches stdin when the whole of it is not known
    cmd_line: str | None = None  # the cmd command line it was read from
    depth: int = 0
    package: str | None = None  # a package runner's package spec
    wrapper: str | None = None  # the wrapper this invocation is
    via: list[str] = field(default_factory=list)  # the wrappers it sits inside
    git_alias: bool = False
    drives: dict = field(default_factory=dict)
    placed: bool = False  # it runs in one of a few folders, and is read again in each of them (`Reader.alternatives`)
    later: list[Inv] = field(default_factory=list)  # later stages of its pipeline
    cwd_lost: bool = False  # the folder is not known because paths that left it differently met
    lost_names: frozenset = frozenset()  # the variables not known the same way
    sourced: str = ''  # the file the call sourced before it
    since: frozenset = frozenset()  # the variables the call set after that
    alt: bool = False  # a reading with a value a loop's body may leave in a variable: judged for its paths only
    whole: bool = False  # one of the readings that together stand for a command (`Reader.settled`): judged in full
    replaced: object = None  # the command those readings stand for, on it and on each of them
    cands: frozenset = frozenset()  # the variables whose values those readings judge in this one's place
    # a word whose value is not known and that the shell may drop or split, standing before the program: in the
    # program position or among the words of a wrapper it runs inside
    lead: str | None = None
    loop: object = None  # the outermost loop it sits in: what any command of it does counts before each of them
    # whether it runs only when every command from the start of the call before it succeeded: each is joined to the
    # next by `&&`, none in a pipe, a loop, a condition or a list run apart, and so for the wrappers it sits inside
    sure: bool = False


class State:
    def __init__(self, ctx, reading: str, cwd: str | None) -> None:
        self.ctx = ctx
        self.reading = reading
        self.shell: dict[str, str | None] = {}
        self.env: dict[str, str | None] = {}
        self.ps: dict[str, str | None] = {}
        # the origins (`Arg.origins`) of the values in `shell` and `env`: (table, name) -> origins
        self.origins: dict[tuple[str, str], tuple] = {}
        self.exported: set[str] = set()
        self.cwd = cwd
        self.oldcwd: str | None = cwd
        self.stack: list[str | None] = []
        self.drives: dict[str, str] = {}
        self.failing = False  # a `cd` into a folder that is not there: only what follows `&&` stays in it
        self.lost = False  # the folder is not known because paths that left it differently met (`meet`)
        self.lost_names: set[str] = set()  # the same, for the variables
        self.cdable = False  # `shopt -s cdable_vars` ran in the call
        self.lastpipe = False  # `shopt -s lastpipe` ran: a pipe's last stage runs in this shell
        self.allexport = False  # bash's `set -a`: every later assignment is exported
        self.cands: dict[str, frozenset] = {}  # the values a variable may hold in a loop's body, for paths only
        # what was written since this line of states began: each variable -> the values it took (None for one not
        # written literally), '' -> the folder. The paths of a branch share it; a state run apart starts its own
        self.written: dict[str, set] = {}
        self.brought: dict[str, set] = {}  # shared like `written`: each variable -> the origins of what it took
        self.places: frozenset = frozenset()  # where the folder is not known: the folders it is one of, or none
        self.removed: set[str] = set()  # the session's variables that `unset` took away
        self.arrays: dict[str, tuple] = {}  # a bash array -> the origins of each element the call gave it
        self.locals: dict[str, tuple] = {}  # in a function: its own variables -> (what the caller's held, surely so)
        self.open = False  # something out of sight may have set any variable: only what the call writes later is known
        self.sourced = ''  # the last file the call sourced, after which a variable is known where the call sets it again
        self.since: set[str] = set()  # the variables it did set again
        self.fixed: set[str] = set()  # variables an assignment may not leave as written: `readonly`, `declare -l`

    def copy(self, share: bool = False) -> State:
        """A state for what runs apart (a subshell, another shell), or with `share` for a path of a branch here."""
        other = State.__new__(State)
        other.__dict__ = {k: v.copy() if isinstance(v, (dict, list, set)) else v for k, v in self.__dict__.items()}
        other.written, other.brought = (self.written, self.brought) if share else ({}, {})
        return other

    def become(self, other: State) -> None:
        self.__dict__.update(other.__dict__)

    def meet(self, other: State) -> None:
        """Where two paths meet: what both leave the same stays known; the rest is not known after them."""
        if self.cwd != other.cwd or self.cwd is None:
            here, there = self.standing(), other.standing()
            self.lost = self.lost or other.lost or self.cwd != other.cwd
            self.cwd = None
            self.places = here | there if here and there and len(here | there) <= MAX_PLACES else frozenset()
        self.oldcwd = self.oldcwd if self.oldcwd == other.oldcwd else None
        if self.stack != other.stack:
            self.stack = [None] * max(len(self.stack), len(other.stack))
        keys = set(self.origins) | set(other.origins)
        met = {key: mine if mine == theirs else either(mine, theirs)
               for key in keys for mine, theirs in [(self.held(*key), other.held(*key))]}
        cands = {}
        for name in set(self.shell) | set(other.shell) | set(self.cands) | set(other.cands):
            pool = self.may_hold(name) | other.may_hold(name)
            if None not in pool and len(pool) > 1:
                cands[name] = frozenset(pool)
        for upper in self.removed ^ other.removed:  # taken away on one path only
            for st in (self, other):
                st.env.setdefault(upper, None if upper in st.removed else st.environ(upper)[1])
        self.removed &= other.removed
        for mine, theirs in ((self.shell, other.shell), (self.env, other.env), (self.ps, other.ps)):
            for name in set(mine) | set(theirs):
                if name not in mine or name not in theirs or mine[name] != theirs[name]:
                    mine[name] = None
                    self.lost_names.add(name)
        for key, brought in met.items():
            self.origins[key] = brought
        self.drives = {k: v for k, v in self.drives.items() if other.drives.get(k) == v}
        self.cands = cands
        self.arrays = {name: self.arrays.get(name, ()) + tuple(each for each in other.arrays.get(name, ())
                                                               if each not in self.arrays.get(name, ()))
                       for name in set(self.arrays) | set(other.arrays)}
        for name in set(self.locals) | set(other.locals):
            one, two = self.locals.get(name), other.locals.get(name)
            if one != two:
                self.locals[name] = ((one or two)[0], False)  # type: ignore[index]
        self.exported, self.lost_names = self.exported | other.exported, self.lost_names | other.lost_names
        self.failing, self.lost = self.failing and other.failing, self.lost or other.lost
        self.cdable, self.lastpipe = self.cdable or other.cdable, self.lastpipe or other.lastpipe
        self.allexport = self.allexport or other.allexport
        self.open, self.fixed = self.open or other.open, self.fixed | other.fixed
        self.sourced, self.since = self.sourced or other.sourced, self.since | other.since

    def standing(self) -> frozenset:
        return frozenset((self.cwd,)) if self.cwd is not None else self.places

    def may_hold(self, name: str) -> frozenset:
        """The values a bash variable may hold, with None among them when they are not known."""
        value = self.reference(name)[1]
        return frozenset((value,)) if value is not None else self.cands.get(name, frozenset((None,)))

    def reference(self, name: str) -> tuple[bool, str | None]:
        """What `$NAME` reads in bash: `lookup`, but not known where something out of sight may have set it. What a
        program or the shell reads by itself (`GIT_DIR`, `CDPATH`) stays as the call and the session leave it."""
        if name not in self.shell and (self.open or name in AUTOMATIC) and name not in ('PWD', 'OLDPWD', 'IFS'):
            return True, None
        return self.lookup(name, 'bash')

    def unread(self) -> None:
        """Something out of sight ran in this shell, or set a variable whose name cannot be read."""
        for name in [name for name in self.shell if name != BRANCH]:
            self.set_shell(name, None, 'bash', exported=name.upper() in self.exported,
                           origins=either(self.held('shell', name)))
        self.written.setdefault(EVERY, set()).add(None)
        self.removed.clear()
        self.open = True

    def integer(self, name: str) -> None:
        """A variable an arithmetic expression sets: an integer, which two of them stand for in a path."""
        seen = set(self.written.get(name, ()))
        self.set_shell(name, None, 'bash')
        self.written[name] = seen | INTEGERS
        self.cands[name] = INTEGERS

    def forget(self, name: str) -> None:
        """What `unset NAME` leaves: nothing sets the variable, in the call or in the session."""
        upper = name.upper()
        self.shell.pop(name, None)
        self.env.pop(upper, None)
        self.origins.pop(('shell', name), None)
        self.origins.pop(('env', upper), None)
        self.exported.discard(upper)
        self.lost_names.discard(name)
        self.cands.pop(name, None)
        self.arrays.pop(name, None)
        self.removed.add(upper)
        self.written.setdefault(name, set()).add('')

    def saved(self, name: str) -> tuple:
        upper = name.upper()
        return tuple((at, key in held, held.get(key)) for at, held, key in self.slots(name)) + (
            upper in self.exported, upper in self.removed, name in self.lost_names)

    def slots(self, name: str) -> tuple:
        upper = name.upper()
        return (('shell', self.shell, name), ('env', self.env, upper), ('origins', self.origins, ('shell', name)),
                ('origins', self.origins, ('env', upper)), ('cands', self.cands, name), ('arrays', self.arrays, name))

    def put_back(self, name: str, saved: tuple) -> None:
        for (_, held, key), (_, there, value) in zip(self.slots(name), saved):
            if there:
                held[key] = value
            else:
                held.pop(key, None)
        for names, key, there in zip((self.exported, self.removed, self.lost_names),
                                     (name.upper(), name.upper(), name), saved[-3:]):
            names.add(key) if there else names.discard(key)

    def leave_function(self, callers: dict) -> None:
        """The variables a function made its own go: what the caller's held is back."""
        for name, (saved, sure) in self.locals.items():
            now = self.held('shell', name)
            self.put_back(name, saved)
            if not sure:  # only some paths made it the function's own
                self.set_shell(name, None, 'bash', origins=either(now, self.held('shell', name)))
                self.lost_names.add(name)
        self.locals = callers

    def held(self, table: str, name: str) -> tuple:
        """The origins of what a variable of `shell` or `env` holds, or the session's variable of that name."""
        values = getattr(self, table)
        if name in values:
            return traced(values[name], self.origins.get((table, name), ()))
        found, value = self.environ(name)
        return traced(value, ((value or '', name.upper()),)) if found and value != '' else ()

    def unknown(self, written: dict, brought: dict) -> None:
        """What a loop's body may write is not known: on entry to its passes, and after a body that may leave early."""
        if EVERY in written:
            self.unread()
        for name in written:
            if name == EVERY:
                continue
            if name:
                origins = either(self.held('shell', name), *sorted(brought.get(name, ()), key=str))
                self.set_shell(name, None, 'bash', exported=name.upper() in self.exported, origins=origins)
                self.lost_names.add(name)
            else:
                self.move(None)
                self.lost, self.stack = True, [None] * len(self.stack)

    def environ(self, name: str) -> tuple[bool, str | None]:
        upper = name.upper()
        if upper in self.env:
            return True, self.env[upper]
        if upper in self.removed:
            return False, ''
        for key, value in self.ctx.environ.items():
            if key.upper() == upper:
                return True, value
        return False, ''

    def lookup(self, name: str, dialect: str) -> tuple[bool, str | None]:
        """(set, value): value None when unreadable; an unset name reads as the empty string."""
        upper = name.upper()
        if upper in ('PWD', 'OLDPWD') and dialect != 'powershell':
            return True, (self.cwd if upper == 'PWD' else self.oldcwd)
        if dialect == 'bash' and name in self.shell:
            return True, self.shell[name]
        if dialect == 'bash' and name == 'IFS':
            return True, ' \t\n'  # bash sets IFS when it starts and takes no value for it from the environment
        if upper in self.env:
            return True, self.env[upper]
        if upper in SHELL_CREATE_NAMES:
            found, value = self.environ(name)
            if found:
                return True, value
            roots = self.ctx.plugin_roots_raw
            if upper == 'CLAUDE_PLUGIN_ROOT' and len(roots) == 1:
                return True, roots[0]
            return True, None
        return self.environ(name)

    def origin(self, name: str, dialect: str) -> tuple:
        """The origins of the value `lookup` finds: the session's variable itself, those of the value the call gave
        the name, or nothing where they are not known."""
        upper = name.upper()
        if upper in ('PWD', 'OLDPWD') and dialect != 'powershell':
            return ()
        if dialect == 'bash' and name in self.shell:
            return self.origins.get(('shell', name), ())
        if upper in self.env:
            return self.origins.get(('env', upper), ())
        if upper in SHELL_CREATE_NAMES:
            return ()
        found, value = self.environ(name)
        return ((value, upper),) if found and value else ()

    def set_shell(self, name: str, value: str | None, dialect: str, exported: bool = False,
                  literal: bool = False, origins: tuple = ()) -> None:
        if name in self.fixed and dialect == 'bash':
            origins, value, literal = either(self.held('shell', name), traced(value, origins)), None, False
        self.lost_names.discard(name)
        self.since.add(name)
        self.cands.pop(name, None)
        self.written.setdefault(name, set()).add(value if literal else None)
        self.brought.setdefault(name, set()).add(traced(value, origins))
        self.arrays.pop(name, None)
        self.removed.discard(name[4:].upper() if name.lower().startswith('env:') else name.upper())
        if dialect == 'powershell':
            if name.lower().startswith('env:'):
                self.env[name[4:].upper()] = value
                self.origins['env', name[4:].upper()] = origins
                self.exported.add(name[4:].upper())
                return
            self.ps[name.lower()] = value
            return
        if dialect == 'cmd' or exported:
            self.env[name.upper()] = value
            self.origins['env', name.upper()] = origins
            self.exported.add(name.upper())
        if dialect == 'bash':
            self.shell[name] = value
            self.origins['shell', name] = origins

    def fall_back(self) -> None:
        """After the chain of a `cd` into a folder that is not there: in that folder, or where the `cd` ran."""
        places = [*(self.standing() or [None]), self.oldcwd]
        self.move(None)
        self.lost, self.places = True, frozenset(places) if None not in places else frozenset()

    def move(self, folder: str | None, failing: bool = False) -> None:
        self.oldcwd = self.cwd
        self.cwd = folder
        self.failing = failing
        self.lost = False
        self.places = frozenset()
        self.written.setdefault('', set())


class Ended(Exception):
    """No path through the commands being read goes on past this point: an `exit`, or a `break`, `continue` or
    `return`, recorded at the loop or function it leaves."""


def join(*states: State | None) -> State | None:
    """The state where paths meet (`State.meet`); None when no path goes on."""
    live = [st for st in states if st is not None]
    if not live:
        return None
    out = live[0].copy(share=True)
    for other in live[1:]:
        out.meet(other)
    return out


def failed(st: State | None) -> State | None:  # where a `cd` into a folder not there failed, the folder is not known
    if st is not None and st.failing:
        st = st.copy(share=True)
        st.fall_back()
    return st


def flat_tree(script) -> lexers.Node:
    """A PowerShell or cmd script as a list of `&&` chains of pipes; a chain PowerShell runs as a job runs apart."""
    root = lexers.Node('list')
    for simple in script.commands:
        if simple.stage and root.items:
            root.items[-1].items[-1].items.append(simple)
        elif simple.after == '&&' and root.items:
            root.items[-1].items.append(lexers.Node('pipe', [simple]))
            root.items[-1].ops.append('&&')
        else:
            root.items.append(lexers.Node('andor', [lexers.Node('pipe', [simple])]))
            root.ops.append(simple.background)
    return root


def one_chain(tree) -> bool:
    """Whether a text is one `&&` chain of plain commands, so that its success says each of them succeeded."""
    node = tree.items[0] if tree.kind == 'list' and len(tree.items) == 1 and not tree.ops[0] else tree
    parts = node.items if getattr(node, 'kind', '') == 'andor' and '||' not in node.ops else [node]
    parts = [p.items[0] if getattr(p, 'kind', '') == 'pipe' and len(p.items) == 1 else p for p in parts]
    return all(isinstance(p, lexers.Simple) and not (p.dropped or p.in_loop or p.loop_body or p.paren or p.background)
               for p in parts)


class Reader:
    def __init__(self, ctx, reading: str, unknown: bool) -> None:
        self.ctx = ctx
        self.reading = reading
        self.unknown = unknown
        self.invs: list[Inv] = []
        self.problems: list[str] = []
        self.counter = 0
        self.nonliteral_names: list[str] = []
        self.assigning: set[str] = set()  # the names the command being expanded assigns before its program
        self.cmd_lines: list[str] = []  # the cmd command lines being read
        self.sure = True  # whether the command being read runs only when everything before it in the call succeeded
        self.bash_whole = False  # unknown dialect: the bash reading read the text whole (`judged_here`)
        # whether bash is read in POSIX mode, where `command export NAME=$X` keeps its value whole; `posix_differs` says
        # that the call holds such a form, so that it is read in both modes
        self.posix = False
        self.posix_differs = False
        self.functions: dict[str, lexers.Node] = {}  # bash: each function defined where the reading stands -> its body
        self.function_reads = 0  # the function bodies read so far, against MAX_FUNCTION_READS
        self.defined: dict[str, int] = {}  # bash: each function name the call defines -> its body's identity
        self.share_functions = False  # the next text read runs in this shell (`eval`'s): its definitions stay
        # the text being read: its dialect, depth, wrappers, quoted texts, script and the spans `hidden_programs` found
        self.ctxt: tuple = ('bash', 0, [], [], None, {})
        self.feed: tuple | None = None  # what the text's first stages read on stdin
        self.frames: list[list] = []  # around the command, innermost last: [kind, states exits left there, any exit]
        self.loops: list[int] = []  # the loops around the command being read, outermost first
        self.readings = 0  # the passes over loop bodies read so far, against MAX_LOOP_READINGS
        self.dry = 0  # reading a loop's body on a scratch state for what it writes (`changes`)
        self.traps: list[tuple] = []  # each `trap` whose text the shell being read runs when it ends
        self.unplain = 0  # in a branch, a loop, a list's later part, a pipe, apart or a body: a definition may not hold

    # ---- expansion

    def expand(self, word: Word | None, st: State, dialect: str, subs: list) -> Arg:
        return self.expand_parts(word, st, dialect, subs)[0]

    def expand_parts(self, word: Word | None, st: State, dialect: str, subs: list) -> tuple[Arg, list]:
        """The word expanded as one word, and each part's (part, value or None, whether nothing sets it, the value's
        origins)."""
        if word is None:
            return Arg('', None), []
        out: list[str] = []
        unread: list[str] = []
        origins: list[tuple] = []
        pieces: list[tuple[Part, str | None, bool, tuple]] = []
        readable = True
        literal = True
        first = word.parts[0].kind if word.parts else 'lit'
        for part in word.parts:
            value, brought = self.part_value(part, st, dialect, subs)
            brought = traced(value, brought)
            origins += brought
            unset = False
            if part.kind != 'lit':
                literal = False
            if value is None:
                readable = False
                unread.append(shown(part, dialect))
            else:
                out.append(value)
                if process_substitution(part):
                    unread.append(shown(part, dialect))  # its value names a pipe, whose text is not known
                if part.kind == 'var' and part.text not in self.assigning and self.unset(part, st, dialect):
                    unread.append(shown(part, dialect))
                    unset = True
            pieces.append((part, value, unset, brought))
        var_led = first in ('var', 'sub', 'arith', 'expr', 'block', 'tilde')
        led = ''.join(value for _, value, _, _ in itertools.takewhile(lambda p: p[1] is not None and not p[2], pieces))
        unset_led = first == 'var' and self.unset(word.parts[0], st, dialect)
        piped = any(process_substitution(part) for part in word.parts)
        return Arg(word.raw, ''.join(out) if readable else None, var_led, word.quoted, literal, unset_led,
                   tuple(unread), piped=piped, origins=tuple(origins), led=led), pieces

    def fields(self, word: Word, st: State, dialect: str, subs: list) -> list[Arg]:
        """The words a command word becomes. Bash splits an unquoted expansion's value on blanks (the default IFS)
        and drops an empty one; a quoted expansion stays one word. PowerShell hands a variable to a program whole,
        but drops one that holds nothing and splats an array. A word whose expansion's value is not known keeps its
        one word, marked: the shell may drop it or split it."""
        arg, pieces = self.expand_parts(word, st, dialect, subs)
        if dialect == 'bash' and any(part.kind == 'lit' and not part.quoted and BRACE.search(part.text)
                                     for part in word.parts):
            return [replace(a, braced=True) for a in self.fields_of(arg, pieces, st, dialect)]
        return self.fields_of(arg, pieces, st, dialect)

    def fields_of(self, arg: Arg, pieces: list, st: State, dialect: str) -> list[Arg]:
        if dialect not in ('bash', 'powershell'):
            return [arg]
        splits = [(part, value, unset) for part, value, unset, _ in pieces
                  if not part.quoted and part.kind in (('var', 'sub', 'arith') if dialect == 'bash' else ('var',))]
        many = any(part.kind == 'var' and (part.text in ('@', '*') or '[@]' in part.text or '[*]' in part.text)
                   for part, _, _, _ in pieces)
        if not splits and not many:
            return [arg]
        unknown = many or any(value is None or unset for _, value, unset in splits)
        if dialect == 'powershell':
            if unknown or any(value == '' for _, value, _ in splits):
                return [replace(arg, fields_unknown=True)]
            return [arg]
        found, ifs = st.lookup('IFS', 'bash')
        if unknown or found and ifs != ' \t\n':
            unset = not many and ifs == ' \t\n' and all(value is not None for _, value, _ in splits)
            return [replace(arg, fields_unknown=True, fields_unset=unset)]
        split_ids = {id(part) for part, _, _ in splits}
        words: list[tuple[str, tuple]] = []
        current = ''
        origins: tuple = ()
        held = False  # the word being built holds text, or a quoted part, so it stays even when empty
        for part, value, _, brought in pieces:
            if id(part) not in split_ids:
                current += value or ''
                origins += brought
                held = held or part.quoted or bool(value)
                continue
            at = 0
            for chunk in re.split(r'([ \t\n]+)', value or ''):
                if not chunk:
                    continue
                start, at = at, at + len(chunk)
                if chunk.strip(' \t\n') == '':
                    if held:
                        words.append((current, origins))
                    current, origins, held = '', (), False
                    continue
                current += chunk
                origins += cut(brought, start, at)
                held = True
        if held:
            words.append((current, origins))
        return [Arg(arg.raw, w, arg.var_led, arg.quoted, False, False, arg.unread, piped=arg.piped, origins=origins)
                for w, origins in words]

    def declares(self, words: list[Word]) -> bool:
        """Whether bash reads the command as a declaration, whose `NAME=value` arguments it does not split: its name,
        as written, is `export`, `declare`, `typeset`, `local` or `readonly`. In POSIX mode alone, one or more
        `command` words may stand before the name."""
        names = [plain_text(word) for word in words]
        at = next((k for k, name in enumerate(names) if name != 'command'), len(names))
        if at == len(names) or names[at] not in LITERAL_DECLARERS:
            return False
        if at and any(plain_assignment(word) for word in words[at + 1:]):
            self.posix_differs = True
        return at == 0 or self.posix

    def unset(self, part: Part, st: State, dialect: str) -> bool:
        """Whether a plain variable reference names a variable that nothing sets: not the session's environment, not
        an assignment earlier in the call."""
        name = part.text
        if dialect == 'bash':
            if part.op is not None or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or name in st.shell:
                return False
            return not st.reference(name)[0]
        if dialect == 'powershell':
            lower = name.lower()
            if lower.startswith('env:'):
                return not st.lookup(name[4:], 'powershell')[0]
            if ':' in lower or lower in st.ps or lower in PS_AUTOMATIC:
                return False
            return not st.lookup(name, 'powershell')[0]
        return False

    def part_value(self, part: Part, st: State, dialect: str, subs: list) -> tuple[str | None, tuple]:
        """A part's value, None when unreadable, and its origins: none unless a variable's."""
        if part.kind == 'var':
            if part.arg is not None:
                # the commands in a default's substitutions (`${X:-$(...)}`) are read whether or not it is used
                self.expand(part.arg, st, dialect, subs)
            return self.variable(part, st, dialect)
        if part.kind == 'tilde' and not part.text:
            return st.lookup('HOME', 'bash')[1], st.origin('HOME', 'bash')
        return self.other_value(part, st, subs), ()

    def other_value(self, part: Part, st: State, subs: list) -> str | None:
        if part.kind == 'lit':
            return part.text
        if part.kind == 'tilde':
            return None  # another account's home
        if part.kind == 'sub':
            subs.append((part.text, part.dialect))
            if process_substitution(part):
                # bash runs the command and hands the program a pipe's name in place of the word
                return PIPE_NAME
            if part.op and part.op.startswith('raw:'):
                subs.append((part.op[4:], part.dialect))
            return self.substitution(part.text, part.dialect, st)
        if part.kind == 'block':
            subs.append((part.text, 'powershell'))
            return None
        if part.kind == 'arith':
            for each in lexers.expansions(part.text):
                self.part_value(each, st, 'bash', subs)
            names = lexers.arithmetic_names(part.text)
            for name in names:
                st.integer(name)
                self.nonliteral_names.append(name)
            return None
        if part.kind == 'expr':
            subs.append((part.text, 'expr'))
            return None
        return None

    def native_variable(self, part: Part, st: State, dialect: str) -> str | None:
        """A PowerShell or cmd variable's value."""
        name = part.text
        if dialect == 'powershell':
            lower = name.lower()
            if lower.startswith('env:'):
                return st.lookup(name[4:], 'powershell')[1]
            if ':' in lower:
                return None
            if lower == 'null':
                return ''
            if lower in ('true', 'false'):
                return lower
            if lower in ('_', '$', '^', '?', 'args', 'input', 'matches', 'psscriptroot', 'pscommandpath',
                         'lastexitcode', 'error', 'myinvocation', 'psitem'):
                return None
            if lower == 'home':
                return st.lookup('USERPROFILE', 'powershell')[1]
            if lower == 'pwd':
                return st.cwd
            if lower in st.ps:
                return st.ps[lower]
            # a name the call never assigns reads as the session's variable of that name, as every reading does
            return st.lookup(name, 'powershell')[1]
        if part.op == 'other':
            return None
        if name.upper() == 'CD':
            return st.cwd
        found, value = st.lookup(name, 'cmd')
        return value if found else '%' + name + '%'

    def variable(self, part: Part, st: State, dialect: str) -> tuple[str | None, tuple]:
        """A variable reference's value, None when unreadable, and its origins (`Arg.origins`)."""
        name = part.text
        if dialect != 'bash':
            plain = name[4:] if name.lower().startswith('env:') else name
            return self.native_variable(part, st, dialect), st.origin(plain, dialect)
        if name in ('?', '#', '$', '!', '-'):
            return '0', ()
        if name in ('@', '*') or name.isdigit():
            return None, ()
        found, value = st.reference(name)
        origins = st.origin(name, 'bash')
        op = part.op
        if op is None:
            return value, origins
        if op == 'length':
            return None if value is None else str(len(value)), ()
        if op == 'other':
            return None, either(*st.arrays[name]) if name in st.arrays else ()
        colon = op.startswith(':')
        base = op.lstrip(':')
        empty = value == '' or not found
        # `:-`, `:=`, `:+` act on an unset or empty name; `-`, `=`, `+` on an unset one only
        trigger = empty if colon else not found
        if value is None and base in ('-', '=', '+') and part.arg:
            # whether the written text stands in is not known
            alt = self.expand(part.arg, st, 'bash', [])
            made = either(alt.origins, () if base == '+' else traced(None, origins))
            if base == '=':  # the default joins the values the variable may hold
                may = st.may_hold(name) - ({''} if colon else set()) | {alt.value}
                st.set_shell(name, None, 'bash', origins=made)
                if None not in may:
                    st.cands[name] = may
            return None, made
        if base in ('-', '='):
            if value is None:
                return None, ()
            if not trigger:
                return value, origins
            alt = self.expand(part.arg, st, 'bash', []) if part.arg else Arg('', '')
            if base == '=':
                st.set_shell(name, alt.value, 'bash', origins=alt.origins)
            return alt.value, alt.origins
        if base == '+':
            if value is None:
                return None, ()
            if trigger:
                return '', ()
            alt = self.expand(part.arg, st, 'bash', []) if part.arg else Arg('', '')
            return alt.value, alt.origins
        if base == '?':
            return value, origins
        return None, ()

    def appended(self, name: str, arg: Arg, st: State, dialect: str) -> Arg:
        """What `NAME+=value` leaves in the name: what it held, then the value."""
        plain = name[4:] if name.lower().startswith('env:') else name
        old = st.lookup(plain, dialect)[1]
        value = None if old is None or arg.value is None else old + arg.value
        return Arg(arg.raw, value, arg.var_led, arg.quoted, False, unread=arg.unread,
                   origins=traced(old, st.origin(plain, dialect)) + traced(arg.value, arg.origins))

    def argument_words(self, word: Word, dialect: str) -> list[Word]:
        """The words an argument written `NAME=value` becomes before its expansion: bash expands its braces, then the
        tildes of its value."""
        if dialect != 'bash' or not plain_assignment(word):
            return [word]
        made = lexers.braces(word)
        if made is None:
            self.problems.append(MANY_BRACES)
            return [word]
        out = []
        for each in made:
            prefix = lexers.ASSIGNMENT.match(each.parts[0].text).group(0)  # type: ignore[union-attr]
            value = lexers.tildes(lexers.strip_prefix(each, len(prefix)))
            out.append(Word([Part('lit', prefix), *value.parts], each.raw))
        return out

    def substitution(self, body: str, dialect: str, st: State) -> str | None:
        text = body.strip()
        words = text.split()
        if words[:2] == ['git', 'rev-parse'] and words[2:] == ['--show-toplevel']:
            return self.ctx.repo_top(st.cwd)
        if words and words[0] == 'mktemp' and '-d' in words[1:]:
            temp = st.lookup('TEMP', dialect)[1] or st.lookup('TMP', dialect)[1]
            if temp is None:
                return None
            self.counter += 1
            return ntpath.join(temp, f'tmp.guard{self.counter}')
        if words in (['pwd'], ['Get-Location'], ['get-location']):
            return st.cwd
        if dialect == 'bash' and words and words[0] == 'cat':
            # `$(cat <<'EOF' ... EOF)`: a quoted heredoc is literal text, less the newlines the substitution drops
            script = lexers.parse_bash(text)
            if len(script.commands) == 1 and not script.problems:
                command = script.commands[0]
                redirs = command.redirs
                if [w.raw for w in command.words] == ['cat'] and not command.assigns and len(redirs) == 1 and \
                        redirs[0].op == '<<' and not redirs[0].expand:
                    return (redirs[0].body or '').rstrip('\n')
        return None

    # ---- reading

    def read(self, text: str, dialect: str, st: State, depth: int, via: list[str], wrapped: list[str],
             stdin: tuple | None = None, one_parse: bool = True) -> None:
        if depth > MAX_DEPTH:
            self.problems.append('the command nests wrappers too deeply to be read')
            return
        if not one_parse:
            # a script fed on stdin: pwsh and cmd end a line at `\r\n` and at a lone `\r` too
            text = text.replace('\r\n', '\n').replace('\r', '\n')
        if dialect == 'cmd':
            self.cmd_lines.append(text)
            try:
                self.read_script(text, dialect, st, depth, via, wrapped, stdin, one_parse)
            finally:
                self.cmd_lines.pop()
            return
        self.read_script(text, dialect, st, depth, via, wrapped, stdin, one_parse)

    def read_script(self, text: str, dialect: str, st: State, depth: int, via: list[str], wrapped: list[str],
                    stdin: tuple | None, one_parse: bool) -> None:
        share, self.share_functions = self.share_functions, False
        script = lexers.parse(text, dialect)
        # an open quote in a bash text the PowerShell or cmd reading handed on (`bash -c 'a b'`, which cmd cuts at
        # the blank) is that reading's cut, not the call's text: bash would refuse it and run nothing
        self.problems.extend(p for p in script.problems if not (p == lexers.UNCLOSED and self.reading != 'bash'))
        if never_parses(script, dialect):
            if one_parse:
                return
            # pwsh and cmd run a script fed on stdin a statement at a time; the reader judges it line by line only
            # when no line could join lines or hide one, and refuses it otherwise
            lines = lexers.stdin_lines(text)
            if lines is None:
                self.problems.append('the script fed on stdin holds a form that may join or hide its lines')
                return
            for part in lines:
                self.read(part, dialect, st, depth, via, wrapped)
            return
        tree = (script.tree or lexers.Node('list')) if dialect == 'bash' else flat_tree(script)
        hidden = hidden_programs(script, judged_pattern(self.ctx)) if self.judged_here(dialect, via) else {}
        saved = self.functions
        if not share:
            # a text run apart keeps what it defines, and an exit in it leaves no loop or function outside it
            self.functions = dict(saved)
            self.frames.append(['apart', [], False, []])
        mark, end = len(self.traps), None
        try:
            end = self.run_text(tree, st, (dialect, depth, via, wrapped, script, hidden), stdin)
        except Ended:
            if share:
                raise
        finally:
            if not share:
                self.end_traps(mark, end, st)
                self.functions = saved
        if end is not None:
            st.become(end)

    def end_traps(self, mark: int, end: State | None, st: State) -> None:
        """The end of what runs in a shell of its own: the texts its `trap`s hold run now, in the state it ends in."""
        frame = self.frames.pop()
        due = self.traps[mark:]
        del self.traps[mark:]
        ends = join(end, *frame[1]) or st
        for inv, text, depth, via, wrapped, args in due:
            sure, self.sure = self.sure, False
            self.body(inv, text, 'bash', ends.copy(), depth, via, wrapped, args)
            self.sure = sure

    def run_text(self, tree, st: State, ctxt: tuple, feed: tuple | None) -> State:
        saved = self.ctxt, self.feed, self.sure
        self.ctxt, self.feed = ctxt, feed
        # a wrapper's success says only that its text's last command succeeded: sure only along one `&&` chain
        self.sure = self.sure and (ctxt[1] == 0 or one_chain(tree))
        try:
            return self.run(tree, st)
        finally:
            self.ctxt, self.feed, self.sure = saved

    def run(self, node, st: State, line: list | None = None, key=None, feed=None) -> State:
        """Read a command (a pipe's stage, with `line`) from the state it starts in: the state it ends in, or `Ended`
        when no path through it goes on. The first command of a list or an `&&`/`||` list always runs; where paths meet
        (`join`) a value stays known only when every path that goes on leaves it the same; an exit's path does not."""
        kind = getattr(node, 'kind', 'simple')
        if kind == 'simple':
            fed = self.feed if line is None else feed
            return self.leaf(node, st, [] if line is None else line, key or id(node), fed)
        if line is not None:  # a compound stage: its first commands read what the stage before it writes
            saved, self.feed = self.feed, feed
            try:
                return self.run(node, st)
            finally:
                self.feed = saved
        if kind in ('list', 'group'):
            for index, item in enumerate(node.items):
                background = kind == 'list' and node.ops[index]
                if index or background:
                    self.sure = False  # what follows `;` or `&` runs whether or not what came before succeeded
                if background:
                    self.apart(item, st)
                    continue
                st = self.run(item, st)
                if st.failing:
                    st.fall_back()
            return st
        if kind == 'sub':
            self.apart(lexers.Node('group', node.items), st)  # a `cd` in it stays there; a branch moved in it does not
            return st
        if kind == 'def':
            self.define(node)
            return st
        if kind == 'pipe':
            return self.pipe(node, st)
        if kind == 'andor':
            first = not self.invs
            succ = fail = self.run(node.items[0], st)
            if first and node.ops[:1] == ['&&'] and self.arrived(node.items[0], succ):
                fail = None  # type: ignore[assignment]
            self.unplain += 1
            try:
                for op, item in zip(node.ops, node.items[1:]):
                    self.sure = self.sure and op == '&&'
                    start = succ if op == '&&' else failed(fail)
                    out = None if start is None else self.attempt(item, start.copy(share=True))
                    if fail is None and out is not None and not (isinstance(
                            item, lexers.Simple) and item.assigns and not item.words and not item.redirs):
                        fail = start  # the first command that may fail, which may have changed nothing
                    succ, fail = (out, join(out, fail)) if op == '&&' else (join(succ, out), out)
            finally:
                self.unplain -= 1
            return self.joined([succ, fail])
        self.sure = False
        self.unplain += 1
        try:
            if kind == 'loop':
                return self.loop(node, st)
            ends = []
            if kind == 'case':
                if node.head is not None:
                    st = self.leaf(node.head, st, [], id(node.head), None)
                return self.arms(node, st)
            # `if`: each condition runs where the one before failed, each body where its condition succeeded
            for k in range(0, len(node.items) - 1, 2):
                st = self.attempt(node.items[k], st)  # type: ignore[assignment]
                if st is None:
                    return self.joined(ends)
                ends.append(self.attempt(node.items[k + 1], st.copy(share=True)))
            return self.joined(ends + [self.attempt(node.items[-1], st) if len(node.items) % 2 else st])
        finally:
            self.unplain -= 1

    def arrived(self, node, st: State) -> bool:
        """Whether a command, the call's first, is a `cd` to one folder that is there: nothing ran before it that
        could take the folder away, so it does not fail."""
        if not isinstance(node, lexers.Simple) or len(self.invs) != 1 or node.redirs or self.ctxt[0] != 'bash':
            return False
        made = self.invs[0]
        return made.name == 'cd' and len(made.args) == 1 and not made.args[0].fields_unknown and \
            bool(made.args[0].value) and not made.args[0].value.startswith('-') and \
            not st.failing and st.cwd is not None and os.path.isdir(st.cwd)

    def arms(self, node, st: State) -> State:
        """A `case`: one arm runs, or none. After `;&` the next arm runs too, and after `;;&` any later one may."""
        ends: list = [] if node.full else [st]
        later: list = []  # the states `;;&` leaves for any later arm
        falls: list = []  # the states `;&` leaves for the next one
        for arm, op in zip(node.items, node.ops):
            starts = [st, *later, *falls]
            if len(starts) > MAX_ARM_STARTS:
                starts = [join(*starts)]
            made = [end for start in starts if (end := self.attempt(arm, start.copy(share=True))) is not None]
            falls = made if op == ';&' else []
            later += made if op == ';;&' else []
            ends += made if op != ';&' else []
        return self.joined(ends + falls)

    def attempt(self, node, st: State) -> State | None:
        try:
            return self.run(node, st)
        except Ended:
            return None

    def joined(self, states: list) -> State:
        end = join(*states)
        if end is None:
            raise Ended
        return end

    def apart(self, node, st: State, line: list | None = None, key=None, feed=None) -> None:
        """What runs apart from the caller's shell (a subshell, a pipe's stage, a list ended by `&`): read on a copy
        of the state, with its own functions; an exit in it leaves no loop or function outside it."""
        saved = self.functions
        self.functions = dict(saved)
        self.frames.append(['apart', [], False, []])
        self.unplain += 1
        mark, end, inner = len(self.traps), None, st.copy()
        try:
            end = self.run(node, inner, line, key, feed)
        except Ended:
            pass
        finally:
            self.end_traps(mark, end, inner)
            self.functions = saved
            self.unplain -= 1
        if BRANCH in inner.written:  # a branch moved apart stays moved: as it ended there, or not known
            st.set_shell(BRANCH, end and end.shell.get(BRANCH), 'bash')

    def pipe(self, node, st: State) -> State:
        """A pipe: bash and cmd run each stage apart, bash under `lastpipe` the last one in the caller's shell;
        PowerShell runs each in its own. A stage reads what the one before it writes."""
        dialect, depth = self.ctxt[0], self.ctxt[1]
        many = len(node.items) > 1
        self.sure = self.sure and not many
        self.unplain += many
        line, feed, start = [], self.feed, len(self.invs)
        try:
            for k, stage in enumerate(node.items):
                if k:
                    simple = isinstance(node.items[k - 1], lexers.Simple)
                    feed = producer_text(line, k - 1) if simple else group_feed(self.invs[start:], depth)
                start = len(self.invs)
                if not many or dialect == 'powershell' or k == len(node.items) - 1 and dialect == 'bash' and \
                        st.lastpipe:
                    st = self.run(stage, st, line, id(node), feed)
                else:
                    self.apart(stage, st, line, id(node), feed)
        finally:
            self.unplain -= many
        return st

    def leaf(self, simple: lexers.Simple, st: State, line: list, key, feed) -> State:
        dialect, depth, via, wrapped, script, hidden = self.ctxt
        if simple.dropped or simple.paren or simple.in_loop or simple.loop_body or simple.background:
            self.sure = False
        first, noted, earlier = len(self.invs), len(self.problems), list(line)
        before = st.copy() if st.cands or st.places else None
        subs_end = self.simple(simple, dialect, st, depth, via, wrapped, line, key, feed)
        # a wrapper's text (`cmd /c "..."`, `pwsh -c '...'`) is read in its own dialect, with this rule there
        wrapper = subs_end < len(self.invs) and self.invs[subs_end].wrapper is not None
        for start, end in () if wrapper else hidden.get(id(simple), ()):
            # a judged program standing where the reader read no program: read from there on as a command
            sure, self.sure = self.sure, False
            self.read(script.text[start:end], dialect, st.copy(), depth + 1, via + ['text'], wrapped)
            self.sure = sure
        mark = self.loops[0] if self.loops else (id(script), simple.in_loop) if simple.in_loop else None
        for made in self.invs[first:]:
            made.loop = made.loop or mark
        if simple.loop_body:
            # a PowerShell loop: what its blocks and conditions run sits in the loop, the statement itself not
            for made in self.invs[first:subs_end]:
                made.loop = made.loop or (id(script), 'body', simple.loop_body)
        if before is not None:
            self.alternatives(simple, before, key, feed, first, noted, earlier, st)
        found = lexers.exit_of(simple.words) if dialect == 'bash' else None
        if found is not None:
            self.leave(*found, st)
        return st

    def leave(self, word: str, count: int | None, st: State) -> None:
        """An exit ends its path; a `break` or `continue` (`count` loops out, the outermost when None) is recorded at
        the loop it leaves, a `return` at its function. With no such loop or function in this shell, bash goes on."""
        targets = []
        if word == 'exit' and self.traps and not self.dry:
            next(frame for frame in reversed(self.frames) if frame[0] == 'apart')[1].append(st.copy())
        for frame in reversed(self.frames):
            if frame[0] == 'apart' or frame[0] == 'function' and word != 'return':
                break
            if frame[0] == ('function' if word == 'return' else 'loop'):
                targets.append(frame)
                if word == 'return' or count is not None and len(targets) >= count:
                    break
        if word != 'exit':
            if not targets:
                return
            targets[-1][2] = True
            if not self.dry:
                targets[-1][1].append(state := st.copy(share=True))
                if word == 'continue':
                    targets[-1][3].append(state)
        raise Ended

    def loop(self, node, st: State) -> State:
        """A loop. A `for` over literal words runs once per word, so it is read as it runs, each pass from the state the
        one before it leaves. Any other loop is read once, from a state where what its body may write is not known, and
        it may run no pass."""
        var, words, found = node.loop
        if node.head is not None:
            st = self.leaf(node.head, st, [], id(node.head), None)
        listed = [arg for word in found for arg in [self.expand(word, st, 'bash', [])]] if var else []
        if words and not self.dry and self.readings + len(words) <= MAX_LOOP_READINGS:
            return self.unrolled(node, st, var, words, listed)
        written, brought = ({}, {}) if self.dry else self.changes(node, st, var, listed)
        entry = st.copy(share=True)
        names = [name for name in written if name not in ('', var, BRANCH, EVERY)]
        # the values a variable may hold in a pass, for paths (`alternatives`): the entry's and those the body writes
        pools = {name: entry.may_hold(name) | set(written[name]) for name in names}
        entry.unknown(written, brought)
        entry.cands.update({name: frozenset(pool) for name, pool in pools.items() if None not in pool})
        frame: list = ['loop', [], False, []]
        self.frames.append(frame)
        self.loops.append(id(node))
        ends: list = []
        try:
            self.readings += not self.dry
            here: State | None = entry.copy(share=True)
            if var:
                self.take_word(var, None, listed, here)  # type: ignore[arg-type]
            if len(node.items) == 2:
                here = self.attempt(node.items[0], here)  # type: ignore[arg-type]
                ends.append(here)
            else:
                ends.append(entry)  # no pass
            ends.append(None if here is None else self.attempt(node.items[-1], here.copy(share=True)))
        finally:
            self.frames.pop()
            self.loops.pop()
        end = self.joined(ends + frame[1])
        end.lost_names.update(name for name in [*written, var] if name and end.shell.get(name, '') is None)
        end.lost = end.lost or '' in written and end.cwd is None
        return end

    def unrolled(self, node, st: State, var: str, words: list[str], listed: list[Arg]) -> State:
        frame: list = ['loop', [], False, []]
        self.frames.append(frame)
        self.loops.append(id(node))
        here: State | None = st
        try:
            for word in words:
                self.readings += 1
                left = len(frame[3])
                here = here.copy(share=True)  # type: ignore[union-attr]
                self.take_word(var, word, listed, here)
                here = join(self.attempt(node.items[-1], here), *frame[3][left:])
                if here is None:
                    break
        finally:
            self.frames.pop()
            self.loops.pop()
        return self.joined([here, *frame[1]])

    def take_word(self, var: str, word: str | None, listed: list[Arg], st: State) -> None:
        """A loop's variable takes a word of its list, or one of them that is not known."""
        origins = either(*(traced(arg.value, arg.origins) for arg in listed)) if word is None else ()
        st.set_shell(var, word, 'bash', literal=True, origins=origins)
        if st.environ(var)[0] or var.upper() in st.exported:
            # one the programs it runs are given is an assignment like any other
            inv = Inv(self.reading, 'bash', None, Arg('', ''), [], cwd=st.cwd, depth=self.ctxt[1],
                      via=list(self.ctxt[2]), wrapped=list(self.ctxt[3]), cwd_lost=st.cwd is None and st.lost)
            inv.assigns.append((var, Arg('$' + var, word, origins=origins), 'standalone-exported'))
            self.add(inv, [])

    def changes(self, node, st: State, var: str | None, listed: list[Arg]) -> tuple[dict, dict]:
        """What a loop's condition and body may write, with its origins, from a reading on a scratch copy of the state
        whose invocations and problems are dropped. A body that ends in the folder it starts in, whatever its variables hold,
        does not change the folder."""
        mark = len(self.invs), len(self.problems), self.function_reads, dict(self.defined), self.functions
        trapped = len(self.traps)

        def reading(start: State) -> tuple[list, bool]:
            ends = []
            frame: list = ['loop', [], False, []]
            self.functions = dict(mark[4])
            self.frames.append(frame)
            self.dry += 1
            try:
                if var:
                    self.take_word(var, None, listed, start)
                for part in node.items:
                    ends.append(self.attempt(part, (ends[-1] if ends and ends[-1] else start).copy(share=True)))
            finally:
                self.dry -= 1
                self.frames.pop()
                del self.invs[mark[0]:], self.problems[mark[1]:], self.traps[trapped:]
                self.function_reads, self.defined, self.functions = mark[2], dict(mark[3]), mark[4]
            return ends, frame[2]

        scratch = st.copy()
        reading(scratch)
        written, brought = scratch.written, scratch.brought
        if '' in written and st.cwd is not None:
            again = st.copy()
            again.unknown({name: each for name, each in written.items() if name}, brought)
            ends, left = reading(again)
            if not left and all(end is not None and end.cwd == st.cwd and end.stack == st.stack for end in ends):
                del written['']
        return written, brought

    def settled(self, inv: Inv, names: list[str]) -> bool:
        """Whether what a command leaves unread is only the variables `names`, whose every possible value is known."""
        unread = [{u.strip('${}') for u in arg.unread} or {''}
                  for arg in [inv.program, *inv.args, *(target for _, target in inv.redirs if target is not None),
                              *(arg for _, arg, _ in inv.assigns)]
                  if arg.value is None or arg.fields_unknown and not arg.fields_unset]
        unread += [{u.strip('${}') for u in inv.stdin_unread}, {inv.lead.strip('"${}')} if inv.lead else set()]
        return all(each <= set(names) for each in unread)

    def shape(self, st: State, moves: bool) -> tuple:
        """What a command may leave to the next: the variables, the functions, the options, and, but for a plain `cd`
        whose folders the caller follows, the folder."""
        shell, env = ({name: value for name, value in held.items() if name != '_' and not (moves and name == BRANCH)}
                      for held in (st.shell, st.env))
        place = () if moves else (st.cwd, list(st.stack), st.lost, st.places)
        return (shell, env, dict(st.ps), st.removed - {'_'}, st.exported - {'_'}, set(st.fixed), st.open, place,
                dict(self.functions), st.cdable, st.lastpipe, st.allexport, dict(st.drives))

    def alternatives(self, simple: lexers.Simple, st: State, key, feed, first: int, noted: int, line: list,
                     after: State, whole: bool = True) -> None:
        """A command that reads a variable holding one of a few values, or runs in one of a few folders, is read again
        with each, from the state before it. Where those values are all that is unread in it, outside a loop, the
        readings are judged in its place; otherwise, and where one changes what the next command finds (`eval "$CMD"`), it
        is judged too, and they for the paths they name only. `after`, the state it leaves, takes the folders a `cd` to
        such a variable may leave the call in."""
        words = simple.words + [r.target for r in simple.redirs if r.target is not None]
        names = sorted({p.text for w in words for p in w.parts if p.kind == 'var' and p.text in st.cands})
        places = sorted(st.places) if st.cwd is None else []
        if not names and not places or \
                math.prod(len(st.cands[n]) for n in names) * max(len(places), 1) > MAX_LOOP_READINGS:
            return
        # an integer's two values stand for it in a path alone
        whole = whole and bool(names) and not places and not self.loops and not simple.in_loop and not simple.loop_body and \
            not any(st.cands[n] & INTEGERS for n in names) and \
            all(self.settled(inv, names) for inv in self.invs[first:])
        mark, problems, given = len(self.invs), len(self.problems), self.problems[noted:]
        if whole:
            del self.problems[noted:]  # each reading gives its own
        later = self.invs[first].later if whole and first < mark else []
        moves = bool(names) and first < mark and self.invs[mark - 1].name in ('cd', 'pushd')
        ends = []
        changed = False
        for place, *values in itertools.product(places or [st.cwd], *(sorted(st.cands[n]) for n in names)):
            other = st.copy()
            other.cands = {}  # so no command it reads is read again
            other.shell.update(zip(names, values))
            if places:
                other.cwd, other.lost, other.places = place, False, frozenset()
            before = self.shape(other, moves)
            try:
                self.simple(simple, self.ctxt[0], other, self.ctxt[1], self.ctxt[2], self.ctxt[3],
                            list(line) if whole else [], key, feed)
            except Ended:
                changed = True
                continue
            changed = changed or self.shape(other, moves) != before
            ends.append(other)
        if whole and changed:
            del self.invs[mark:]
            self.problems[noted:] = given
            self.alternatives(simple, st, key, feed, first, noted, line, after, False)
            return
        for made in self.invs[first:mark]:
            made.cands = made.cands | frozenset(names)
            made.placed = made.placed or bool(places)
            made.replaced = id(simple) if whole else None
        if moves and ends:
            folders = [place for end in ends for place in end.standing() or [None]]
            if None not in folders and len(set(folders)) <= MAX_PLACES:
                after.cwd = folders[0] if len(set(folders)) == 1 else None
                after.lost, after.places = after.cwd is None, frozenset(folders)
                after.failing = any(end.failing for end in ends)
        if not whole:
            del self.problems[problems:]
        for made in self.invs[mark:]:
            made.alt, made.placed = True, bool(places)
            if whole:
                made.whole, made.replaced = True, id(simple)
                if made.depth == self.ctxt[1]:
                    made.later = later  # the stages after it, which the reader adds to the command itself

    def define(self, node) -> None:
        """A definition is followed only when it runs plainly in the caller's shell, is the call's only definition of
        its name (in any reading), and hides no program the reader reads itself."""
        name, body = node.name, node.items[0]
        again = self.defined.get(name, id(body)) != id(body)
        if self.unplain or again or not name or reserved_function(name, self.ctx):
            if lexers.FUNCTION_PLAIN not in self.problems:
                self.problems.append(lexers.FUNCTION_PLAIN)
        if name:
            self.defined[name] = id(body)
            self.functions[name] = body

    def judged_here(self, dialect: str, via: list[str]) -> bool:
        """Whether a judged program standing where no program position is read is read as a command in this text:
        in PowerShell and cmd text, but not in the PowerShell and cmd readings of a text the unknown dialect also read
        whole as bash, unless inside a `cmd` or a PowerShell the call itself writes."""
        if dialect not in ('powershell', 'cmd'):
            return False
        return not self.bash_whole or any(name == 'cmd' or name in PS_SHELLS for name in via)

    def simple(self, simple: lexers.Simple, dialect: str, st: State, depth: int, via: list[str],
               wrapped: list[str], line: list, key, stdin: tuple | None) -> int:
        """Read one command; the number of invocations made once its substitutions and script blocks were read,
        before its own."""
        subs: list = []
        self.nonliteral_names = []
        assigning = {name for name, _, _ in simple.assigns}
        self.assigning = assigning
        for name in simple.nonliteral:
            st.set_shell(name, None, dialect)
        for name in simple.integers:
            st.integer(name)
        for name, op, elements in simple.arrays:
            made = [self.expand(lexers.tildes(word), st, dialect, []) for word in elements]
            held = tuple(traced(arg.value, arg.origins) for arg in made)
            kept = st.arrays.get(name, (st.held('shell', name),) if st.lookup(name, 'bash')[1] != '' else ())
            first = made[0] if made else Arg('', '')
            if op == '=':
                st.set_shell(name, first.value, 'bash', origins=first.origins)
            elif not kept:
                st.set_shell(name, None, 'bash', origins=first.origins)
            st.arrays[name] = (kept if op == '+=' else ()) + held
        assigns = []
        # each assignment sees those before it; before a program they hold for that program alone, and only what an
        # expansion assigns (`${X:=y}`) stays
        seen = st.copy() if simple.words and len(simple.assigns) > 1 else st
        for name, op, word in simple.assigns:
            arg = self.expand(lexers.tildes(word) if dialect == 'bash' else word, seen, dialect, subs)
            if op == '+=':
                arg = self.appended(name, arg, seen, dialect)
            assigns.append((name, arg))
            if len(simple.assigns) > 1:
                seen.set_shell(name, arg.value, dialect, origins=arg.origins)
        for name, value in list(seen.shell.items()) if seen is not st else ():
            if name not in assigning and (name not in st.shell or st.shell[name] != value):
                st.set_shell(name, value, dialect, origins=seen.origins.get(('shell', name), ()))
        for word in getattr(simple, 'extra', ()):
            self.expand(word, st, dialect, subs)  # a test's, a case word's or a loop list's substitutions
        declares = dialect == 'bash' and self.declares(simple.words)
        argv = [field_ for word in simple.words for w in self.argument_words(word, dialect)
                for field_ in ([self.expand(w, st, dialect, subs)] if declares and plain_assignment(w)
                               else self.fields(w, st, dialect, subs))]
        if argv and '_' in st.shell:
            st.forget('_')
        redirs: list[tuple[str, Arg | None]] = []
        heredoc = None
        for redir in simple.redirs:
            if redir.op == 'dup':
                continue
            if redir.op == '<<':
                heredoc = (redir.body or '', redir.expand)
                continue
            target = self.expand(redir.target, st, dialect, subs) if redir.target else None
            if redir.op == '<<<':
                heredoc = ('herestring', target)
                continue
            redirs.append((redir.op, target))
        sure, self.sure = self.sure, False  # a substitution or a block runs whether or not what it holds succeeds
        for body, sub_dialect in subs:
            if sub_dialect == 'expr':
                continue
            self.read(body, sub_dialect, st.copy(), depth + 1, via + ['$()'], wrapped)
        self.sure = sure
        subs_end = len(self.invs)
        nonliteral = list(simple.nonliteral) + list(self.nonliteral_names)
        if dialect == 'bash' and simple.words and PATTERN_PROGRAM not in self.problems and any(
                part.kind == 'lit' and not part.quoted and '=' not in part.text and
                (BRACE.search(part.text) or GLOB_WORD.search(part.text)) for part in simple.words[0].parts):
            self.problems.append(PATTERN_PROGRAM)
        feed: tuple = (None, None, (), None)
        if heredoc is not None:
            if heredoc[0] == 'herestring':
                target = heredoc[1]
                feed = ('herestring', target.value if target else None, target.unread if target else (),
                        target.raw if target and target.value is None else None)
            else:
                body, expand = heredoc
                if expand:
                    self.assigning = assigning
                    sure, self.sure = self.sure, False
                    arg = self.expand_heredoc(body, st, dialect, depth, via, wrapped)
                    self.sure = sure
                    feed = ('heredoc', arg.value, arg.unread, body if arg.value is None else None)
                else:
                    feed = ('heredoc', body, (), None)
        elif any(op == '<' for op, _ in redirs):
            feed = ('file', None, (), None)
        elif stdin is not None:
            feed = stdin
        elif simple.stage > 0:
            feed = producer_text(line, simple.stage - 1)
        if not argv:
            inv = Inv(self.reading, dialect, None, Arg('', ''), [], redirs, cwd=st.cwd, stage=simple.stage,
                      pipeline=key, depth=depth, via=list(via), wrapped=list(wrapped), paren=simple.paren,
                      cwd_lost=st.cwd is None and st.lost, lost_names=frozenset(st.lost_names),
                      sourced=st.sourced, since=frozenset(st.since))
            for (name, arg), (_, _, word) in zip(assigns, simple.assigns):
                form = 'standalone'
                allexport = st.allexport and dialect == 'bash'
                exported = name.upper() in st.exported or st.environ(name)[0] or allexport
                inv.assigns.append((name, arg, 'standalone-exported' if exported else form))
                if dialect == 'bash' and word.parts and all(part.kind == 'arith' for part in word.parts):
                    st.integer(name)
                    continue
                st.set_shell(name, arg.value, dialect, exported=dialect == 'cmd' or allexport, literal=arg.literal,
                             origins=arg.origins)
            for name in nonliteral + simple.integers:
                inv.assigns.append((name, Arg('', None), 'nonliteral'))
                if name in simple.nonliteral:
                    st.set_shell(name, None, dialect)
            if simple.assigned:
                st.set_shell(simple.assigned, None, 'powershell')
            self.add(inv, line)
            return subs_end
        inner_st = st
        prefix = []
        if assigns:
            inner_st = st.copy()
            for name, arg in assigns:
                prefix.append((name, arg, 'prefix'))
                inner_st.set_shell(name, arg.value, dialect, exported=True, origins=arg.origins)
        ran = len(self.invs)
        self.invoke(argv, dialect, inner_st if assigns else st, depth, via, wrapped, line, key, simple, redirs,
                    prefix, feed, outer=st)
        if assigns and ran < len(self.invs) and self.invs[ran].wrapper in ('function', 'eval'):
            # what a function or `eval` does stays here; only the variables assigned before it are as they were
            given = {name: st.saved(name) for name in assigning}
            for name in set(inner_st.written) - assigning:
                st.written.setdefault(name, set()).update(inner_st.written[name])
                st.brought.setdefault(name, set()).update(inner_st.brought.get(name, ()))
            inner_st.written, inner_st.brought = st.written, st.brought
            st.become(inner_st)
            for name, saved in given.items():
                st.put_back(name, saved)
        for name in simple.nonliteral:
            st.set_shell(name, None, dialect)
        if simple.assigned:
            st.set_shell(simple.assigned, None, 'powershell')
        return subs_end

    def expand_heredoc(self, body: str, st: State, dialect: str, depth, via, wrapped) -> Arg:
        """An unquoted heredoc's body, expanded as the shell would expand it: its value None when a part cannot be
        read, and the parts it cannot resolve."""
        escaped = heredoc_as_double(body)
        lexer = lexers.BashLexer(escaped)
        parts: list[Part] = []
        lexer.i = 0
        lexer.text = escaped + '"'
        lexer.n = len(lexer.text)
        lexer.double(parts)
        subs: list = []
        word = Word(parts, body)
        arg = self.expand(word, st, 'bash', subs)
        for text, sub_dialect in subs:
            self.read(text, sub_dialect, st.copy(), depth + 1, via + ['$()'], wrapped)
        return arg

    def add(self, inv: Inv, line: list) -> None:
        inv.feeders = [i for i in line if i.stage < inv.stage]
        for earlier in line:
            if earlier.stage < inv.stage:
                earlier.later.append(inv)
        line.append(inv)
        self.invs.append(inv)

    # ---- one command

    def invoke(self, argv: list[Arg], dialect: str, st: State, depth: int, via: list[str], wrapped: list[str],
               line: list, key, simple, redirs, assigns, stdin, outer: State, *, stage: int | None = None,
               xargs: Inv | None = None, xargs_unreadable: bool = False, package: str | None = None,
               lead: str | None = None) -> None:
        if depth > MAX_DEPTH:
            self.problems.append('the command nests wrappers too deeply to be read')
            return
        program = argv[0]
        if dialect == 'powershell' and expression(simple, argv, via):
            return
        if dialect == 'bash' and program.fields_unknown and program.value == '' and len(argv) > 1 and \
                not (argv[1].value or '-').startswith('-'):
            # a variable that holds nothing, unquoted, in the program's place: bash drops the empty word and runs the
            # next one as the program
            self.invoke(argv[1:], dialect, st, depth, via, wrapped, line, key, simple, redirs, assigns, stdin, outer,
                        stage=stage, xargs=xargs, xargs_unreadable=xargs_unreadable, package=package,
                        lead=lead or word_shown(program))
            return
        if dialect == 'bash' and program.fields_unknown and program.value == '' and len(argv) > 1 and \
                argv[1].value is None:
            self.problems.append(f'the program {argv[1].raw} cannot be read')  # which the dropped word leaves first
        name = program_name(program.value, self.ctx.environ)
        inv = Inv(self.reading, dialect, name, program, argv[1:], list(redirs), list(assigns), cwd=st.cwd,
                  stage=simple.stage if stage is None else stage, pipeline=key, depth=depth, via=list(via),
                  wrapped=list(wrapped), paren=simple.paren, assigned=bool(simple.assigned), xargs=xargs,
                  xargs_unreadable=xargs_unreadable, package=package, drives=dict(st.drives),
                  cwd_lost=st.cwd is None and st.lost, lost_names=frozenset(st.lost_names), sure=self.sure,
                  sourced=st.sourced, since=frozenset(st.since))
        inv.env = {'GIT_DIR': st.lookup('GIT_DIR', dialect)[1], 'GIT_WORK_TREE': st.lookup('GIT_WORK_TREE', dialect)[1],
                   BRANCH: st.shell.get(BRANCH, '')}  # None where the repository or the branch is not known
        inv.exported = {name: st.env[name] for name in st.exported if name in st.env}
        kind, text, unread, partial = stdin if stdin else (None, None, (), None)
        inv.stdin = kind
        inv.stdin_text = text
        inv.stdin_unread = tuple(unread)
        inv.stdin_partial = partial
        inv.cmd_line = self.cmd_lines[-1] if self.cmd_lines else None
        inv.lead = lead or (word_shown(program) if program.fields_unknown else None)
        self.add(inv, line)
        if name is None:
            # a bash assignment read in PowerShell or cmd names no program those shells could run as written
            bash_assignment = dialect != 'bash' and ASSIGNED.match(program.raw)
            if program.value is None and not bash_assignment:
                self.problems.append(f'the program {program.raw} cannot be read')
            return
        args = argv[1:]
        # the shell runs it itself: a function, or a builtin with `command` or `builtin` before it (a wrapper that
        # runs a program, `nohup` or `xargs`, runs no function and no builtin of this shell)
        direct = via == self.ctxt[2]
        same = direct or via[-1:] in (['command'], ['builtin'])
        if dialect == 'bash' and same and program.value in lexers.EXIT_WORDS and lexers.exit_of(simple.words) is None:
            # an exit the parser did not see (its word held in a variable): the loops and the function it may leave
            # end in a state not known
            for frame in reversed(self.frames):
                if frame[0] == 'apart':
                    break
                frame[2] = True
                if not self.dry:
                    frame[1].append(state := outer.copy(share=True))
                    frame[3].append(state)
            return
        # bash looks a function up after quote removal (`'g'`, `\g`, `"$n"` call it)
        body = self.functions.get(program.value or '') if dialect == 'bash' and direct else None
        if body is not None:
            # a function the call defined: its body is read here, in the state of the call at this point; it ends
            # where its body ends or a `return` leaves it
            inv.wrapper = 'function'
            self.function_reads += 1
            if self.function_reads > MAX_FUNCTION_READS:
                if FUNCTION_CALLS not in self.problems:
                    self.problems.append(FUNCTION_CALLS)
                return
            if isinstance(body, lexers.Simple):  # `f() [[ ... ]]`, `f() (( ... ))`
                if lexers.FUNCTION_BODY not in self.problems:
                    self.problems.append(lexers.FUNCTION_BODY)
                return
            frame: list = ['function', [], False, []]
            self.frames.append(frame)
            callers, st.locals = st.locals, {}
            self.unplain += 1
            try:
                tree = body.items[0] if body.kind == 'group' and len(body.items) == 1 else body
                end = self.run_text(tree, st, ('bash', depth + 1, via + [name], wrapped, None, {}), None)
            except Ended:
                end = None
            finally:
                self.frames.pop()
                self.unplain -= 1
            ends = [each for each in [end, *frame[1]] if each is not None]
            for each in ends:
                each.leave_function(callers)
            st.become(self.joined(ends))
            return
        # state the command changes
        self.state_effects(inv, name, args, dialect, outer)
        nested_via = via + [name]
        if name in ('source', '.') and dialect == 'bash' and args and (args[0].piped or args[0].value in STDIN_FILES):
            self.problems.append(PIPED_SCRIPT)
            return
        # wrappers
        if dialect == 'powershell' and name in ('&', '.'):
            inv.wrapper = name
            if args:
                self.invoke(args, dialect, st, depth + 1, nested_via, wrapped, line, key, simple, [], [], None,
                            outer, stage=inv.stage, lead=inv.lead)
            return
        if name in PREFIXES or name == '!':
            self.prefix(inv, name, args, dialect, st, depth, nested_via, wrapped, line, key, simple, outer)
            return
        if name == 'env':
            self.env_wrapper(inv, args, dialect, st, depth, nested_via, wrapped, line, key, simple, outer)
            return
        if name in POSIX_SHELLS:
            self.posix_shell(inv, args, dialect, st, depth, nested_via, wrapped, text, kind)
            return
        if name in PS_SHELLS:
            self.ps_shell(inv, args, dialect, st, depth, nested_via, wrapped, text, kind)
            return
        if name == 'cmd':
            for k, arg in enumerate(args):
                flag = (arg.value or '').lower()
                if flag in ('/c', '/k', '//c', '//k', '/r') or re.match(r'^//?[ck]\S', flag):
                    rest = args[k + 1:]
                    head = ''
                    if len(flag) > 3 and flag[:3] in ('//c', '//k'):
                        head = arg.value[3:]
                    elif len(flag) > 2 and flag[:2] in ('/c', '/k') and flag[2] != '/':
                        head = arg.value[2:]
                    body = ' '.join(([head] if head else []) + [self.native(a, dialect) for a in rest])
                    inv.wrapper = 'cmd'
                    self.body(inv, body, 'cmd', st, depth, nested_via, wrapped, rest)
                    return
            if kind in LITERAL_FEEDS and text is not None:
                self.read(text, 'cmd', st.copy(), depth + 1, nested_via, wrapped, one_parse=False)
            elif kind in LITERAL_FEEDS or kind in ('file', 'pipe') and not stdin_never_runs(inv):
                self.problems.append('a script fed to cmd on stdin cannot be read')
            return
        if name == 'trap' and dialect == 'bash':
            operands = [a for a in args if a.value not in ('--', '-p', '-l', '-lp', '-pl')]
            if operands and operands[0].value != '-':
                inv.wrapper = 'trap'
                held = (inv, operands[0].text(), depth, nested_via, wrapped, operands[:1])
                self.traps.append(held)
                if not all(a.value in ('EXIT', '0') for a in operands[1:]):  # a signal, `ERR` or `DEBUG` comes any time
                    self.body(*held[:2], 'bash', st, *held[2:])
            return
        if name == 'eval':
            inv.wrapper = 'eval'
            self.body(inv, ' '.join(a.text() for a in args), 'bash', st, depth, nested_via, wrapped, args, same)
            return
        if name in ('iex', 'invoke-expression'):
            inv.wrapper = name
            parts = [a for a in args if not (a.value or '').lower().startswith('-command')]
            self.body(inv, ' '.join(a.text() for a in parts), 'powershell', st, depth, nested_via, wrapped, parts, same)
            return
        if name in ('start-process', 'saps') or (name == 'start' and dialect == 'powershell'):
            self.start_process(inv, args, st, depth, nested_via, wrapped)
            return
        if name == 'start' and dialect in ('cmd', 'bash'):
            rest = [a for a in args if not (a.value or '').startswith('/')]
            if rest and rest[0].quoted and len(rest) > 1:
                rest = rest[1:]
            if rest:
                inv.wrapper = 'start'
                self.body(inv, ' '.join(a.text() for a in rest), 'cmd', st, depth, nested_via, wrapped, rest)
            return
        if name == 'wsl':
            k = 0
            while k < len(args) and (args[k].value or '').startswith('-'):
                flag = args[k].value
                if flag in ('-e', '--exec', '--'):
                    k += 1
                    break
                k += 2 if flag in ('-d', '--distribution', '-u', '--user', '--cd') else 1
            rest = args[k:]
            if rest:
                inv.wrapper = 'wsl'
                # each argument keeps its word, an empty one included; a word holding a variable keeps its text, so
                # the shell the line reaches expands it
                text = ' '.join(quote_for(a.value) if a.value is not None and a.literal else a.raw for a in rest)
                self.body(inv, text, 'bash', st, depth, nested_via, wrapped, rest)
            return
        if name == 'find':
            for k, arg in enumerate(args):
                if arg.value in ('-exec', '-execdir', '-ok', '-okdir'):
                    end = k + 1
                    while end < len(args) and args[end].value not in (';', '+', '\\;'):
                        end += 1
                    inner = args[k + 1:end]
                    if inner:
                        inv.wrapper = 'find'
                        self.invoke(inner, dialect, st, depth + 1, nested_via, wrapped, line, key, simple, [], [],
                                    None, outer, stage=inv.stage, lead=inv.lead)
            return
        runner = self.package_runner(name, args)
        if runner is not None:
            spec, rest, is_uv_run = runner
            inv.wrapper = 'package'
            if is_uv_run == 'call':
                # `npx -c '<command line>'` runs the line in a shell
                self.body(inv, rest[0].text() if rest[0].value is not None else rest[0].raw, 'bash', st, depth,
                          nested_via, wrapped, rest)
                return
            inv.package = None if is_uv_run else spec
            if is_uv_run:
                lead = handed(inv, args, rest)
                if rest and rest[0].value == '-':
                    # `uv run -` runs a Python script read from stdin
                    rest = [Arg(rest[0].raw, 'python')] + rest
                if rest:
                    self.invoke(rest, dialect, st, depth + 1, nested_via, wrapped, line, key, simple, [], [], None,
                                outer, stage=inv.stage, lead=lead)
                return
            if spec is not None:
                bin_name = package_bin(spec)
                self.invoke([Arg(spec, bin_name)] + rest, dialect, st, depth + 1, nested_via, wrapped, line, key,
                            simple, [], [], None, outer, stage=inv.stage, package=spec, lead=handed(inv, args, rest))
            return
        if name == 'git':
            self.git_runs(inv, args, dialect, st, depth, via, wrapped, line, key, simple)
            self.git_alias(inv, args, dialect, st, depth, nested_via, wrapped, line, key, simple, outer)
            return

    def native(self, arg: Arg, dialect: str) -> str:
        """An argument as Git Bash hands it to a native program, when read in the bash dialect."""
        text = arg.text()
        if dialect != 'bash':
            return text
        return msys_convert(text, self.ctx)

    def body(self, inv: Inv, text: str, dialect: str, st: State, depth, via, wrapped, args: list[Arg],
             shared: bool = False) -> None:
        quoted = [a.raw for a in args if a.quoted] or [text]
        if any(a.value is None for a in args):
            self.problems.append(f'the text {inv.name} runs cannot be read')
        # the commands the text runs read the wrapper's own stdin
        feed = (inv.stdin, inv.stdin_text, inv.stdin_unread, inv.stdin_partial) if inv.stdin is not None else None
        # only `eval` and `Invoke-Expression` the shell runs itself run their text in the same shell; the others start
        # another process (or, for `trap`, run it at the end), so what the text changes stays there
        shared = shared and dialect == inv.dialect
        self.share_functions = shared
        self.read(text, dialect, st if shared else st.copy(), depth + 1, via, wrapped + quoted, stdin=feed)
        self.share_functions = False

    def prefix(self, inv, name, args, dialect, st, depth, via, wrapped, line, key, simple, outer) -> None:
        value_opts, operands = PREFIXES.get(name, (set(), 0))
        k = 0
        xargs_unreadable = False
        strict = name in WRAPPER_OPTIONS
        lookup = False  # `command -v` and `command -V` print how a name resolves and run nothing
        if strict:
            k, unknown = wrapper_options(name, args)
            if unknown is not None:
                inv.wrapper = name
                self.problems.append(UNKNOWN_OPTION.format(unknown, name))
                return
            xargs_unreadable = name == 'xargs' and any(
                re.match(r'^-[0oprtx]*a|^--arg-file', a.value or '') for a in args[:k])
        while not strict and k < len(args):
            v = args[k].value or ''
            if v == '--':
                k += 1
                break
            if v.startswith('-') and len(v) > 1:
                if name == 'xargs' and (v in ('-a', '--arg-file') or v.startswith(('--arg-file=', '-a'))):
                    xargs_unreadable = True
                if name == 'exec' and v.startswith('-') and 'c' in v[1:] and not v.startswith('--'):
                    inv.wrapper = 'exec-c'
                if name == 'command' and not v.startswith('--') and set(v[1:]) & {'v', 'V'}:
                    lookup = True
                k += 2 if v in value_opts else 1
                continue
            if operands:
                operands -= 1
                k += 1
                continue
            break
        rest = args[k:]
        inv.wrapper = inv.wrapper or name
        if lookup:
            return
        if name in ('sudo', 'doas') and rest and any(re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', a.value or '')
                                                      for a in rest[:1]):
            # `sudo NAME=VALUE command` sets the variable for the command, as `env` does
            self.env_wrapper(inv, rest, dialect, st, depth, via, wrapped, line, key, simple, outer)
            inv.wrapper = name
            return
        if not rest:
            return
        fed = xargs_unreadable or inv.stdin not in (None, 'pipe') and not inv.feeders
        if name == 'xargs' and (fed or inv.feeders or inv.stage > 0):
            # `-a f`, `< f` and `<<< text` feed it what the rules do not read; with none and no earlier stage, it adds
            # nothing a rule could read, so its command is judged as written
            self.invoke(rest, dialect, st, depth + 1, via, wrapped, line, key, simple, [], [], None, outer,
                        stage=inv.stage, xargs=inv,
                        xargs_unreadable=fed or inv.stdin == 'file', lead=handed(inv, args, rest))
            return
        self.invoke(rest, dialect, st, depth + 1, via, wrapped, line, key, simple, [], [], None, outer,
                    stage=inv.stage, lead=handed(inv, args, rest))

    def env_wrapper(self, inv, args, dialect, st, depth, via, wrapped, line, key, simple, outer) -> None:
        inner = st.copy()
        k = 0
        assigns = []
        while k < len(args):
            v = args[k].value
            if v is None and not args[k].fields_unknown and ASSIGNED.match(joined_text(args[k].origins)):
                v = joined_text(args[k].origins)  # one word, whose name is written and whose value is not known
            if v is None:
                break
            if v == '--':
                k += 1
                break
            if v in ('-u', '--unset'):
                name = args[k + 1].value if k + 1 < len(args) else None
                inv.assigns.append((name or '', Arg(name or '', None), 'unset'))
                k += 2
                continue
            if v.startswith('--unset='):
                inv.assigns.append((v[8:], Arg(v[8:], None), 'unset'))
                k += 1
                continue
            if v in ('-C', '--chdir') or v.startswith('--chdir=') or (v.startswith('-C') and len(v) > 2):
                # the folder the command runs in
                if v in ('-C', '--chdir'):
                    target = args[k + 1].value if k + 1 < len(args) else None
                    k += 2
                else:
                    target = v.split('=', 1)[1] if v.startswith('--chdir=') else v[2:]
                    k += 1
                folder = self.ctx.folder_of(target, inner.cwd, self.reading, dialect, inner.drives) if target else None
                inner.move(folder)
                continue
            if v in ('-S', '--split-string'):
                text = args[k + 1].text() if k + 1 < len(args) else ''
                inv.wrapper = 'env'
                self.body(inv, text + ' ' + ' '.join(a.text() for a in args[k + 2:]), 'bash', inner, depth, via,
                          wrapped, args[k + 1:])
                return
            if v == '-' or (v.startswith('-') and len(v) > 1):
                inv.assigns.append(('', Arg(v, v), 'env-clear'))
                k += 1
                continue
            m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)=(.*)$', v, re.DOTALL)
            if m:
                value = None if HOLE in m.group(2) else m.group(2)
                origins = after_prefix(args[k], m.start(2))
                assigns.append((m.group(1), Arg(args[k].raw, value, args[k].var_led, args[k].quoted,
                                                origins=origins), 'env-prefix'))
                inner.set_shell(m.group(1), value, dialect, exported=True, origins=origins)
                k += 1
                continue
            break
        inv.assigns.extend(assigns)
        inv.wrapper = 'env'
        rest = args[k:]
        if rest:
            self.invoke(rest, dialect, inner, depth + 1, via, wrapped, line, key, simple, [], assigns, None, outer,
                        stage=inv.stage, lead=handed(inv, args, rest))

    def posix_shell(self, inv, args, dialect, st, depth, via, wrapped, text, kind) -> None:
        script_given = False
        values = [a.value for a in args]
        # a short-option word ending in `o` or `O` (`-o`, `-euo`, `+O`) takes the next word as its value
        takes = [k for k, v in enumerate(values) if v is not None and re.fullmatch(r'[-+][A-Za-z]*[oO]', v)
                 and 'c' not in v]
        if any(k + 1 < len(values) and values[k + 1] in (None, 'cdable_vars') for k in takes):
            st = st.copy()
            st.cdable = True  # `bash -O cdable_vars`, or a shell option that cannot be read
        options = st.lookup('BASHOPTS', 'bash')[1]
        if options and 'expand_aliases' in options or any(values[k + 1:k + 2] == ['expand_aliases'] for k in takes):
            self.problems.append(ALIASES)
        if options is None or 'lastpipe' in options or any(
                k + 1 < len(values) and values[k + 1] in (None, 'lastpipe') for k in takes):
            st = st.copy()
            st.lastpipe = True  # `bash -O lastpipe`, or `BASHOPTS` naming it or not read
        skip = {k + 1 for k in takes}
        for k, arg in enumerate(args):
            if k in skip:
                continue  # the value of `-O`/`-o`, not a script operand
            v = arg.value or ''
            if re.fullmatch(r'[-+][A-Za-z]*', v) and 'c' in v and ('o' in v or 'O' in v):
                # `-oc pipefail 'script'`: which word is the script is not read
                self.problems.append('a shell option word bundles -c with an option that takes a value')
                return
            if re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', v):
                # bash reads its options after `-c` too (`bash -c -e '...'`): the text is the first operand
                j = k + 1
                while j < len(args):
                    w = args[j].value
                    if w == '--':
                        j += 1
                        break
                    if w is not None and re.fullmatch(r'[-+][A-Za-z]*[oO]', w):
                        j += 2
                        continue
                    if w is not None and re.fullmatch(r'[-+][A-Za-z]+', w):
                        j += 1
                        continue
                    break
                body = args[j] if j < len(args) else None
                if body is None:
                    return
                inv.wrapper = 'shell-c'
                self.body(inv, body.text() if body.value is not None else body.raw, 'bash', st, depth, via,
                          wrapped, [body])
                if body.value is None:
                    self.problems.append('the text a shell runs cannot be read')
                return
            if v in ('-s',) or v == '-':
                break
            if v.startswith('-') or v.startswith('+'):
                continue
            script_given = True
            if arg.piped:
                self.problems.append(PIPED_SCRIPT)
            break
        if script_given:
            return
        if kind in ('heredoc', 'herestring', 'literal'):
            if text is None:
                self.problems.append('the script fed to the shell cannot be read')
                return
            inv.wrapper = 'shell-stdin'
            self.read(text, 'bash', st.copy(), depth + 1, via, wrapped + [text])
        elif kind in ('file', 'pipe') and not stdin_never_runs(inv):
            self.problems.append('the script fed to the shell on stdin cannot be read')

    def ps_shell(self, inv, args, dialect, st, depth, via, wrapped, text, kind) -> None:
        k = 0
        while k < len(args):
            arg = args[k]
            v = arg.value or ''
            low = v.lower()
            if low.startswith(('-', '/')) and len(low) > 1:
                flag = low[1:]
                if len(flag) >= 1 and ('encodedcommand'.startswith(flag) and len(flag) >= 1 and flag[0] == 'e'
                                       and (len(flag) >= 2 or flag == 'e')) or flag in ('ec', 'enc'):
                    if flag not in ('ex', 'exe', 'exec', 'execu', 'execut', 'executi', 'executio', 'execution',
                                    'executionp', 'executionpo', 'executionpol', 'executionpoli', 'executionpolic',
                                    'executionpolicy'):
                        self.problems.append('an encoded PowerShell command cannot be read')
                        inv.wrapper = 'encoded'
                        return
                if 'command'.startswith(flag) and flag:
                    rest = args[k + 1:]
                    if len(rest) == 1 and rest[0].value == '-':
                        break
                    body = ' '.join(self.native(a, dialect) for a in rest)
                    inv.wrapper = 'pwsh-command'
                    self.body(inv, body, 'powershell', st, depth, via, wrapped, rest)
                    return
                if 'file'.startswith(flag) and flag:
                    if k + 1 < len(args) and args[k + 1].value == '-':
                        break  # `-File -` runs the script on stdin, as `-Command -` does
                    return
                if flag in ('executionpolicy', 'ex', 'ep', 'workingdirectory', 'wd', 'configurationname',
                            'outputformat', 'of', 'inputformat', 'if', 'windowstyle', 'w', 'settingsfile',
                            'custompipename', 'version', 'v'):
                    k += 2
                    continue
                k += 1
                continue
            if v == '-':
                break  # a positional `-` runs the script on stdin
            # a positional: pwsh reads a script file, powershell a command
            if inv.name == 'pwsh' and low.endswith('.ps1'):
                return
            rest = args[k:]
            inv.wrapper = 'pwsh-command'
            self.body(inv, ' '.join(a.text() for a in rest), 'powershell', st, depth, via, wrapped, rest)
            return
        if kind in ('heredoc', 'herestring', 'literal'):
            if text is None:
                self.problems.append('the script fed to PowerShell cannot be read')
                return
            self.read(text, 'powershell', st.copy(), depth + 1, via, wrapped + [text], one_parse=False)
        elif kind in ('file', 'pipe') and not stdin_never_runs(inv):
            self.problems.append('the script fed to PowerShell on stdin cannot be read')

    def start_process(self, inv, args, st, depth, via, wrapped) -> None:
        file_path = None
        arg_list: list[Arg] = []
        positional = []
        k = 0
        while k < len(args):
            v = (args[k].value or '')
            low = v.lower()
            if low.startswith('-') and len(low) > 1 and not args[k].quoted:
                flag = low[1:]
                if 'usenewenvironment'.startswith(flag) and len(flag) >= 2:
                    inv.assigns.append(('', Arg(v, v), 'env-clear'))
                    k += 1
                    continue
                if 'filepath'.startswith(flag) or flag == 'fp':
                    file_path = args[k + 1] if k + 1 < len(args) else None
                    k += 2
                    continue
                if 'argumentlist'.startswith(flag) or flag == 'args':
                    k += 1
                    while k < len(args) and not ((args[k].value or '').startswith('-') and not args[k].quoted):
                        arg_list.append(args[k])
                        k += 1
                    continue
                if flag in ('wait', 'nonewwindow', 'passthru', 'nnw') or flag.startswith(('wai', 'non', 'pas')):
                    k += 1
                    continue
                k += 2
                continue
            positional.append(args[k])
            k += 1
        if file_path is None and positional:
            file_path = positional.pop(0)
        if not arg_list and positional:
            arg_list = positional
        if file_path is None:
            return
        words = [file_path.text()] + [a.text().replace(',', ' ') for a in arg_list]
        inv.wrapper = 'start-process'
        self.body(inv, ' '.join(words), 'powershell', st, depth, via, wrapped, [file_path] + arg_list)

    def package_runner(self, name: str, args: list[Arg]):
        """(package spec or None, the arguments after it, whether it runs a command rather than a package)."""
        values = [a.value or '' for a in args]
        sub = values[0] if values else ''
        start = None
        is_uv_run = False
        if name in PACKAGE_RUNNERS:
            start = 0
        elif name == 'bun' and sub == 'x':
            start = 1
        elif name == 'uv' and sub == 'run':
            start, is_uv_run = 1, True
        elif name == 'uv' and sub == 'tool' and len(values) > 1 and values[1] == 'run':
            start = 2
        elif name == 'pipx' and sub == 'run' or name == 'npm' and sub in ('exec', 'x') or name in ('pnpm', 'yarn') and sub == 'dlx':
            start = 1
        elif name == 'deno' and sub == 'run':
            for k, v in enumerate(values[1:], 1):
                if v.startswith('npm:'):
                    return v[4:], args[k + 1:], False
            return None
        if start is None:
            return None
        npm = name in ('npx', 'pnpx', 'npm', 'pnpm', 'yarn')
        value_opts = RUNNER_VALUES | (NPM_VALUES if npm else UV_VALUES)
        k = start
        package_opt = None
        while k < len(args):
            v = values[k]
            if v == '--':
                k += 1
                break
            if is_uv_run and v in ('--script', '--gui-script'):
                k += 1  # uv run's own flags: the script follows them
                continue
            if v.startswith('-') and len(v) > 1:
                if v in ('-p', '--package', '--from', '--spec') and k + 1 < len(values):
                    package_opt = values[k + 1]
                if v.startswith(('--package=', '--from=', '--spec=')):
                    package_opt = v.split('=', 1)[1]
                if npm and v in ('-c', '--call') and k + 1 < len(values):
                    return package_opt, [args[k + 1]], 'call'
                k += 2 if v in value_opts else 1
                continue
            break
        if is_uv_run:
            return None, args[k:], True
        if k >= len(args):
            return package_opt, [], False
        spec = values[k] if args[k].value is not None else None
        if package_opt and spec is not None:
            return package_opt, args[k:], False
        return spec, args[k + 1:], False

    def git_runs(self, inv, args, dialect, st, depth, via, wrapped, line, key, simple) -> None:
        """The command a git subcommand takes from its own arguments (`gitread.RUNS_COMMAND`: `submodule foreach`,
        `rebase -x`, `bisect run`, `difftool -x`, `filter-branch`'s filters, `grep -O`), read and judged as a call of
        its own in this dialect: one word as a command line, several as the program and its arguments. What it runs
        sits in a loop when git repeats it, and is marked when it runs in other repositories."""
        from . import gitread
        parsed = gitread.global_options([a.value for a in args])
        if parsed is None or parsed.sub is None:
            return
        rest = args[parsed.index + 1:]
        answer = gitread.run_commands(parsed.sub, [a.value for a in rest], [a.raw for a in rest])
        if answer is None:
            return
        found, unreadable = answer
        if unreadable:
            self.problems.append(f'a word of git {parsed.sub} that may name the command it runs cannot be read')
        runner = gitread.RUNS_COMMAND[parsed.sub]
        mark = via + [gitread.ELSEWHERE if runner.elsewhere else f'git {parsed.sub}']
        first = len(self.invs)
        # git runs the command in the repository `-C` names; in no known folder when `-C`'s value cannot be read
        inner = st.copy()
        if parsed.dir_unknown:
            inner.move(None)
        elif parsed.dir_value is not None:
            inner.move(gitread.repo_folder(st.cwd, git_dir_value(parsed.dir_value, dialect, self.ctx)))
        sure, self.sure = self.sure, False  # git runs it only when its own work gets that far
        for index, cut in found:
            words = rest[index:] if cut < 0 else [rest[index]]
            if getattr(runner, 'program', None):
                words = [lit(runner.program)] + words
            if len(words) > 1:
                self.invoke(words, dialect, inner.copy(), depth + 1, mark, wrapped, line, key, simple, [], [], None,
                            inner.copy(), stage=inv.stage, lead=inv.lead)
                continue
            word = words[0]
            if word.value is None:
                self.problems.append(f'the command git {parsed.sub} runs cannot be read')
                continue
            text = word.value[max(cut, 0):]
            self.read(text, dialect, inner.copy(), depth + 1, mark, wrapped + [text])
        self.sure = sure
        if runner.loop:
            for made in self.invs[first:]:
                if made.loop is None:
                    made.loop = (id(inv), 'git')

    def git_alias(self, inv, args, dialect, st, depth, via, wrapped, line, key, simple, outer) -> None:
        from . import gitread
        parsed = gitread.global_options([a.value for a in args])
        if parsed is None or parsed.sub is None or parsed.sub in gitread.BUILTINS:
            return
        if parsed.dir_unknown:
            self.problems.append(f'the folder git runs in cannot be read, so what the git alias {parsed.sub} runs '
                                 'cannot be read')
            return
        folder = gitread.repo_folder(st.cwd, git_dir_value(parsed.dir_value, dialect, self.ctx))
        expansion = self.ctx.git_alias(folder, parsed.sub, parsed.configs)
        if gitread.unread(expansion):
            self.problems.append(f'what the git alias {parsed.sub} runs cannot be read')
            return
        if expansion is None:
            return
        inv.git_alias = True
        rest = args[parsed.index + 1:]
        if expansion.startswith('!'):
            # git runs a shell alias from the top of the repository it runs in (`-C`'s folder included)
            inner = st.copy()
            top = self.ctx.repo_top(folder) if folder and os.path.isdir(folder) else None
            inner.move(top or folder)
            text = expansion[1:] + ' ' + ' '.join(quote_for(a.text()) for a in rest)
            self.read(text, 'bash', inner, depth + 1, via + ['git-alias'], wrapped + [expansion])
            return
        words = [lit(w) for w in split_words(expansion)]
        new = [inv.program] + args[:parsed.index] + words + rest
        self.invoke(new, dialect, st, depth + 1, via + ['git-alias'], wrapped, line, key, simple, [], [], None,
                    outer, stage=inv.stage, lead=inv.lead)

    # ---- the state a command changes

    def state_effects(self, inv: Inv, name: str, args: list[Arg], dialect: str, st: State) -> None:
        values = [a.value for a in args]
        if name == 'git' and gitread.moves_branch(values):  # known after it only as this command, word for word
            st.set_shell(BRANCH, None if None in values else f'{st.cwd}|{values}', 'bash')
        if name in CD_NAMES:
            operands = cd_operands(args, dialect)
            if name in ('pushd', 'push-location'):
                st.stack.append(st.cwd)
            if not operands:
                if dialect == 'cmd':
                    return
                target = st.lookup('USERPROFILE' if dialect == 'powershell' else 'HOME', dialect)[1]
                st.move(target)
                return
            operand = operands[0]
            if operand.value is None or len(operands) > 1:
                # more than one operand fails and stays put in bash and PowerShell: where it is, is not known
                st.move(None)
                st.lost = bool(lost_in(operand, st.lost_names))  # a folder held in a variable a branch set
                return
            if operand.value == '' and dialect != 'cmd':
                # an empty operand: bash's `cd ""` and Windows PowerShell 5.1 stay where they are (measured). Bash's
                # unquoted `cd $X` and PowerShell 7 go to the home (measured), which is not judged yet
                return
            if operand.value == '-' and dialect == 'bash':
                st.move(st.oldcwd)
                return
            if dialect == 'bash' and not re.match(r'^(?:/|\.{1,2}(?:/|$)|~|[A-Za-z]:)', operand.value) and (
                    st.cdable or any(st.lookup(name, 'bash')[0] and st.lookup(name, 'bash')[1] != ''
                                     for name in ('CDPATH', 'BASHOPTS'))):
                # CDPATH or cdable_vars may take a relative `cd` elsewhere; one set to a value that cannot be read
                # might
                st.move(None)
                return
            if st.cwd is None and st.places:
                places = set()
                for place in st.places:
                    folder = self.ctx.folder_of(operand.value, place, self.reading, dialect, st.drives,
                                                cmdlet=is_cmdlet(name) and dialect == 'powershell')
                    places |= {folder} if folder is None or os.path.isdir(folder) else {folder, place}
                st.move(places.pop() if len(places) == 1 else None)
                if places:
                    st.lost, st.places = True, frozenset(places) if None not in places else frozenset()
                return
            folder = self.ctx.folder_of(operand.value, st.cwd, self.reading, dialect, st.drives,
                                        cmdlet=is_cmdlet(name) and dialect == 'powershell')
            if folder is not None and not os.path.isdir(folder):
                if dialect == 'cmd':
                    return  # cmd's `cd` into a folder that is not there fails and stays put (measured)
                # a folder that is not there: the `cd` fails; what follows `&&` never runs, so it is judged in that
                # folder, and after the chain where the call is, is not known
                st.move(folder, failing=True)
                return
            st.move(folder)
            return
        if name in ('popd', 'pop-location'):
            st.move(st.stack.pop() if st.stack else st.cwd)
            return
        if name == 'shopt' and dialect == 'bash':
            if 'cdable_vars' in values:
                st.cdable = '-s' in values or st.cdable and '-u' not in values
            if 'expand_aliases' in values and '-s' in values:
                self.problems.append(ALIASES)
            if 'lastpipe' in values:
                st.lastpipe = '-s' in values or st.lastpipe and '-u' not in values
            return
        if name in ('source', '.') and dialect == 'bash' and args:
            if not ACTIVATE.search(args[0].value or ''):  # which sets `PATH`, `VIRTUAL_ENV` and the prompt
                st.unread()
                st.sourced, st.since = args[0].raw, set()
                stood = st.standing()
                st.move(None)  # the file may hold a `cd`, so nor is the folder, which a publish needs
                st.lost, st.places = True, stood
            return
        if name == 'mkdir' and dialect == 'bash' and args:  # `mkdir -p x && cd "$_"`
            st.set_shell('_', args[-1].value, 'bash', origins=args[-1].origins)
            return
        if name in LITERAL_DECLARERS and dialect == 'bash':
            if name == 'local' and not any(frame[0] == 'function' for frame in self.frames):
                return  # outside a function `local` fails and changes nothing
            flags = ''.join(v for v in values if v and re.fullmatch(r'-[A-Za-z]+', v))
            cased = name != 'export' and any(flag in flags for flag in 'luc')
            own = name in ('local', 'declare', 'typeset') and 'g' not in flags and any(
                frame[0] == 'function' for frame in self.frames)
            # a word an expansion may split is read whole and as its words: `$X` may hold `a PATH=<folder>`
            for arg in [each for a in args for each in ([a, *arg_words(a)] if a.fields_unknown else [a])]:
                v = arg.value if arg.value is not None else joined_text(arg.origins)
                if v.startswith(('-', '+')):
                    continue
                m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)(?:\[([^\]]*)\])?(\+?=)?(.*)$', v, re.DOTALL)
                if not m or arg.value is None and not m.group(3):
                    if arg.value is None:
                        st.unread()  # the name itself is not known
                    continue
                var = m.group(1)
                if own and var not in st.locals:
                    st.locals[var] = (st.saved(var), True)
                    if not m.group(3):
                        st.forget(var)
                        if cased:
                            st.fixed.add(var)
                        continue
                if 'n' in flags and name in ('local', 'declare', 'typeset'):
                    # a reference: what is assigned to it goes to the variable it names
                    for each in (var, m.group(4)):
                        if NAME_RE.fullmatch(each):
                            st.set_shell(each, None, 'bash')
                    continue
                exported = name == 'export' or any((a.value or '').startswith('-') and 'x' in (a.value or '')
                                                   for a in args)
                if m.group(2) not in (None, '0'):
                    st.set_shell(var, None, 'bash')  # another element of an array: `$NAME` is no longer known
                elif m.group(3):
                    value = None if HOLE in m.group(4) else m.group(4)
                    held = Arg(arg.raw, value, arg.var_led, arg.quoted, unread=arg.unread,
                               origins=after_prefix(arg, m.start(4)))
                    if m.group(3) == '+=':
                        held = self.appended(var, held, st, 'bash')
                    inv.assigns.append((var, held, name))
                    st.set_shell(var, held.value, 'bash', exported=exported, origins=held.origins,
                                 literal=arg.literal and m.group(3) == '=')
                elif exported:
                    st.exported.add(var.upper())
                    found, value = st.lookup(var, 'bash')
                    if var in st.shell:
                        st.env[var.upper()] = st.shell[var]
                        st.origins['env', var.upper()] = st.origins.get(('shell', var), ())
                        inv.assigns.append((var, Arg(arg.raw, value, origins=st.origin(var, 'bash')), name))
                if cased:
                    st.fixed.add(var)
                    if var in st.shell:
                        st.set_shell(var, None, 'bash')
                elif not own and (name == 'readonly' or 'r' in flags and name != 'export'):
                    st.fixed.add(var)
            return
        if name == 'set' and dialect == 'bash':
            # `set -a` or `set -o allexport` exports every later assignment; `set +a` or `set +o allexport` stops it
            for k, v in enumerate(values):
                if v is None or v == '--' or not v.startswith(('-', '+')) or v in ('-', '+'):
                    break
                if v in ('-o', '+o'):
                    if k + 1 < len(values) and values[k + 1] == 'allexport':
                        st.allexport = v == '-o'
                    continue
                if 'a' in v[1:] and v[1] != '-':
                    st.allexport = v[0] == '-'
            return
        if name == 'set' and dialect == 'cmd':
            return
        if name in NONLITERAL_ASSIGNERS and dialect == 'bash':
            for own_name in {'read': ('REPLY',), 'mapfile': ('MAPFILE',), 'readarray': ('MAPFILE',),
                             'getopts': ('OPTARG', 'OPTIND')}.get(name, ()):
                st.set_shell(own_name, None, 'bash')
            for k, arg in enumerate(args):
                v = arg.value or ''
                before = (values[k - 1] or '') if k else ''
                valued = before[:1] == '-' and before[1:] and before[-1] in VALUED.get(name, '')
                if arg.value is None and not valued and (name != 'getopts' or k == 1):
                    st.unread()  # the name it sets is not known
                    continue
                if v.startswith('-'):
                    continue
                if name == 'let':
                    for var in re.findall(r'([A-Za-z_][A-Za-z0-9_]*)\s*[-+*/%]?=', v):
                        inv.assigns.append((var, Arg(v, None), 'nonliteral'))
                        st.set_shell(var, None, 'bash')
                    continue
                if NAME_RE.fullmatch(v):
                    inv.assigns.append((v, Arg(v, None), 'nonliteral'))
                    st.set_shell(v, None, 'bash')
            return
        if name == 'printf' and dialect == 'bash':
            if args and args[0].raw.startswith('-v') and args[0].raw != '-v':  # `-vNAME`
                named = values[0][2:] if values[0] else None
                args = [Arg('-v', '-v'), Arg(args[0].raw[2:], named), *args[1:]]
                values = ['-v', named, *values[1:]]
            for k, v in enumerate(values):
                if v == '-v' and k + 1 < len(values) and values[k + 1] is None:
                    st.unread()
                if v == '-v' and k + 1 < len(values) and values[k + 1]:
                    rest = args[k + 2:]
                    known = rest and all(arg.value is not None for arg in rest)
                    value = literal_output(inv, [arg.value for arg in rest]) if known else None
                    origins = traced(value, ()) if known else either(*(traced(a.value, a.origins) for a in rest))
                    inv.assigns.append((values[k + 1], Arg(v, value, origins=origins), name))
                    st.set_shell(values[k + 1], value, 'bash', origins=origins)
            return
        if name == 'unset' and dialect == 'bash':
            for v in values:
                m = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)(\[.*\])?', v or '')
                if v is None and '-f' not in values:
                    st.unread()
                if '-f' in values or not m:
                    continue
                if m.group(2):
                    st.set_shell(m.group(1), None, 'bash')
                else:
                    st.forget(m.group(1))
            return
        if name in ('set-variable', 'new-variable', 'sv', 'nv') and dialect == 'powershell':
            for k, v in enumerate(values):
                if v and not v.startswith('-'):
                    st.ps[v.lower()] = None
                    inv.assigns.append((v, Arg(v, None), 'nonliteral'))
                    break
            return
        if name in ('new-psdrive', 'ndr', 'mount') and dialect == 'powershell':
            drive_name = root = None
            positional = []
            k = 0
            while k < len(args):
                v = (args[k].value or '')
                low = v.lower()
                if low in ('-name', '-n'):
                    drive_name = args[k + 1].value if k + 1 < len(args) else None
                    k += 2
                    continue
                if low in ('-root', '-r'):
                    root = args[k + 1].value if k + 1 < len(args) else None
                    k += 2
                    continue
                if low.startswith('-'):
                    k += 2 if low in ('-psprovider', '-scope', '-description', '-credential') else 1
                    continue
                positional.append(args[k].value)
                k += 1
            if drive_name is None and positional:
                drive_name = positional.pop(0)
            if root is None and len(positional) >= 2:
                root = positional[1]
            if drive_name and root:
                st.drives[drive_name] = root
            return


NAME_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
BRACE = re.compile(r'\{[^{}\s]*,[^{}\s]*\}|\{[^{}\s.]+\.\.[^{}\s.]+\}')  # bash's brace expansion, unquoted


ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', "'": "'", '"': '"', 'a': '\a', '0': '\0', 'e': '\x1b'}


def unescape(text: str) -> str:
    return re.sub(r'\\(.)', lambda m: ESCAPES.get(m.group(1), '\\' + m.group(1)), text)


def judged_pattern(ctx) -> re.Pattern:
    """A word that names a program the rules judge by its name, with or without `.exe` (a word that ends a path is
    a path's part, not read)."""
    names = sorted(JUDGED_BY_NAME | MODEL_CLIENTS | set(getattr(ctx, 'clients', ()) or ()), key=len, reverse=True)
    alternatives = '|'.join(re.escape(name) for name in names if name)
    return re.compile(r'(?<![\w.$%!:`/\\-])(?:git-credential-[\w.-]+|claude-[\w.]+|opencode-[\w.]+|'
                      rf'{alternatives})(?:\.exe)?(?=$|[\s\'"`;&|(){{}}<>,])', re.IGNORECASE)


def lost_in(arg, names) -> set:
    """The variables a branch set, and so are not known after it, among those an unreadable word is built from."""
    if not names:
        return set()
    return {m.group(1) for part in arg.unread for m in re.finditer(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)', part)} & set(names)


def reserved_function(name: str, ctx) -> bool:
    """Whether a bash function of this name would hide a program the reader reads itself: a shell, a wrapper, a builtin
    that changes the state the reader follows, or a program the rules judge by name."""
    names = (POSIX_SHELLS | PS_SHELLS | set(PREFIXES) | set(WRAPPER_OPTIONS) | PACKAGE_RUNNERS | JUDGED_BY_NAME |
             MODEL_CLIENTS | set(CD_NAMES) | LITERAL_DECLARERS | NONLITERAL_ASSIGNERS |
             {'env', 'eval', 'source', '.', 'trap', 'cmd', 'find', 'wsl', 'start', 'iex', 'invoke-expression',
              'start-process', 'saps', 'npm', 'pnpm', 'yarn', 'bun', 'pipx', 'uv', 'popd', 'set', 'unset', 'shopt',
              'alias', 'unalias', 'enable', 'hash', 'echo', 'printf', 'cat', 'tee', 'write-output', 'write', 'deno'})
    folded = program_name(name) or name.lower()
    return folded in names or bool(judged_pattern(ctx).fullmatch(name))


def text_regions(text: str, dialect: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """The strings of a PowerShell or cmd text, each (its opening quote, its closing quote or the text's end), and its
    comments, each (start, end): PowerShell's quotes (here-strings included, doubled quotes and backtick escapes
    kept) and `#` and `<# #>` comments; cmd's double quotes, a `for /f` set's `('...')`, and `rem` and `::` lines."""
    strings: list[tuple[int, int]] = []
    comments: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    starts_command = True
    while i < n:
        c = text[i]
        if dialect == 'powershell':
            if text.startswith(('@"', "@'"), i):
                close = text.find('\n' + text[i + 1] + '@', i + 2)
                end = n if close < 0 else close + 1
                strings.append((i + 1, end))
                i = end + 2
                continue
            if c in lexers.PS_SINGLE or c in lexers.PS_DOUBLE:
                double = c in lexers.PS_DOUBLE
                quotes = lexers.PS_DOUBLE if double else lexers.PS_SINGLE
                k = i + 1
                while k < n:
                    if double and text[k] == '`':
                        k += 2
                        continue
                    if text[k] in quotes:
                        if k + 1 < n and text[k + 1] in quotes:
                            k += 2
                            continue
                        break
                    k += 1
                strings.append((i, min(k, n)))
                i = k + 1
                continue
            if text.startswith('<#', i):
                close = text.find('#>', i)
                end = n if close < 0 else close + 2
                comments.append((i, end))
                i = end
                continue
            if c == '#' and (i == 0 or text[i - 1] in ' \t\n;|&({'):
                close = text.find('\n', i)
                end = n if close < 0 else close
                comments.append((i, end))
                i = end
                continue
            i += 1
            continue
        if c == '"':
            close = text.find('"', i + 1)
            end = n if close < 0 else close
            strings.append((i, end))
            i = end + 1
            starts_command = False
            continue
        if c == "'" and i > 0 and text[i - 1] == '(':
            close = text.find("'", i + 1)
            end = n if close < 0 else close
            strings.append((i, end))
            i = end + 1
            continue
        if c in '\n&|(':
            starts_command = True
            i += 1
            continue
        if c in ' \t@':
            i += 1
            continue
        if starts_command and (re.match(r'rem(?:$|[\s.])', text[i:i + 4], re.IGNORECASE) or text.startswith('::', i)):
            close = text.find('\n', i)
            end = n if close < 0 else close
            comments.append((i, end))
            i = end
            continue
        starts_command = False
        i += 1
    return strings, comments


def statement_end(text: str, k: int, dialect: str, strings: list[tuple[int, int]]) -> int:
    """Where the command read from `k` ends: at the closing quote of the string `k` stands in, else at the first list
    or pipe operator, line end or unmatched closing bracket after it, strings after it skipped whole; inside a
    string at an unmatched closing bracket (the end of a `$( )`) too."""
    inside = [s for s in strings if s[0] < k <= s[1]]
    limit = inside[-1][1] if inside else len(text)
    opened = {s[0]: s[1] for s in strings if k <= s[0] < limit}
    stops = '\n;|&' if dialect == 'powershell' else '\n|&'
    depth = 0
    i = k
    while i < limit:
        if i in opened:
            i = opened[i] + 1
            continue
        c = text[i]
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                return i
            depth -= 1
        elif depth == 0 and not inside and c in stops:
            return i
        i += 1
    return limit


def hidden_programs(script, pattern: re.Pattern) -> dict[int, list[tuple[int, int]]]:
    """Per command of a PowerShell or cmd script, the spans of its text to read as commands: each from a word naming
    a judged program that does not stand in a program position, outside comments, to `statement_end`. A span inside
    an earlier one is read with it; a word among the arguments of a judged program is judged by that program's rule
    (`git commit -m "..."`, and in cmd what follows a `;`, which cmd hands to the program as its arguments)."""
    text = script.text
    if not text or not script.commands:
        return {}
    strings, comments = text_regions(text, script.dialect)
    programs = set()
    firsts = []
    judged_owner = set()
    for index, simple in enumerate(script.commands):
        if simple.starts:
            at = 1 if len(simple.starts) > 1 and simple.words[0].raw.lower() in ('&', '.', 'call') else 0
            programs.add(simple.starts[0])
            programs.add(simple.starts[at])
            firsts.append((simple.starts[0], index))
            if pattern.fullmatch(program_name(simple.words[at].literal()) or ''):
                judged_owner.add(index)
    firsts.sort()
    found: dict[int, list[tuple[int, int]]] = {}
    covered = -1
    for m in pattern.finditer(text):
        k = m.start()
        if k < covered or k in programs or any(a <= k < b for a, b in comments):
            continue
        owner = 0
        for start, index in firsts:
            if start > k:
                break
            owner = index
        if owner in judged_owner:
            continue
        end = statement_end(text, k, script.dialect, strings)
        covered = end
        found.setdefault(id(script.commands[owner]), []).append((k, end))
    return found


def never_parses(script, dialect: str) -> bool:
    """Whether the shell refuses the whole text before running any of it: PowerShell reserves the `<` operator, and
    cmd refuses the `<<` of a bash heredoc."""
    redirs = [r for simple in script.commands for r in simple.redirs if r.op in ('<', '<<', '<<<')]
    if dialect == 'powershell':
        return bool(redirs)
    if dialect == 'cmd':
        return any(r.op != '<' or r.target is None or not r.target.raw for r in redirs)
    return False


def heredoc_as_double(body: str) -> str:
    """An unquoted heredoc's body written as the inside of a double-quoted bash word that expands the same: a heredoc
    keeps `"` and a backslash before anything but `$`, a backquote, a backslash or a newline, so each `"` is escaped
    and each such backslash doubled."""
    out = []
    k = 0
    while k < len(body):
        ch = body[k]
        if ch == '\\' and k + 1 < len(body) and body[k + 1] in '$`\\\n':
            out.append(body[k:k + 2])
            k += 2
            continue
        out.append('\\\\' if ch == '\\' else '\\"' if ch == '"' else ch)
        k += 1
    return ''.join(out)


def stdin_never_runs(inv) -> bool:
    """Whether an input redirection keeps the line from running at all in this dialect: PowerShell reserves `<`, and
    cmd refuses the `<<` of a bash heredoc, so neither runs the command they would feed."""
    if inv.stdin != 'file':
        return False
    targets = [getattr(target, 'value', target) for op, target in inv.redirs if op == '<']
    return inv.dialect == 'powershell' and bool(targets) or inv.dialect == 'cmd' and '' in targets


def producer_text(line: list, stage: int) -> tuple:
    """What the stage before a command sends on its stdin, as a feed `(kind, text, unread, partial)`."""
    candidates = [inv for inv in line if inv.stage == stage]
    if not candidates:
        return ('pipe', None, (), None)
    return output_of(min(candidates, key=lambda inv: inv.depth))


def output_of(producer) -> tuple:
    """What a program writes to its stdout, as a feed: ('literal', text, ...) for `echo`, `printf` or `Write-Output`
    with readable arguments, and for `cat` with no file operand or `tee`, which pass on a literal stdin; else
    ('pipe', None, ...), with the literal text that reached the program's stdin as the part of its output that may be
    known."""
    if producer.wrapper == 'function':
        return ('pipe', None, (), None)  # a function of the call: what it writes is its body's, not its name's
    values = [a.value for a in producer.args]
    unread = tuple(u for a in producer.args for u in a.unread)
    if producer.name in ('echo', 'printf', 'write-output', 'write'):
        if any(v is None for v in values):
            return ('literal', None, unread, ' '.join(a.text() for a in producer.args))
        return ('literal', literal_output(producer, values), unread, None)
    if producer.name == 'tee' or producer.name == 'cat' and all(v is not None and (v.startswith('-')) for v in values):
        if producer.stdin in LITERAL_FEEDS:
            return ('literal', producer.stdin_text, producer.stdin_unread, producer.stdin_partial)
        return ('pipe', None, producer.stdin_unread, producer.stdin_partial)
    return ('pipe', None, (), producer.stdin_text if producer.stdin_text is not None else producer.stdin_partial)


def literal_output(producer, values: list) -> str:
    if producer.name == 'printf':
        if not values:
            return ''
        fmt, rest = unescape(values[0]), list(values[1:])

        def fill(m):
            if m.group(0) == '%%':
                return '%'
            return rest.pop(0) if rest else ''
        return re.sub(r'%%|%[-#0 +]*\d*(?:\.\d+)?[sdbqiuxXoc]', fill, fmt)
    words = list(values)
    escapes = False
    newline = True
    while words and producer.name == 'echo' and producer.dialect == 'bash' and re.fullmatch(r'-[neE]+', words[0]):
        flag = words.pop(0)
        escapes = 'e' in flag or escapes
        newline = 'n' not in flag and newline
    text = ' '.join(words)
    return (unescape(text) if escapes else text) + ('\n' if newline else '')


def group_feed(invs: list, depth: int) -> tuple:
    """What a compound command piped into a command sends on its stdin: the output of each of its pipelines' last
    stage, in order; literal only when every part of it is."""
    lasts: dict = {}
    for inv in invs:
        if inv.depth == depth and (inv.pipeline not in lasts or inv.stage > lasts[inv.pipeline].stage):
            lasts[inv.pipeline] = inv
    if not lasts:
        return ('pipe', None, (), None)
    outputs = [output_of(inv) for inv in lasts.values()]
    unread = tuple(u for out in outputs for u in out[2])
    texts = [out[1] if out[1] is not None else out[3] for out in outputs]
    partial = '\n'.join(t for t in texts if t) or None
    if all(out[0] == 'literal' for out in outputs):
        if all(out[1] is not None for out in outputs):
            return ('literal', ''.join(out[1] for out in outputs), unread, None)
        return ('literal', None, unread, partial)
    return ('pipe', None, unread, partial)


def word_shown(arg: Arg) -> str:
    """A word as a reason names it: its first part that cannot be resolved, or the word as written."""
    return arg.unread[0] if arg.unread else arg.raw


def handed(inv: Inv, args: list[Arg], rest: list[Arg]) -> str | None:
    """What a wrapper hands the command it runs as its lead: its own, or the first of the words it took for itself
    (an option, its value, an operand) that the shell may drop or split."""
    if inv.lead:
        return inv.lead
    used = args[:len(args) - len(rest)]
    return next((word_shown(a) for a in used if a.fields_unknown), None)


def shown(part: Part, dialect: str) -> str:
    """A part of a word as the command spells it, short, for a reason's text."""
    if part.kind == 'var':
        if dialect == 'cmd':
            text = f'%{part.text}%'
        elif dialect == 'bash' and part.op is not None:
            text = '${' + part.text + '...}'
        else:
            text = '$' + part.text
    elif process_substitution(part):
        text = f'{part.op[-1]}({part.text})'
    elif part.kind == 'sub':
        text = f'$({part.text})'
    elif part.kind == 'arith':
        text = f'$(({part.text}))'
    elif part.kind == 'block':
        text = '{' + part.text + '}'
    elif part.kind == 'tilde':
        text = '~' + part.text
    else:
        text = part.text
    return text if len(text) <= 60 else text[:57] + '...'


def process_substitution(part: Part) -> bool:
    """Whether a part is bash's `<( ... )` or `>( ... )`."""
    return part.kind == 'sub' and bool(part.op) and part.op.startswith('process:')


def expression(simple, argv: list[Arg], via: list[str]) -> bool:
    """Whether a PowerShell statement is an expression rather than a command: its first word is a variable, a type
    expression, a quoted string or a number, not after `&` or `.`."""
    if via and via[-1] in ('&', '.'):
        return False
    if not simple.words or simple.words[0].raw != argv[0].raw:
        return False
    first = simple.words[0]
    if not first.parts:
        return False
    head = first.parts[0]
    if head.kind in ('var', 'expr') or (head.kind == 'sub' and head.op != 'paren'):
        return True
    if head.kind == 'lit' and head.quoted and first.raw[:1] in ('"', "'"):
        return True
    return bool(re.fullmatch(r'[0-9][0-9.]*', first.raw))


def package_bin(spec: str) -> str:
    """The program a package spec runs: its last segment, its version removed."""
    name = spec
    name = name.removeprefix('npm:')
    scoped = name.startswith('@')
    if scoped:
        name = name[1:]
    name = name.split('/')[-1]
    name = re.split(r'@|==|>=|<=|~=|\[', name)[0]
    return name


def quote_for(text: str) -> str:
    if text and re.fullmatch(r'[A-Za-z0-9_./:=@%+,\\-]+', text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def split_words(text: str) -> list[str]:
    script = lexers.parse_bash(text)
    words: list[str] = []
    for command in script.commands:
        for word in command.words:
            words.append(''.join(p.text for p in word.parts))
    return words


# ---------------------------------------------------------------- Git Bash mounts and the `/X` reading


def git_root(ctx) -> str:
    shell = ctx.shell_program or ''
    m = re.match(r'^(.*?)[\\/](?:usr[\\/])?bin[\\/](?:bash|sh)(?:\.exe)?$', shell, re.IGNORECASE)
    if m and m.group(1):
        return m.group(1)
    found = shutil.which('git', path=ctx.environ.get('PATH') or ctx.environ.get('Path'))
    if found:
        m = re.match(r'^(.*?)[\\/](?:cmd|mingw64[\\/]bin|bin|usr[\\/]bin)[\\/]git(?:\.exe)?$', found, re.IGNORECASE)
        if m:
            return m.group(1)
    return 'C:\\Program Files\\Git'


def bash_mount(path: str, ctx) -> str | None:
    """A POSIX path as Git Bash maps it: `/c/x` to `C:/x`, `/tmp` to the owner's temporary folder, `/usr/bin` and
    any other `/X` to Git's install folder; None for the device names that are no path."""
    if path.lower() in NON_PATHS or path.startswith('/dev/') or (
            path.startswith('/proc/') and not path.startswith('/proc/cygdrive/')):
        return None
    m = re.match(r'^(?:/(?:proc/)?cygdrive)?/([A-Za-z])(/.*)?$', path)
    if m:
        return m.group(1).upper() + ':' + (m.group(2) or '/')
    if path == '/tmp' or path.startswith('/tmp/'):
        return ctx.owner_temp + path[4:]
    if path == '/bin' or path.startswith('/bin/'):
        return git_root(ctx) + '/usr' + path
    return git_root(ctx) + path


def git_dir_value(value: str | None, dialect: str, ctx) -> str | None:
    """The folder a `git -C` value names: Git Bash converts a POSIX path (`/c/x`) for git, as for any native program."""
    if value and dialect == 'bash' and value.startswith('/'):
        return msys_convert(value, ctx)
    return value


def msys_convert(text: str, ctx) -> str:
    """An argument as Git Bash converts it for a native program: a POSIX path made a Windows path, `//x` made `/x`,
    and the value of an `--opt=` converted the same way."""
    if text.startswith('//'):
        return text[1:]
    if re.fullmatch(r'/[A-Za-z]', text) and not os.path.isdir(text[1] + ':\\'):
        return text  # a switch such as `/H`: no drive of that letter to convert it to
    if text.startswith('/') and len(text) > 1:
        mapped = bash_mount(text, ctx)
        return mapped if mapped is not None else text
    m = re.match(r'^(-[^=]+=)(/[^/].*)$', text)
    if m:
        mapped = bash_mount(m.group(2), ctx)
        return m.group(1) + (mapped if mapped is not None else m.group(2))
    return text


def wrapper_options(name: str, args: list[Arg]) -> tuple[int, str | None]:
    """Where the command starts among a wrapper's words (`WRAPPER_OPTIONS`), its own options and operands read; and the
    first option it does not know, or None."""
    shorts, short_values, short_attached, longs, long_values, long_attached = WRAPPER_OPTIONS[name]
    operands = PREFIXES[name][1]
    every_long = longs | long_values | long_attached
    k = 0
    ended = False
    while k < len(args):
        v = args[k].value
        if v is None:
            return k, None
        if not ended and v == '--':
            ended = True
            k += 1
            continue
        if not ended and v.startswith('--') and len(v) > 2:
            option, eq, _ = v.partition('=')
            matches = [option] if option in every_long else [o for o in every_long if o.startswith(option)]
            if len(matches) != 1 or eq and matches[0] in longs:
                return k, v
            k += 2 if matches[0] in long_values and not eq else 1
            continue
        if not ended and v.startswith('-') and len(v) > 1:
            if name == 'nice' and v[1:].isdigit():
                k += 1  # `nice -10`: the old spelling of `-n 10`
                continue
            step = 1
            for j in range(1, len(v)):
                letter = v[j]
                if letter in short_values:
                    step = 2 if j + 1 == len(v) else 1
                    break
                if letter in short_attached:
                    break
                if letter not in shorts:
                    return k, v
            k += step
            continue
        if operands:
            operands -= 1
            k += 1
            continue
        return k, None
    return k, None


def drive_root(cwd: str | None) -> str:
    drive = ntpath.splitdrive(cwd or '')[0]
    return (drive or 'C:') + '\\'


def slash_token(token: str, reading: str, cwd: str | None, ctx, *, after_cmdlet: bool = False) -> str | None:
    """A token starting with `/`: the path it names in this reading, or None when it reads as a switch or a device
    name that is no path."""
    if token.lower() in NON_PATHS:
        return None
    further = '/' in token[1:]
    if reading == 'bash':
        mapped = bash_mount(token, ctx)
        if mapped is None:
            return None
        if further or os.path.exists(mapped):
            return mapped
        return None
    # PowerShell and cmd resolve `/c/x` against the working folder's drive root (`C:\\c\\x`), as they read it
    mapped = drive_root(cwd) + token[1:].replace('/', '\\')
    if further or os.path.exists(mapped):
        return mapped
    if reading == 'powershell' and after_cmdlet:
        return mapped
    return None


def owner_temp(environ: dict) -> str:
    """The owner's own temporary folder, as Git Bash's `/tmp` names it: the user's local application data folder's
    `Temp`, read from the system, not from this process's variables."""
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [('a', wintypes.DWORD), ('b', wintypes.WORD), ('c', wintypes.WORD), ('d', ctypes.c_ubyte * 8)]

        local = GUID(0xF1B32785, 0x6FBA, 0x4FCF, (ctypes.c_ubyte * 8)(0x9D, 0x55, 0x7B, 0x8E, 0x7F, 0x15, 0x70, 0x91))
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(local), 0, None, ctypes.byref(out)) == 0:
            path = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
            if path:
                return ntpath.join(path, 'Temp')
    except (AttributeError, OSError, ValueError):
        pass
    return environ.get('TEMP') or environ.get('TMP') or 'C:\\Windows\\Temp'


def read(text: str, ctx) -> list[Reader]:
    """One reader per reading the call's dialect allows, each holding its invocations and the problems it met; two for a
    reading that holds a form bash's POSIX mode reads otherwise, since the shell's mode is not known."""
    readers: list[Reader] = []
    for reading in ctx.readings:
        bash_whole = ctx.unknown and any(r.reading == 'bash' and not r.problems for r in readers)
        for posix in (False, True):
            reader = Reader(ctx, reading, ctx.unknown)
            reader.bash_whole = bash_whole
            reader.posix = posix
            reader.read(text, reading, State(ctx, reading, ctx.cwd), 0, [], [])
            readers.append(reader)
            if not reader.posix_differs:
                break
    return readers
