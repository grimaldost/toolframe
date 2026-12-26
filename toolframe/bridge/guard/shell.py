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

import ntpath
import os
import re
import shutil
from dataclasses import dataclass, field, replace

from . import lexers
from .lexers import Part, Word

MAX_DEPTH = 8
UNREADABLE = None
PIPE_NAME = '/dev/fd/63'  # what bash puts in place of a process substitution
PIPED_SCRIPT = ('a script handed to the shell from another program (`<( )`) cannot be read: write its commands in the '
                'call itself, or split the call')
UNKNOWN_OPTION = ('the option {} of {} is not one the reader knows, so the command it runs cannot be told: drop the '
                  'option, or split the call')


# the function bodies one call's reading may read, its function calls counted across every nested reading
MAX_FUNCTION_READS = 100
FUNCTION_CALLS = (f'the functions in the command call each other more than {MAX_FUNCTION_READS} times, too many to '
                  'follow: run the commands without the functions')


def advised(problem: str) -> bool:
    """Whether a reader's problem says what the model can do instead, so the refusal carries it as its second line."""
    return problem in (lexers.UNCLOSED, lexers.FUNCTION_BODY, lexers.FUNCTION_PLAIN, lexers.EXIT_UNSURE, PIPED_SCRIPT,
                       FUNCTION_CALLS) or \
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
# The wrappers whose every option the reader knows, read as their option parsers read them: (short flags, short options
# taking the bundle's rest or the next word, short options taking only the bundle's rest, long flags, long options
# taking `=value` or the next word, long options taking only `=value`). Another option refuses the call, since it may
# take a value and so hide which word is the command (xargs' `-i` takes no next word: `xargs -i gh pr merge {}`).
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
    piped: bool = False  # a process substitution: its value names a pipe, whose text is not known
    braced: bool = False  # bash: an unquoted brace expansion (`{a,b}`, `{1..3}`), which the shell makes several words

    def text(self) -> str:
        return self.value if self.value is not None else self.raw


PS_AUTOMATIC = {'null', 'true', 'false', '_', '$', '^', '?', 'args', 'input', 'matches', 'psscriptroot',
                'pscommandpath', 'lastexitcode', 'error', 'myinvocation', 'psitem', 'home', 'pwd'}


def lit(value: str) -> Arg:
    return Arg(value, value)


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
    later: list[Inv] = field(default_factory=list)  # later stages of its pipeline
    unknown_cwd: bool = False
    cwd_lost: bool = False  # the folder is not known because the reading left a branch that may have moved it
    lost_names: frozenset = frozenset()  # the variables not known because the reading left a branch that set them
    # read again in an earlier pass over a loop of literal words, outside the loop: judged in the last pass only, but
    # what it changes counts for the loop's commands after it in its own pass
    dup: bool = False
    # a word whose value is not known and that the shell may drop or split, standing before the program: in the
    # program position or among the words of a wrapper it runs inside
    lead: str | None = None
    # the loop it sits in, read once however often it runs: (the script, the loop's number), or None
    loop: tuple | None = None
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
        self.exported: set[str] = set()
        self.cwd = cwd
        self.oldcwd: str | None = cwd
        self.stack: list[str | None] = []
        self.drives: dict[str, str] = {}
        self.fresh = 0
        self.failing = False  # a `cd` into a folder that is not there: only what follows `&&` stays in it
        self.lost = False  # the folder is not known because the reading left a branch that may have moved it
        self.lost_names: set[str] = set()  # the same, for the variables such a branch set
        self.cdable = False  # `shopt -s cdable_vars` ran in the call
        self.allexport = False  # bash's `set -a`: every later assignment is exported

    def copy(self) -> State:
        other = State(self.ctx, self.reading, self.cwd)
        other.shell, other.env, other.ps = dict(self.shell), dict(self.env), dict(self.ps)
        other.exported, other.oldcwd, other.stack = set(self.exported), self.oldcwd, list(self.stack)
        other.drives, other.fresh, other.failing = dict(self.drives), self.fresh, self.failing
        other.lost, other.lost_names = self.lost, set(self.lost_names)
        other.cdable, other.allexport = self.cdable, self.allexport
        return other

    def environ(self, name: str) -> tuple[bool, str | None]:
        upper = name.upper()
        if upper in self.env:
            return True, self.env[upper]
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

    def set_shell(self, name: str, value: str | None, dialect: str, exported: bool = False) -> None:
        self.lost_names.discard(name)
        if dialect == 'powershell':
            if name.lower().startswith('env:'):
                self.env[name[4:].upper()] = value
                self.exported.add(name[4:].upper())
                return
            self.ps[name.lower()] = value
            return
        if dialect == 'cmd' or exported:
            self.env[name.upper()] = value
            self.exported.add(name.upper())
        if dialect == 'bash':
            self.shell[name] = value

    def move(self, folder: str | None, failing: bool = False) -> None:
        self.oldcwd = self.cwd
        self.cwd = folder
        self.failing = failing
        self.lost = False


def nesting(commands: list, piped: set) -> list[frozenset]:
    """For each command, the parts it is nested in: its subshells, its pipe, an inner list ended by `&`."""
    out: list[frozenset] = []
    open_ids: list[int] = []
    counter = 0
    for simple in commands:
        for _ in range(simple.opens):
            counter += 1
            open_ids.append(counter)
        marks = {('subshell', n) for n in open_ids}
        if simple.pipeline in piped:
            marks.add(('pipe', simple.pipeline))
        if simple.inner_bg:
            marks.add(('background', simple.inner_bg))
        out.append(frozenset(marks))
        for _ in range(simple.closes):
            if open_ids:
                open_ids.pop()
    return out


def changes(inner: frozenset, before: tuple, st: State) -> tuple | None:
    """What a command in a nested part changed: the folder, and the names it set, or None."""
    cwd, shell, env, ps = before
    names = [(table, name) for table, old, new in (('shell', shell, st.shell), ('env', env, st.env), ('ps', ps, st.ps))
             for name in new if name not in old or old[name] != new[name]]
    if st.cwd == cwd and not names:
        return None
    return inner, st.cwd != cwd, names


def forget(st: State, change: tuple, branch: bool = False) -> None:
    _, moved, names = change
    if moved:
        st.move(None)
        st.lost = branch
    for table, name in names:
        getattr(st, table)[name] = None
        if branch:
            st.lost_names.add(name)


class Reader:
    def __init__(self, ctx, reading: str, unknown: bool) -> None:
        self.ctx = ctx
        self.reading = reading
        self.unknown = unknown
        self.invs: list[Inv] = []
        self.problems: list[str] = []
        self.counter = 0
        self.nonliteral_names: list[str] = []
        self.detached = False  # the command being read runs apart (ended by `&`, or a stage of a bash or cmd pipe)
        self.assigning: set[str] = set()  # the names the command being expanded assigns before its program
        self.cmd_lines: list[str] = []  # the cmd command lines being read
        self.loop_choices: dict[int, str] = {}  # a `for` loop's command -> the value its variable takes in this pass
        self.sure = True  # whether the command being read runs only when everything before it in the call succeeded
        # under the unknown dialect, whether the bash reading read the call's text whole: the PowerShell and cmd
        # readings then leave that text to the program positions they read (`judged_here`)
        self.bash_whole = False
        # bash: each function defined where the reading stands -> its body's commands. Each reading of a text (a
        # `$( )`, a `bash -c`, a function's body) and each subshell in it reads a copy, so what it defines stays in it
        self.functions: dict[str, list] = {}
        self.function_reads = 0  # the function bodies read so far, against MAX_FUNCTION_READS
        self.defined: dict[str, int] = {}  # bash: each function name the call defines -> its body's identity
        self.pass_dup = False  # the next text is read in an earlier pass over a loop of literal words
        # where the passes over a loop of literal words start and end among `invs`: (the index of the first invocation
        # after the mark, 'open' before the first pass, 'next' before each later one, 'close' after the last). The rules
        # judge each pass from the state before the first, so a pass's commands follow only what ran before them
        self.pass_marks: list[tuple[int, str]] = []
        # the next text read runs in the shell that reads it (a function's body at its call, `eval`'s text): what it
        # defines stays defined after it
        self.share_functions = False
        # the variables (lowercased) a command in a branch (an `if`'s or a `case`'s, the command after `||`) or in a loop
        # set anywhere in the call: the rules read a refspec or a `gh` word held in one of them as unreadable
        self.branch_names: set[str] = set()

    # ---- expansion

    def expand(self, word: Word | None, st: State, dialect: str, subs: list) -> Arg:
        return self.expand_parts(word, st, dialect, subs)[0]

    def expand_parts(self, word: Word | None, st: State, dialect: str, subs: list) -> tuple[Arg, list]:
        """The word expanded as one word, and each part's (part, value or None, whether nothing sets it)."""
        if word is None:
            return Arg('', None), []
        out: list[str] = []
        unread: list[str] = []
        pieces: list[tuple[Part, str | None, bool]] = []
        readable = True
        literal = True
        first = word.parts[0].kind if word.parts else 'lit'
        for part in word.parts:
            value = self.part_value(part, st, dialect, subs)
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
            pieces.append((part, value, unset))
        var_led = first in ('var', 'sub', 'arith', 'expr', 'block', 'tilde')
        unset_led = first == 'var' and self.unset(word.parts[0], st, dialect)
        piped = any(process_substitution(part) for part in word.parts)
        return Arg(word.raw, ''.join(out) if readable else None, var_led, word.quoted, literal, unset_led,
                   tuple(unread), piped=piped), pieces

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
        splits = [(part, value, unset) for part, value, unset in pieces
                  if not part.quoted and part.kind in (('var', 'sub', 'arith') if dialect == 'bash' else ('var',))]
        many = any(part.kind == 'var' and (part.text in ('@', '*') or '[@]' in part.text or '[*]' in part.text)
                   for part, _, _ in pieces)
        if not splits and not many:
            return [arg]
        unknown = many or any(value is None or unset for _, value, unset in splits)
        if dialect == 'powershell':
            if unknown or any(value == '' for _, value, _ in splits):
                return [replace(arg, fields_unknown=True)]
            return [arg]
        found, ifs = st.lookup('IFS', 'bash')
        if unknown or found and ifs != ' \t\n':
            return [replace(arg, fields_unknown=True)]
        split_ids = {id(part) for part, _, _ in splits}
        words: list[str] = []
        current = ''
        held = False  # the word being built holds text, or a quoted part, so it stays even when empty
        for part, value, _ in pieces:
            if id(part) not in split_ids:
                current += value or ''
                held = held or part.quoted or bool(value)
                continue
            for chunk in re.split(r'([ \t\n]+)', value or ''):
                if not chunk:
                    continue
                if chunk.strip(' \t\n') == '':
                    if held:
                        words.append(current)
                    current, held = '', False
                    continue
                current += chunk
                held = True
        if held:
            words.append(current)
        return [Arg(arg.raw, w, arg.var_led, arg.quoted, False, False, arg.unread, piped=arg.piped) for w in words]

    def unset(self, part: Part, st: State, dialect: str) -> bool:
        """Whether a plain variable reference names a variable that nothing sets: not the session's environment, not
        an assignment earlier in the call."""
        name = part.text
        if dialect == 'bash':
            if part.op is not None or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or name in st.shell:
                return False
            return not st.lookup(name, 'bash')[0]
        if dialect == 'powershell':
            lower = name.lower()
            if lower.startswith('env:'):
                return not st.lookup(name[4:], 'powershell')[0]
            if ':' in lower or lower in st.ps or lower in PS_AUTOMATIC:
                return False
            return not st.lookup(name, 'powershell')[0]
        return False

    def part_value(self, part: Part, st: State, dialect: str, subs: list) -> str | None:
        if part.kind == 'lit':
            return part.text
        if part.kind == 'tilde':
            if part.text:
                return None
            return st.lookup('HOME', 'bash')[1]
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
            names = re.findall(r'([A-Za-z_][A-Za-z0-9_]*)\s*(?:[-+*/%]?=(?!=)|\+\+|--)', part.text)
            for name in names:
                st.set_shell(name, None, 'bash')
                self.nonliteral_names.append(name)
            return None
        if part.kind == 'expr':
            subs.append((part.text, 'expr'))
            return None
        if part.kind == 'var':
            if part.arg is not None:
                # the commands in a default's substitutions (`${X:-$(...)}`) are read whether or not it is used
                self.expand(part.arg, st, dialect, subs)
            return self.variable(part, st, dialect)
        return None

    def variable(self, part: Part, st: State, dialect: str) -> str | None:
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
        if dialect == 'cmd':
            if part.op == 'other':
                return None
            if name.upper() == 'CD':
                return st.cwd
            found, value = st.lookup(name, 'cmd')
            return value if found else '%' + name + '%'
        # bash
        if name in ('?', '#', '$', '!', '-'):
            return '0'
        if name in ('@', '*') or name.isdigit():
            return None
        found, value = st.lookup(name, 'bash')
        op = part.op
        if op is None:
            return value
        if op == 'length':
            return None if value is None else str(len(value))
        if op == 'other':
            return None
        colon = op.startswith(':')
        base = op.lstrip(':')
        empty = value == '' or not found
        # `:-`, `:=`, `:+` act on an unset or empty name; `-`, `=`, `+` on an unset one only
        trigger = empty if colon else not found
        if base in ('-', '='):
            if value is None:
                return None
            if not trigger:
                return value
            alt = self.expand(part.arg, st, 'bash', []) if part.arg else Arg('', '')
            if base == '=':
                st.set_shell(name, alt.value, 'bash')
            return alt.value
        if base == '+':
            if value is None:
                return None
            if trigger or empty:
                return ''
            alt = self.expand(part.arg, st, 'bash', []) if part.arg else Arg('', '')
            return alt.value
        if base == '?':
            return value
        return None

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
        passes = loop_passes(script)
        if not passes:
            self.share_functions = share
            self.commands(script, dialect, st, depth, via, wrapped, stdin)
            return
        # a `for` loop over literal words: the commands are read once per value its variable takes (each loop's
        # values in turn, every combination of them), the last pass in the call's own state
        saved = self.loop_choices
        self.pass_marks.append((len(self.invs), 'open'))
        try:
            for n, choices in enumerate(passes):
                if n:
                    self.pass_marks.append((len(self.invs), 'next'))
                self.loop_choices = {**saved, **choices}
                self.share_functions = share and n == len(passes) - 1
                self.pass_dup = n < len(passes) - 1
                self.commands(script, dialect, st if n == len(passes) - 1 else st.copy(), depth, via, wrapped, stdin)
        finally:
            self.loop_choices = saved
            self.pass_marks.append((len(self.invs), 'close'))

    def commands(self, script, dialect: str, st: State, depth: int, via: list[str], wrapped: list[str],
                 stdin: tuple | None) -> None:
        pipelines: dict = {}
        scopes: list[State] = []
        piped = {c.pipeline for c in script.commands if c.stage > 0}
        saved = self.detached
        nests = nesting(script.commands, piped if dialect != 'powershell' else set())
        common: dict[int, frozenset] = {}
        for simple, marks in zip(script.commands, nests):
            if simple.background:
                common[simple.bg_list] = common[simple.bg_list] & marks if simple.bg_list in common else marks
        # the backgrounded list being read, its own state, and the changes its nested parts made
        apart: tuple[int, State, list] | None = None
        spans: list[tuple[int, int]] = []  # the invocations each command made
        hidden = hidden_programs(script, judged_pattern(self.ctx)) if self.judged_here(dialect, via) else {}
        outer_sure = self.sure
        stages: dict = {}
        for simple in script.commands:
            stages[simple.pipeline] = stages.get(simple.pipeline, 0) + 1
        links = [(index == 0 or s.after == '&&') and stages[s.pipeline] == 1 and not s.background and not s.in_loop
                 and not s.loop_body and not s.paren and not s.dropped for index, s in enumerate(script.commands)]
        # a wrapper's success says only that its text's last command succeeded: what it runs is sure only when its
        # whole text is one `&&` chain
        sure = outer_sure and (depth == 0 or all(links))
        share, self.share_functions = self.share_functions, False
        dup, self.pass_dup = self.pass_dup, False
        saved_functions = self.functions
        if not share:
            self.functions = dict(saved_functions)
        function_scopes: list[dict] = []
        # what a command in a branch (an `if`'s or a `case`'s, the command after `||`) changed, and the state it
        # changed: once the call leaves that branch, the other branch may have run instead, so it is not known
        branch_changes: list[tuple[frozenset, tuple, State]] = []
        for index, (simple, marks) in enumerate(zip(script.commands, nests)):
            define = getattr(simple, 'define', None)
            if getattr(simple, 'function', None) or define:
                # a function's body runs where the function is called, not where it is defined; the definition
                # takes effect where it stands, inside the subshells around it
                for _ in range(simple.opens):
                    scopes.append(st)
                    st = st.copy()
                    function_scopes.append(self.functions)
                    self.functions = dict(self.functions)
                if define and dialect == 'bash':
                    # a definition is followed only when it runs plainly in the caller's shell, is the call's only
                    # definition of its name (in any reading), and hides no program the reader reads itself
                    name, body = define
                    again = self.defined.get(name, id(body)) != id(body)
                    if not getattr(simple, 'plain', True) or again or reserved_function(name, self.ctx):
                        if lexers.FUNCTION_PLAIN not in self.problems:
                            self.problems.append(lexers.FUNCTION_PLAIN)
                    self.defined[name] = id(body)
                    self.functions[name] = body
                for _ in range(simple.closes):
                    if scopes:
                        st = scopes.pop()
                    if function_scopes:
                        self.functions = function_scopes.pop()
                spans.append((len(self.invs), len(self.invs)))
                continue
            # a command is sure to have its predecessors' success behind it only along an unbroken `&&` chain from
            # the start of the text, outside pipes, loops and lists run apart
            sure = sure and links[index]
            self.sure = sure
            first_inv = len(self.invs)
            for _ in range(simple.opens):
                scopes.append(st)
                st = st.copy()
                function_scopes.append(self.functions)
                self.functions = dict(self.functions)
            # bash and cmd run each stage of a pipe apart; bash and PowerShell run a list ended by `&` apart, its
            # commands sharing one state that nothing after the list sees
            self.detached = simple.background or (simple.pipeline in piped and dialect != 'powershell')
            inner: frozenset = frozenset()
            if simple.background:
                if apart is None or apart[0] != simple.bg_list:
                    apart = (simple.bg_list, st.copy(), [])
                active = apart[1]
                inner = marks - common[simple.bg_list]
                for change in list(apart[2]):
                    if not change[0] <= marks:
                        # past a nested part (a subshell, a pipe stage, an inner `&`) that moved the folder or set a
                        # variable: what it changed is not known for the rest of the list
                        forget(active, change)
                        apart[2].remove(change)
            else:
                apart = None
                active = st.copy() if self.detached else st
            branches = frozenset(getattr(simple, 'cond', ()) or ())
            if not simple.background:
                for item in list(branch_changes):
                    if not item[0] <= branches:
                        forget(item[2], item[1], branch=True)
                        branch_changes.remove(item)
            if active.failing and simple.after != '&&' and simple.stage == 0:
                # the failed `cd`'s `&&` chain has ended: what follows runs where the call was, which is not known
                active.move(None)
            key = (id(script), simple.pipeline)
            line = pipelines.setdefault(key, [])
            before = (active.cwd, dict(active.shell), dict(active.env), dict(active.ps))
            # a command run apart changes no state the rest of the call is judged with
            feed = stdin if simple.stage == 0 else None
            if getattr(simple, 'fed_by', None) is not None:
                feed = group_feed(script.commands, spans, simple.fed_by, self.invs, depth)
            subs_end = self.simple(simple, dialect, active, depth, via, wrapped, line, key, feed)
            # a wrapper's text (`cmd /c "..."`, `pwsh -c '...'`) is read in its own dialect, with this rule there
            wrapper = subs_end < len(self.invs) and self.invs[subs_end].wrapper is not None
            for start, end in () if wrapper else hidden.get(index, ()):
                # a judged program standing where the reader read no program: read from there on as a command
                self.sure = False
                self.read(script.text[start:end], dialect, active.copy(), depth + 1, via + ['text'], wrapped)
                self.sure = sure
            if dup and not simple.in_loop:
                # an earlier pass over a loop of literal words reads the whole text; what lies outside the loop runs
                # once, as the last pass reads it
                for made in self.invs[first_inv:]:
                    made.dup = True
            spans.append((first_inv, len(self.invs)))
            if simple.in_loop:
                for made in self.invs[first_inv:]:
                    if made.loop is None:
                        made.loop = (id(script), simple.in_loop)
            if simple.loop_body:
                # a PowerShell loop: what its blocks and conditions run sits in the loop, the statement itself not
                for made in self.invs[first_inv:subs_end]:
                    if made.loop is None:
                        made.loop = (id(script), 'body', simple.loop_body)
            if inner and apart is not None:
                change = changes(inner, before, active)
                if change is not None:
                    apart[2].append(change)
            if branches and not simple.background and not self.detached:
                change = changes(branches, before, active)
                if change is not None:
                    branch_changes.append((branches, change, active))
            if branches or simple.in_loop or getattr(simple, 'loop_body', 0):
                change = changes(branches, before, active)
                if change is not None:
                    self.branch_names.update(name.lower() for _, name in change[2])
            for _ in range(simple.closes):
                if scopes:
                    st = scopes.pop()
                if function_scopes:
                    self.functions = function_scopes.pop()
        for _, change, state in branch_changes:
            forget(state, change, branch=True)  # the text ends inside a branch: which one ran is not known after it
        while function_scopes:
            self.functions = function_scopes.pop()
        if not share:
            self.functions = saved_functions
        self.detached = saved
        self.sure = outer_sure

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
        assigns = []
        for name, op, word in simple.assigns:
            arg = self.expand(word, st, dialect, subs)
            if op == '+=':
                arg = Arg(arg.raw, None, arg.var_led, arg.quoted, False)
            assigns.append((name, arg))
        for word in getattr(simple, 'extra', ()):
            self.expand(word, st, dialect, subs)  # a test's, a case word's or a loop list's substitutions
        argv = [field_ for w in simple.words for field_ in self.fields(w, st, dialect, subs)]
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
        choice = self.loop_choices.get(id(simple))
        if choice is not None:
            # a `for` loop over literal words, in the pass where its variable takes this value
            nonliteral.remove(simple.loop[0])
            assigns.append((simple.loop[0], lit(choice)))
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
                      unknown_cwd=st.cwd is None, cwd_lost=st.cwd is None and st.lost,
                      lost_names=frozenset(st.lost_names))
            for name, arg in assigns:
                form = 'standalone'
                allexport = st.allexport and dialect == 'bash'
                exported = name.upper() in st.exported or st.environ(name)[0] or allexport
                inv.assigns.append((name, arg, 'standalone-exported' if exported else form))
                st.set_shell(name, arg.value, dialect, exported=dialect == 'cmd' or allexport)
            for name in nonliteral:
                inv.assigns.append((name, Arg('', None), 'nonliteral'))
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
                inner_st.set_shell(name, arg.value, dialect, exported=True)
        self.invoke(argv, dialect, inner_st if assigns else st, depth, via, wrapped, line, key, simple, redirs,
                    prefix, feed, outer=st)
        for name in nonliteral:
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
               lead: str | None = None, functions: bool = True) -> None:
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
        name = program_name(program.value, self.ctx.environ)
        inv = Inv(self.reading, dialect, name, program, argv[1:], list(redirs), list(assigns), cwd=st.cwd,
                  stage=simple.stage if stage is None else stage, pipeline=key, depth=depth, via=list(via),
                  wrapped=list(wrapped), paren=simple.paren, assigned=bool(simple.assigned), xargs=xargs,
                  xargs_unreadable=xargs_unreadable, package=package, drives=dict(st.drives),
                  unknown_cwd=st.cwd is None, cwd_lost=st.cwd is None and st.lost,
                  lost_names=frozenset(st.lost_names), sure=self.sure)
        inv.env = {'GIT_DIR': st.lookup('GIT_DIR', dialect)[1], 'GIT_WORK_TREE': st.lookup('GIT_WORK_TREE', dialect)[1]}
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
            bash_assignment = dialect != 'bash' and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', program.raw)
            if program.value is None and not bash_assignment:
                self.problems.append(f'the program {program.raw} cannot be read')
            return
        args = argv[1:]
        if dialect == 'bash' and program.value in lexers.EXIT_WORDS and not getattr(simple, 'exits', False):
            # a `break`, `continue` or `return` the parser did not see (its word held in a variable, `eval`'s text
            # read from one, or behind a wrapper): where the loop or body it leaves ends cannot be read
            if lexers.EXIT_UNSURE not in self.problems:
                self.problems.append(lexers.EXIT_UNSURE)
            return
        # bash looks a function up after quote removal (`'g'`, `\g`, `"$n"` call it); only `command`, `builtin` and
        # `exec` skip it
        body = self.functions.get(program.value or '') if dialect == 'bash' and functions else None
        if body is not None:
            # a function the call defined: its body is read here, in the state of the call at this point
            inv.wrapper = 'function'
            self.function_reads += 1
            if self.function_reads > MAX_FUNCTION_READS:
                if FUNCTION_CALLS not in self.problems:
                    self.problems.append(FUNCTION_CALLS)
                return
            commands = [replace(c, function=None, fed_by=None) for c in body]
            self.share_functions = True
            self.commands(lexers.Script(commands=commands, dialect='bash'), 'bash', st, depth + 1, via + [name],
                          wrapped, None)
            return
        # state the command changes
        self.state_effects(inv, name, args, dialect, outer)
        nested_via = via + [name]
        if name in ('source', '.') and dialect == 'bash' and args and args[0].piped:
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
                self.body(inv, operands[0].text(), 'bash', st, depth, nested_via, wrapped, operands[:1])
            return
        if name == 'eval':
            inv.wrapper = 'eval'
            text = ' '.join(a.text() for a in args)
            if dialect == 'bash' and not getattr(simple, 'exits', False) and lexers.text_exit(text) is not None and \
                    lexers.EXIT_UNSURE not in self.problems:
                # `eval` runs an early exit its words held only once expanded (`eval $b`)
                self.problems.append(lexers.EXIT_UNSURE)
            self.body(inv, text, 'bash', st, depth, nested_via, wrapped, args)
            return
        if name in ('iex', 'invoke-expression'):
            inv.wrapper = name
            parts = [a for a in args if not (a.value or '').lower().startswith('-command')]
            self.body(inv, ' '.join(a.text() for a in parts), 'powershell', st, depth, nested_via, wrapped, parts)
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

    def body(self, inv: Inv, text: str, dialect: str, st: State, depth, via, wrapped, args: list[Arg]) -> None:
        quoted = [a.raw for a in args if a.quoted] or [text]
        if any(a.value is None for a in args):
            self.problems.append(f'the text {inv.name} runs cannot be read')
        # the commands the text runs read the wrapper's own stdin
        feed = (inv.stdin, inv.stdin_text, inv.stdin_unread, inv.stdin_partial) if inv.stdin is not None else None
        # only `eval` and `Invoke-Expression` run their text in the same shell; the others start another process (or,
        # for `trap`, run it at the end), so what the text changes stays there
        shared = dialect == inv.dialect and inv.wrapper in ('eval', 'iex', 'invoke-expression')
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
        if name == 'xargs' and (xargs_unreadable or inv.stdin == 'file' or inv.feeders or inv.stage > 0):
            # `-a f` and `< f` feed it from a file the rules cannot read; with no earlier stage and no file, it adds
            # nothing a rule could read, so its command is judged as written
            unreadable = xargs_unreadable or inv.stdin == 'file'
            self.invoke(rest, dialect, st, depth + 1, via, wrapped, line, key, simple, [], [], None, outer,
                        stage=inv.stage, xargs=inv, xargs_unreadable=unreadable, lead=handed(inv, args, rest))
            return
        self.invoke(rest, dialect, st, depth + 1, via, wrapped, line, key, simple, [], [], None, outer,
                    stage=inv.stage, lead=handed(inv, args, rest),
                    functions=name not in ('command', 'builtin', 'exec'))

    def env_wrapper(self, inv, args, dialect, st, depth, via, wrapped, line, key, simple, outer) -> None:
        inner = st.copy()
        k = 0
        assigns = []
        while k < len(args):
            v = args[k].value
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
                assigns.append((m.group(1), Arg(args[k].raw, m.group(2), args[k].var_led, args[k].quoted), 'prefix'))
                inner.set_shell(m.group(1), m.group(2), dialect, exported=True)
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
        value_opts = {'-p', '--package', '--with', '--python', '--directory', '--project', '--from',
                      '--env-file', '--index', '--extra-index-url', '--index-url', '-w', '--workspace', '-c',
                      '--call', '--spec', '--with-requirements', '--group', '--extra', '--script'}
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
                if v in ('-c', '--call') and k + 1 < len(values):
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
                # an empty operand, a variable the reading knows is unset or empty: bash's `cd ""` and Windows
                # PowerShell 5.1 stay where they are (measured), so the folder stays known and later paths are judged
                # against it. Bash's unquoted `cd $X` and PowerShell 7 go to the home instead (measured); that folder
                # is not judged yet, since the working-folder rule would refuse a home outside the allowed roots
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
        if name == 'shopt' and dialect == 'bash' and 'cdable_vars' in values:
            st.cdable = '-s' in values or st.cdable and '-u' not in values
            return
        if name in LITERAL_DECLARERS and dialect == 'bash':
            for arg in args:
                v = arg.value
                if v is None:
                    continue
                if v.startswith(('-', '+')):
                    continue
                m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?=)?(.*)$', v, re.DOTALL)
                if not m:
                    continue
                var = m.group(1)
                exported = name == 'export' or any((a.value or '').startswith('-') and 'x' in (a.value or '')
                                                   for a in args)
                if m.group(2):
                    value = None if m.group(2) == '+=' else m.group(3)
                    inv.assigns.append((var, Arg(arg.raw, value, arg.var_led, arg.quoted), name))
                    st.set_shell(var, value, 'bash', exported=exported)
                elif exported:
                    st.exported.add(var.upper())
                    found, value = st.lookup(var, 'bash')
                    if var in st.shell:
                        st.env[var.upper()] = st.shell[var]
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
            for k, arg in enumerate(args):
                v = arg.value or ''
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
            for k, v in enumerate(values):
                if v == '-v' and k + 1 < len(values) and values[k + 1]:
                    inv.assigns.append((values[k + 1], Arg(values[k + 1], None), 'nonliteral'))
                    st.set_shell(values[k + 1], None, 'bash')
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


MAX_LOOP_PASSES = 64
GLOB = re.compile(r'[*?\[]')


def loop_passes(script) -> list[dict[int, str]]:
    """The passes a script is read in: one per combination of the values its `for` loops over literal words take
    (a loop's command -> its variable's value); none when it has no such loop, or more combinations than the reader
    reads, in which case each loop's variable stays unreadable."""
    loops = []
    for simple in script.commands:
        if getattr(simple, 'loop', None) is None:
            continue
        values = []
        for word in simple.loop[1]:
            text = word.literal()
            if text is None or any(not p.quoted and GLOB.search(p.text) for p in word.parts):
                values = []
                break
            values.append(text)
        if values:
            loops.append((id(simple), values))
    if not loops:
        return []
    passes: list[dict[int, str]] = [{}]
    for key, values in loops:
        passes = [{**choice, key: value} for choice in passes for value in values]
        if len(passes) > MAX_LOOP_PASSES:
            return []
    return passes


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
        found.setdefault(owner, []).append((k, end))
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
    if producer.name == 'tee' or producer.name == 'cat' and all(
            v is not None and (v.startswith('-')) for v in values):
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


def group_feed(commands: list, spans: list, fed_by: tuple, invs: list, depth: int) -> tuple:
    """What a group or subshell piped into a command sends on its stdin: the output of each of its pipelines' last
    stage, in order; literal only when every part of it is."""
    first, end = fed_by
    lasts: dict = {}
    for index in range(first, min(end, len(spans))):
        start, stop = spans[index]
        top = [inv for inv in invs[start:stop] if inv.depth == depth]
        if top:
            lasts[commands[index].pipeline] = top[0]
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
    if path.lower() in NON_PATHS or path.startswith('/dev/') or path.startswith('/proc/'):
        return None
    m = re.match(r'^/([A-Za-z])(/.*)?$', path)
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
    """One reader per reading the call's dialect allows, each holding its invocations and the problems it met."""
    readers: list[Reader] = []
    for reading in ctx.readings:
        reader = Reader(ctx, reading, ctx.unknown)
        reader.bash_whole = ctx.unknown and any(r.reading == 'bash' and not r.problems for r in readers)
        st = State(ctx, reading, ctx.cwd)
        reader.read(text, reading, st, 0, [], [])
        readers.append(reader)
    return readers
