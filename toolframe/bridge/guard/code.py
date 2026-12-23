"""The text an interpreter runs as code, as `protected-folders`' shell arm reads it.

`reading(inv, reader)` answers what an invocation runs as code, when it is an interpreter: its code argument, found
with that interpreter's own option table (python and its family by name pattern, `py`, `ipython`, node, `tsx`,
`ts-node`, bun, deno's `eval`, perl, ruby, php, awk and sed), and the literal text that reaches its stdin, whatever its
arguments: a heredoc, a here-string, or the output of `echo`, `printf`, `cat` or `tee` and of a group or subshell
made of them, piped in directly or through the wrappers and shells the reader opens. The text of a cmd command line
an interpreter runs in is read with it, since cmd hands the interpreter the line as it stands. A part of that text the
reader cannot resolve (a substitution, an unset variable, an unquoted heredoc that expands one), or a word before the
code argument that cannot be read or is an option the table does not know, leaves the code unjudged, and the reading
names it, and so does a program read from a process substitution (`python <(...)`).

`refusals(ctx, inv, reading, tag, skill_script)` answers the reasons the reading gives the rule: the absolute path of
a protected place in any spelling (`/`, `\\`, a code string's doubled backslash, the MSYS `/c/` and `/cygdrive/c/`
forms of a drive that exists, any case), a relative path in a string literal resolved from the call's folder (left
unjudged when that folder is not known, as a relative path operand is), the name of an environment variable whose value lies under a forbidden root
or a protected path in any case, the lookup of one whose value lies only outside the allowed roots in the language's
own syntax (`os.environ[...]`, `getenv(...)`, `process.env.X`, `ENV[...]`, `$ENV{...}`, and `$X`, `${X}` or `%X%`
handed to `os.path.expandvars`; `HOME` and `USERPROFILE` pass there), and each part it could not read, with the forms
that pass for that interpreter. `hidden_code(inv, reader)` answers a word whose value is not known that the shell may
drop or split where it can hide code: in the program position or among a wrapper's words of a call shaped as code,
or between a shell and its code option. The protected places are the arm's own: the forbidden roots, the protected paths and, when
`allowed_roots` is set, everything outside those roots. Two exceptions stay, narrowed to what the shell arm allows: a
skill script under a plugin root that the code runs or reads (`runpy.run_path(...)`, `open(...).read()`), never one it
writes; and the session's copies of the Claude Code registries (the values of `FEEDBACK_TARGETS_FILE` and
`MODEL_MIRRORS_FILE`), read and never written.

The variables are the session's environment with the call's own exported state laid over it: an assignment exported
when it is made, one a later `export`, `declare -x` or `typeset -x` exports, and one made under `set -a`. A name of
one letter counts only in lookup syntax.

What the text does not spell out is not read: a path assembled at run time, an obfuscated text, `~`, or a program
written to a file and then run.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import ntpath
import os
import re
from dataclasses import dataclass, field
from functools import cache

import paths

LITERAL_FEEDS = ('heredoc', 'herestring', 'literal')
REGISTRY_VARIABLES = {'FEEDBACK_TARGETS_FILE': 'feedback-targets.toml', 'MODEL_MIRRORS_FILE': 'model-mirrors.toml'}
# wrappers whose program receives the wrapper's own stdin
STDIN_WRAPPERS = {'package', 'env', '&', 'sudo', 'doas', 'nohup', 'time', 'command', 'exec', 'nice', 'timeout',
                  'stdbuf', 'ionice', 'setsid', 'builtin', 'call', 'coproc', '!', 'winpty', 'watch'}
# python modules whose arguments are code
CODE_MODULES = {'timeit', 'pdb', 'ipython'}

# a drive path in the slash-normalised text, and where it ends: a quote, a separator of code or of the shell
DRIVE = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z]:/')
STOPS = set('\'"`\n\r\t;|&<>(){}[],*?')
# an MSYS drive form, only where a path can start in code (the text's start, a space, a quote or `=`), and followed
# by a name, so that a regular expression such as `/c/g` is not read as a drive
MSYS = re.compile(r'(?<![^\s\'"`=])/(?:cygdrive/)?([A-Za-z])/(?=[\w.$~-]{2,})')
# a variable name looked for in code: two characters at least, a letter after the first, so `_` or `x` is none
WORD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_()]*[A-Za-z][A-Za-z0-9_()]*')


# ---------------------------------------------------------------- each interpreter's options


@dataclass(frozen=True)
class Table:
    """An interpreter's options, as far as the reader needs them to find the code."""
    code_short: str = ''  # letters whose value is code: the rest of the word, or the next word
    code_long: frozenset = frozenset()
    value_short: str = ''  # letters taking a value: the rest of the word, or the next word
    attached_short: str = ''  # letters whose value is the rest of the word only
    digits_short: str = ''  # letters followed by optional octal digits (perl's `-0777`, `-l`)
    flag_short: str = ''
    stop_short: str = ''  # letters after which a module or a script file comes, never code
    value_long: frozenset = frozenset()
    flag_long: frozenset = frozenset()
    flag_long_pattern: str = ''
    stop_long: frozenset = frozenset()
    code_ends: bool = False  # the options end at the code (python's `-c`)
    code_operand: bool = False  # the first operand is the code (deno's `eval`, awk's program)
    code_attached: bool = True  # a code letter takes the rest of its word (`-c<code>`); else only the next word


NODE_VALUE_LONG = frozenset({
    '--require', '--import', '--loader', '--experimental-loader', '--conditions', '--env-file', '--env-file-if-exists',
    '--title', '--input-type', '--max-old-space-size', '--max-semi-space-size', '--stack-size', '--stack-trace-limit',
    '--inspect-port', '--debug-port', '--diagnostic-dir', '--redirect-warnings', '--report-dir', '--report-directory',
    '--report-filename', '--report-signal', '--secure-heap', '--secure-heap-min', '--tls-cipher-list',
    '--tls-keylog', '--dns-result-order', '--heapsnapshot-signal', '--heapsnapshot-near-heap-limit',
    '--heap-prof-dir', '--heap-prof-name', '--heap-prof-interval', '--cpu-prof-dir', '--cpu-prof-name',
    '--cpu-prof-interval', '--openssl-config', '--icu-data-dir', '--unhandled-rejections',
    '--trace-event-categories', '--trace-event-file-pattern', '--watch-path', '--test-reporter',
    '--test-reporter-destination', '--test-name-pattern', '--test-skip-pattern', '--test-concurrency',
    '--test-timeout', '--test-shard', '--localstorage-file', '--disable-warning', '--policy-integrity',
    '--experimental-policy', '--experimental-config-file', '--snapshot-blob', '--run', '--max-http-header-size',
    '--use-largepages', '--v8-pool-size', '--watch-kill-signal'})
NODE_FLAG_PATTERN = (r'^--(?:no-|experimental-|harmony|trace-|inspect|expose-|enable-|disable-|preserve-symlinks|'
                     r'pending-deprecation|throw-deprecation|abort-on-uncaught-exception|frozen-intrinsics|use-|force-|'
                     r'zero-fill-buffers|report-|heap-prof|cpu-prof|watch|test|check|interactive|insecure-http-parser|'
                     r'jitless|deprecation|verify-base-objects|allow-|permission|entry-url|async-context-frame|'
                     r'openssl-|tls-|build-snapshot|completion-bash|prof|perf-|security-revert|node-memory-debug|'
                     r'interpreted-frames-native-stack|max-|addons|global-search-paths|deprecation|help|version)')
NODE = Table(code_short='ep', code_attached=False, code_long=frozenset({'--eval', '--print'}), value_short='rC', flag_short='chiv',
             value_long=NODE_VALUE_LONG, flag_long_pattern=NODE_FLAG_PATTERN)
TS_NODE = Table(code_short='ep', code_attached=False, code_long=frozenset({'--eval', '--print'}), value_short='rCPOID', flag_short='chivTH',
                value_long=NODE_VALUE_LONG | {'--tsconfig', '--project', '--compiler-options', '--compiler',
                                              '--ignore', '--ignore-diagnostics', '--cwd', '--dir', '--scope-dir',
                                              '--compiler-host'},
                flag_long_pattern=NODE_FLAG_PATTERN[:-1] + r'|transpile-only|cwd-mode|esm|swc|skip-|pretty|'
                                                           r'log-error|emit|show-config|files|type-check|script-mode)')
BUN = Table(code_short='ep', code_attached=False, code_long=frozenset({'--eval', '--print'}), value_short='rcdl', flag_short='bihv',
            value_long=frozenset({'--preload', '--cwd', '--env-file', '--config', '--tsconfig-override', '--define',
                                  '--loader', '--port', '--conditions', '--main-fields', '--extension-order',
                                  '--jsx-factory', '--jsx-fragment', '--jsx-import-source', '--jsx-runtime',
                                  '--install', '--origin', '--console-depth', '--max-http-header-size',
                                  '--dns-result-order', '--title', '--fetch-preconnect', '--elide-lines', '--filter',
                                  '--shell', '--unhandled-rejections', '--user-agent', '--require', '--import'}),
            flag_long_pattern=(r'^--(?:no-|smol|hot|watch|bun|silent|if-present|prefer-|expose-gc|revision|version|help|'
                               r'inspect|zero-fill-buffers|throw-deprecation|use-system-ca|experimental-|print|eval)'))
PYTHON_TABLE = Table(code_short='c', code_ends=True, stop_short='m', value_short='WXQ',
                     flag_short='bBdEhiIOPqRsSuvVx?',
                     value_long=frozenset({'--check-hash-based-pycs'}),
                     flag_long=frozenset({'--help', '--version', '--help-env', '--help-xoptions', '--help-all'}))
PERL = Table(code_short='eE', value_short='I', attached_short='ixCdDFmMV', digits_short='0l',
             flag_short='acnpsStTuUvwWXh')
RUBY = Table(code_short='e', value_short='IrCE', attached_short='xFWTKi', digits_short='0',
             flag_short='acdhlnpsSvwyU',
             value_long=frozenset({'--encoding', '--external-encoding', '--internal-encoding', '--backtrace-limit',
                                   '--dump', '--enable', '--disable', '--parser'}),
             flag_long_pattern=r'^--(?:verbose|version|help|copyright|jit|yjit|rjit|disable-|enable-|crash-report)')
PHP = Table(code_short='rRBE', value_short='cdztS', stop_short='fF', flag_short='aehHilmnqsvw',
            code_long=frozenset({'--run', '--process-begin', '--process-code', '--process-end'}),
            value_long=frozenset({'--php-ini', '--define', '--docroot', '--zend-extension', '--rf', '--rc', '--re',
                                  '--ri', '--rz'}),
            stop_long=frozenset({'--file', '--process-file'}),
            flag_long_pattern=(r'^--(?:no-php-ini|no-header|info|modules|version|interactive|syntax-check|strip|'
                               r'hide-args|ini|help|syntax-highlight)'))
DENO_EVAL = Table(code_operand=True, value_short='cL', flag_short='Aqpr',
                  value_long=frozenset({'--ext', '--location', '--seed', '--cert', '--config', '--import-map',
                                        '--log-level', '--conditions', '--preload', '--require'}),
                  flag_long_pattern=(r'^--(?:allow-|deny-|unstable|no-|print|quiet|check|cached-only|frozen|'
                                     r'node-modules-dir|reload|vendor|inspect|strace-ops|v8-flags|env-file|lock|watch|'
                                     r'unsafely-ignore-certificate-errors)'))
AWK = Table(code_short='e', code_operand=True, value_short='Fvil', stop_short='fE', attached_short='dDLop',
            flag_short='bcCghMnNOPrsStVyZ',
            code_long=frozenset({'--source'}),
            value_long=frozenset({'--field-separator', '--assign', '--include', '--load'}),
            stop_long=frozenset({'--file', '--exec'}),
            flag_long_pattern=r'^--(?:characters-as-bytes|traditional|copyright|dump-variables|debug|gen-pot|help|'
                              r'lint|bignum|use-lc-numeric|non-decimal-data|optimize|profile|pretty-print|posix|'
                              r're-interval|no-optimize|sandbox|lint-old|version|csv)')
SED = Table(code_short='e', code_operand=True, value_short='l', attached_short='i', stop_short='f',
            flag_short='nErszub',
            code_long=frozenset({'--expression'}), value_long=frozenset({'--line-length'}),
            stop_long=frozenset({'--file'}),
            flag_long_pattern=(r'^--(?:quiet|silent|regexp-extended|separate|null-data|unbuffered|posix|debug|sandbox|'
                               r'follow-symlinks|binary|in-place|help|version)'))

PYTHON_NAME = re.compile(r'^(?:python|pypy|graalpy|micropython|jython)(?:\d+(?:\.\d+)*)?(?:t|w|tw|d|-dbg)?$'
                         r'|^pyw?$')
FAMILIES = [
    (PYTHON_NAME, 'python'),
    (re.compile(r'^ipython\d*$'), 'ipython'),
    (re.compile(r'^(?:node(?:js)?\d*|tsx)$'), 'node'),
    (re.compile(r'^ts-node(?:-esm)?$'), 'ts-node'),
    (re.compile(r'^bun$'), 'bun'),
    (re.compile(r'^deno$'), 'deno'),
    (re.compile(r'^perl(?:\d+(?:\.\d+)*)?$'), 'perl'),
    (re.compile(r'^ruby(?:\d+(?:\.\d+)*)?$'), 'ruby'),
    (re.compile(r'^php(?:\d+(?:\.\d+)*)?(?:-cli)?$'), 'php'),
    (re.compile(r'^(?:g|m|n|busybox-)?awk$'), 'awk'),
    (re.compile(r'^g?sed$'), 'sed'),
]
TABLES = {'python': PYTHON_TABLE, 'node': NODE, 'ts-node': TS_NODE, 'bun': BUN, 'perl': PERL, 'ruby': RUBY,
          'php': PHP, 'awk': AWK, 'sed': SED}
# a lookup of these passes unless their value lies under a forbidden root or a protected path
HOME_VARIABLES = {'HOME', 'USERPROFILE'}
# each family's forms that pass: a quoted heredoc on stdin, and the value given as an argument to the code
WAYS_OUT = {
    'python': ("{p} - <<'EOF'", "{p} -c '...' \"<value>\""),
    'ipython': (None, "{p} -c '...' \"<value>\""),
    'node': ("{p} - <<'EOF'", "{p} -e '...' \"<value>\""),
    'ts-node': (None, "{p} -e '...' \"<value>\""),
    'bun': (None, "{p} -e '...' \"<value>\""),
    'deno': (None, "{p} eval '...' \"<value>\""),
    'perl': ("{p} - <<'EOF'", "{p} -e '...' \"<value>\""),
    'ruby': ("{p} - <<'EOF'", "{p} -e '...' \"<value>\""),
    'php': (None, "{p} -r '...' \"<value>\""),
    'awk': (None, "{p} -v name=\"<value>\" '...'"),
    'sed': (None, None),
}


def ways_out(program: str | None, fam: str) -> tuple[str | None, str | None]:
    heredoc, argument = WAYS_OUT.get(fam, (None, None))
    return (heredoc.format(p=program) if heredoc else None, argument.format(p=program) if argument else None)


def family(name: str | None) -> str | None:
    if not name:
        return None
    for pattern, fam in FAMILIES:
        if pattern.match(name):
            return fam
    return None


def is_interpreter(name: str | None) -> bool:
    return family(name) is not None


# ---------------------------------------------------------------- what an invocation runs as code


@dataclass
class Reading:
    family: str
    texts: list[tuple[str, str]] = field(default_factory=list)  # (text, 'code' or 'sed')
    unread: list[tuple[str, str]] = field(default_factory=list)  # (kind, what): 'part', 'word' or 'option'


@dataclass
class Scan:
    codes: list = field(default_factory=list)  # the code arguments: (Arg or None, text)
    over: list = field(default_factory=list)  # words read as code because what they are is not known
    murky: tuple[str, str] | None = None  # ('word' | 'option', what) before the code
    murky_before_code: bool = False
    stdin_program: bool = False
    module: str | None = None


def reading(inv, reader) -> Reading | None:
    """What this invocation runs as code, as far as it can be read; None for a program that is no interpreter."""
    fam = family(inv.name)
    if fam is None:
        return None
    args = list(inv.args)
    out = Reading(fam)
    if fam == 'ipython':
        scan = Scan(over=args, stdin_program=not args)
    elif fam == 'deno':
        if not args or args[0].value != 'eval':
            return None
        scan = scan_options(args[1:], DENO_EVAL)
    else:
        scan = scan_options(args, TABLES[fam])
    mode = 'sed' if fam == 'sed' else 'code'
    for arg, text in scan.codes:
        if arg is not None:
            text = arg.value if arg.value is not None else arg.raw
            out.unread += [('part', u) for u in arg.unread] or ([('part', arg.raw)] if arg.value is None else [])
        out.texts.append((text, mode))
    for arg in scan.over:
        out.texts.append((arg.value if arg.value is not None else arg.raw, mode))
    if scan.murky is not None and scan.murky_before_code:
        out.unread.append(scan.murky)
    holder = stdin_holder(inv, reader)
    if holder is not None and fam not in ('sed', 'awk'):  # their stdin is data, never the program
        text = holder.stdin_text if holder.stdin_text is not None else holder.stdin_partial
        if text:
            out.texts.append((text, mode))
        program = scan.stdin_program or bool(scan.codes)
        if program and (holder.stdin_unread or holder.stdin in LITERAL_FEEDS and holder.stdin_text is None):
            out.unread += [('part', u) for u in holder.stdin_unread] or [('part', 'the text fed on stdin')]
    if inv.dialect == 'cmd' and inv.cmd_line and (scan.codes or scan.murky is not None):
        # cmd hands the interpreter its line as it stands, so code its own reading splits is read whole there
        out.texts.append((inv.cmd_line, mode))
    return out


def word_problem(arg) -> tuple[str, str] | None:
    if arg.value is None or arg.unread:
        return ('word', arg.unread[0] if arg.unread else arg.raw)
    return None


def scan_options(args: list, table: Table) -> Scan:
    """The code arguments, found with the interpreter's option table; a word that cannot be read or an option the
    table does not know makes the rest unknown, and every later word is then read as code."""
    scan = Scan()
    k = 0
    n = len(args)
    while k < n:
        arg = args[k]
        if arg.piped and not scan.codes and not table.code_operand:
            # the program read from a process substitution (`python <(...)`): its text is not known
            scan.murky = ('part', arg.unread[0] if arg.unread else arg.raw)
            scan.murky_before_code = True
            return scan
        problem = word_problem(arg)
        if problem is not None:
            return murky(scan, problem, args[k + 1:], table)
        v = arg.value
        if v == '-':
            scan.stdin_program = True
            return scan
        if v == '--':
            rest = args[k + 1:]
            if not rest or rest[0].value == '-':
                scan.stdin_program = not scan.codes
            elif table.code_operand and not scan.codes:
                scan.codes.append((rest[0], ''))
            return scan
        if v.startswith('--'):
            name, eq, attached = v.partition('=')
            if name in table.code_long:
                if eq:
                    scan.codes.append((None, attached))
                    k += 1
                elif k + 1 < n:
                    scan.codes.append((args[k + 1], ''))
                    k += 2
                else:
                    k += 1
                if table.code_ends:
                    return scan
                continue
            if name in table.stop_long:
                return scan
            if name in table.value_long:
                k += 1 if eq else 2
                continue
            if eq or name in table.flag_long or table.flag_long_pattern and re.match(table.flag_long_pattern, name):
                k += 1
                continue
            return murky(scan, ('option', v), args[k + 1:], table)
        if v.startswith('-') and len(v) > 1:
            letters = v[1:]
            step = 1
            j = 0
            while j < len(letters):
                ch = letters[j]
                rest = letters[j + 1:]
                if ch in table.code_short:
                    if rest and not table.code_attached:
                        if any(c not in table.code_short for c in rest):
                            return murky(scan, ('option', v), args[k + 1:], table)
                        rest = ''  # `-pe`: print and eval, the code the next word
                    if rest:
                        scan.codes.append((None, rest))
                    elif k + 1 < n:
                        scan.codes.append((args[k + 1], ''))
                        step = 2
                    break
                if ch in table.stop_short:
                    if ch == 'm' and table is PYTHON_TABLE:
                        module = rest or (args[k + 1].value if k + 1 < n else None)
                        after = args[k + 1:] if rest else args[k + 2:]
                        if (module or '').lower() in CODE_MODULES:
                            scan.over += after
                    return scan
                if ch in table.value_short:
                    if not rest:
                        step = 2
                    break
                if ch in table.attached_short:
                    break
                if ch in table.digits_short:
                    j += 1
                    if ch == '0' and j < len(letters) and letters[j] in 'xX':
                        j += 1
                        while j < len(letters) and letters[j] in '0123456789abcdefABCDEF':
                            j += 1
                    while j < len(letters) and letters[j] in '01234567':
                        j += 1
                    continue
                if ch in table.flag_short:
                    j += 1
                    continue
                return murky(scan, ('option', '-' + ch if len(letters) > 1 else v), args[k + 1:], table)
            k += step
            if scan.codes and table.code_ends:
                return scan
            continue
        # an operand: the code itself, or a script file, after which come its own arguments
        if table.code_operand and not scan.codes:
            scan.codes.append((arg, ''))
        elif v in ('/dev/stdin', 'CON', 'con') and not scan.codes:
            scan.stdin_program = True
        return scan
    scan.stdin_program = not scan.codes and not table.code_operand
    return scan


def murky(scan: Scan, problem: tuple[str, str], rest: list, table: Table) -> Scan:
    """The rest of the words, once one of them is not understood: each is read as code, and the problem counts when a
    code option follows, since the code cannot then be told apart."""
    scan.murky = problem
    scan.over += rest
    short = re.compile(rf'^-[A-Za-z]*[{re.escape(table.code_short)}]') if table.code_short else None
    for arg in rest:
        v = arg.value or ''
        if v.split('=', 1)[0] in table.code_long or short is not None and short.match(v) and not v.startswith('--'):
            scan.murky_before_code = True
    if table.code_operand and not scan.codes:
        scan.murky_before_code = True
    return scan


def stdin_holder(inv, reader):
    """The invocation whose stdin this one reads: itself, or the wrapper it runs inside when it hands its stdin on;
    None when nothing reaches its stdin that the reader holds."""
    current = inv
    for _ in range(16):
        if current.stdin is not None:
            return current
        if reader is None or current.depth == 0:
            return None
        parent = wrapper_of(current, reader)
        if parent is None:
            return None
        current = parent
    return None


def wrapper_of(inv, reader):
    """The wrapper invocation this one runs inside, when it hands its stdin on."""
    invs = reader.invs
    at = next((k for k, other in enumerate(invs) if other is inv), None)
    if at is None:
        return None
    for other in reversed(invs[:at]):
        if other.depth == inv.depth - 1 and other.pipeline is inv.pipeline and other.stage == inv.stage \
                and inv.via == other.via + [other.name]:
            return other if other.wrapper in STDIN_WRAPPERS else None
    return None


# ---------------------------------------------------------------- a word the shell may drop or split, before the code

SHELL_NAMES = {'bash', 'sh', 'zsh', 'dash', 'ksh', 'pwsh', 'powershell', 'cmd'}


def code_flag(value: str | None) -> bool:
    """Whether a word is an option whose value is code, in the shape interpreters and shells share: `-c`, `-e`, a
    short bundle ending in one (`-pe`, `-Ic`), `--eval`, `--print`, `-Command` and its prefixes, cmd's `/c` and `/k`."""
    if value is None:
        return False
    low = value.lower()
    if low in ('/c', '//c', '/k', '//k', '--eval', '--print', '--command') or low.startswith(('--eval=', '--print=')):
        return True
    return bool(re.fullmatch(r'-[a-z]{0,3}[ce]', low) or re.fullmatch(r'-co(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?', low))


def hidden_code(inv, reader) -> str | None:
    """The word whose value is not known that the shell may drop or split where it can hide code: in the program
    position, or among a wrapper's words, of a call shaped as code (a code option, or literal text on its stdin);
    or between a shell and its code option. None when there is none."""
    if inv.lead is not None:
        holder = stdin_holder(inv, reader)
        if any(code_flag(a.value) for a in inv.args) or holder is not None and holder.stdin in LITERAL_FEEDS:
            return inv.lead
    if inv.name in SHELL_NAMES:
        skip = False
        for arg in inv.args:
            if arg.fields_unknown:
                return None if skip else arg.unread[0] if arg.unread else arg.raw
            value = arg.value or ''
            if skip:
                skip = False
                continue
            if code_flag(value):
                return None
            if not value.startswith(('-', '+', '/')):
                return None  # a script operand: the words after it are its own arguments
            skip = bool(re.fullmatch(r'[-+][A-Za-z]*[oO]', value))  # `-o pipefail`, `-O extglob`
    return None


def hidden_reason(tag: str, what: str) -> str:
    return (f'{tag} the word {what} before the code this command runs cannot be read, and the shell may drop it or '
            f'split it into several words, so the guard cannot tell which program runs or which word is the code: '
            f'write the word out, or give its variable a literal value earlier in the same command '
            f'(NAME=value; ... $NAME)')


# ---------------------------------------------------------------- what the rule refuses in it


@cache
def drive_exists(letter: str) -> bool:
    return os.path.exists(f'{letter.upper()}:\\')


def normalised(text: str) -> str:
    """The text with every run of slashes and backslashes written `/` and each MSYS drive form as its drive, when
    that drive exists on the machine (`/v/api/users` is a URL path where there is no `V:`)."""
    text = re.sub(r'[\\/]+', '/', text)
    return MSYS.sub(lambda m: m.group(1) + ':/' if drive_exists(m.group(1)) else m.group(0), text)


def drive_spans(flat: str) -> list[tuple[int, int, str]]:
    """Each absolute drive path the slash-normalised text spells, from its drive to the first quote or code
    separator: (start, end, spelling)."""
    found = []
    for m in DRIVE.finditer(flat):
        end = m.end()
        while end < len(flat) and flat[end] not in STOPS:
            end += 1
        spelt = flat[m.start():end].rstrip(' .')
        found.append((m.start(), m.start() + len(spelt), spelt))
    return found


# a string literal that spells a relative path: two segments at least, joined by `/` in the slash-normalised text
RELATIVE = re.compile(r'''(?<![\w])(?:[rRbBuUfF]{1,2})?(['"`])([\w.-]+(?:/[\w.-]+)+/?)\1''')


def relative_spans(flat: str) -> list[tuple[int, int, str]]:
    """Each relative path a string literal of the slash-normalised text spells: (start, end, spelling)."""
    return [(m.start(2), m.end(2), m.group(2)) for m in RELATIVE.finditer(flat)]


def where(ctx, path: str) -> str | None:
    """Which protected place a canonical path lies in, in words; None when it lies in none. A drive's root alone
    names no file outside the roots."""
    if ctx.under_forbidden(path):
        return 'a forbidden root'
    if ctx.under_protected(path):
        return 'a protected path'
    if ctx.outside_allowed(path) and ntpath.splitdrive(path)[1].strip('\\/'):
        return 'outside the allowed roots'
    return None


QUOTE = r'''(?:[rRbBuUfF]{1,2})?(['"`])'''
READ_FORMS = [
    # open(<p>).read(), open(<p>, 'rb').readlines(), with open(<p>) as f
    (r'open\(\s*$', (r'''^\s*(?:,\s*(?:mode\s*=\s*)?['"]r[bt]?['"]\s*)?(?:,\s*encoding\s*=\s*['"][\w-]+['"]\s*)?\)\s*'''
                     r'(?:\.\s*read(?:lines)?\s*\(|as\b)')),
    # tomllib.load(open(<p>, 'rb')), json.load(open(<p>))
    (r'load\(\s*open\(\s*$', r'''^\s*(?:,\s*(?:mode\s*=\s*)?['"]r[bt]?['"]\s*)?\)\s*\)'''),
    (r'Path\(\s*$', r'^\s*\)\s*\.\s*read_(?:text|bytes)\s*\('),
    # an options object with a `flag` may open the file for writing (`{flag: 'w'}` empties it)
    (r'readFileSync\(\s*$', r'''^\s*(?:,\s*['"][\w-]+['"]\s*|,\s*\{(?![^}]*\bflag\b)[^}]*\}\s*)?\)'''),
    (r'(?:File\.read|file_get_contents)\(\s*$', r'^\s*\)'),
]
RUN_FORMS = [
    (r'run_path\(\s*$', r'^\s*[,)]'),
    (r'require\(\s*$', r'^\s*\)'),
]


def in_context(flat: str, start: int, end: int, forms: list, quoted: bool) -> bool:
    """Whether the token at flat[start:end] is the operand of one of the forms, alone in its call."""
    before, after = flat[:start], flat[end:]
    if quoted:
        m = re.search(QUOTE + r'$', before)
        if m is None or not after.startswith(m.group(1)):
            return False
        before, after = before[:m.start()], after[1:]
    return any(re.search(pre, before) and re.match(post, after) for pre, post in forms)


def registry_copies(ctx) -> dict[str, str]:
    """The session's copies of the Claude Code registries: canonical path -> the variable naming it."""
    cached = getattr(ctx, 'registry_copies', None)
    if cached is not None:
        return cached
    found: dict[str, str] = {}
    homes = claude_homes(ctx)
    for key, name in REGISTRY_VARIABLES.items():
        value = next((v for k, v in ctx.environ.items() if k.upper() == key), None)
        if not isinstance(value, str) or ntpath.basename(value).lower() != name:
            continue
        path = ctx.canon(value, ctx.cwd)['path']
        if path and not ctx.under_forbidden(path) and not ctx.under_protected(path) and \
                not any(paths.inside(path, home) for home in homes):
            found[path] = key
    ctx.registry_copies = found
    return found


def claude_homes(ctx) -> list[str]:
    homes = [ctx.environ.get('CLAUDE_CONFIG_DIR')]
    for key in ('HOME', 'USERPROFILE'):
        if ctx.environ.get(key):
            homes.append(ntpath.join(ctx.environ[key], '.claude'))
    found = []
    for home in homes:
        if isinstance(home, str) and home:
            answer = ctx.canon(home, ctx.cwd)
            if answer['path']:
                found.append(answer['path'])
    return found


def excepted(ctx, inv, path: str, flat: str, start: int, end: int, skill_script) -> bool:
    """The arm's exceptions in code: a skill script the code runs or reads, and a registry copy it reads."""
    if ctx.in_zone(path) and skill_script(inv, 'script', path, ctx) and \
            in_context(flat, start, end, READ_FORMS + RUN_FORMS, quoted=True):
        return True
    return path in registry_copies(ctx) and in_context(flat, start, end, READ_FORMS, quoted=True)


def protected_variables(ctx, inv=None) -> dict[str, tuple[str, bool]]:
    """The variables the interpreter's environment holds whose value is one absolute path lying in a protected
    place: name -> (where, strong), strong when the place is a forbidden root or a protected path rather than only
    outside the allowed roots. They are the session's, with what the call itself exported laid over them (`export D`
    after `D=...`, `declare -x D`, an assignment under `set -a`)."""
    session = getattr(ctx, 'protected_variables', None)
    if session is None:
        session = {key: found for key, value in ctx.environ.items()
                   if (found := protected_value(ctx, key, value)) is not None}
        ctx.protected_variables = session
    exported = getattr(inv, 'exported', None) or {}
    if not exported:
        return session
    merged = {key: found for key, found in session.items() if key.upper() not in exported}
    for key, value in exported.items():
        found = protected_value(ctx, key, normalised(value) if isinstance(value, str) else value)
        if found is not None:
            merged[key] = found
    return merged


def protected_value(ctx, key: str, value) -> tuple[str, bool] | None:
    if not isinstance(value, str) or ';' in value or not re.match(r'^(?:[A-Za-z]:[\\/]|\\\\\?\\[A-Za-z]:)', value):
        return None
    path = ctx.canon(value, ctx.cwd)['path']
    if not path:
        return None
    place = where(ctx, path)
    return (place, place != 'outside the allowed roots') if place else None


def lookups(key: str, shell_style: bool) -> re.Pattern:
    """The lookup syntax of a variable in code, the name in any case: the language's own (`os.environ[...]`,
    `getenv(...)`, `process.env.X`, `ENV[...]`, `$ENV{...}`), and `$X`, `${X}` and `%X%` only where the code hands
    text to something that expands them (Python's `os.path.expandvars`); in Python or JavaScript string text they are
    only text."""
    n = re.escape(key)
    q = r'''['"`]'''
    end = r'(?![A-Za-z0-9_])'
    forms = [
        rf'(?:os\s*\.\s*)?environb?\s*(?:\[\s*b?{q}|\.\s*get\s*\(\s*b?{q}){n}{q}\s*[\])]?',
        rf'(?:os\s*\.\s*)?getenvb?\s*\(\s*b?{q}{n}{q}\s*\)?',
        rf'(?:(?:process|Deno|Bun)\s*\.\s*)?env\s*(?:\[\s*{q}|\.\s*(?:get|fetch)\s*\(\s*{q}){n}{q}\s*[\])]?',
        rf'(?:(?:process|Bun|import\.meta)\s*\.\s*)?env\s*\.\s*{n}{end}',
        rf'\$ENV\s*\{{\s*{q}?{n}{q}?\s*\}}',
    ]
    if shell_style:
        forms += [rf'%{n}%', rf'\$\{{?{n}{end}']
    return re.compile('(?i:' + '|'.join(f'(?:{f})' for f in forms) + ')')


def variable_hits(flat: str, key: str, strong: bool, shell_style: bool) -> list[tuple[int, int]]:
    """Where the text names the variable: as a word in any case when strong, else by its lookup syntax only."""
    if strong:
        word = re.compile(rf'(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])', re.IGNORECASE)
        return [m.span() for m in word.finditer(flat)]
    return [m.span() for m in lookups(key, shell_style).finditer(flat)]


# sed reads or writes a file only through its `r`, `R`, `w` and `W` commands (and the `w` flag); `e` runs a command
SED_FILE = re.compile(r'(?:^|[;\n{}!/$\d]|\A)\s*[rRwWe]\s*$')
SED_RUNS = re.compile(r'(?:^|[;\n{}!/\s])e(?:\s|$)|/[gpiImM0-9]*e[gpiImM0-9]*(?:\s|;|$)')


def sed_reaches(flat: str, start: int) -> bool:
    line = flat[:start].rsplit('\n', 1)[-1]
    return bool(SED_FILE.search(line)) or bool(SED_RUNS.search(flat))


def refusals(ctx, inv, found: Reading, tag: str, skill_script) -> list[str]:
    """The reasons the code gives `protected-folders`, each naming what it matched."""
    reasons: list[str] = []
    program = inv.name
    # what could not be read comes first: the call's one text names it and the form that passes
    heredoc, argument = ways_out(program, found.family)
    way_out = ', or '.join(filter(None, [f'give the code in a quoted heredoc ({heredoc})' if heredoc else None,
                                        f'pass the value as an argument ({argument})' if argument else None]))
    way_out = way_out or 'write the value out in the script'
    for kind, what in found.unread:
        if kind == 'part':
            reasons.append(f'{tag} the code {program} runs holds {what}, which the guard cannot read, so the code '
                           f'cannot be judged: {way_out}')
        elif kind == 'word':
            reasons.append(f'{tag} the word {what} before the code {program} runs cannot be read, so the guard cannot '
                           f'tell which word is the code: write the word out, or {way_out}')
        else:
            reasons.append(f'{tag} the option {what} before the code {program} runs is not one the guard knows, so it '
                           f'cannot tell which word is the code: drop the option'
                           + (f', or give the code in a quoted heredoc ({heredoc})' if heredoc else ''))
    copies = registry_copies(ctx)
    for text, mode in found.texts:
        flat = normalised(text)
        for start, end, spelt in drive_spans(flat):
            if mode == 'sed' and not sed_reaches(flat, start):
                continue
            path = ctx.canon(spelt.replace('/', '\\'), inv.cwd or ctx.cwd)['path']
            if not path or excepted(ctx, inv, path, flat, start, end, skill_script):
                continue
            place = where(ctx, path)
            if place:
                reasons.append(f'{tag} the code {program} runs names the path {spelt}, which lies in a protected '
                               f'folder ({place}): the model may neither read nor write there')
        if mode == 'sed':
            continue
        # a relative path in a string literal is resolved from the call's folder; from a folder the reader cannot
        # tell it is left unjudged, as a relative operand of `cat` is
        for start, end, spelt in relative_spans(flat) if inv.cwd is not None else ():
            path = ctx.canon(spelt.replace('/', '\\'), inv.cwd)['path']
            if not path or excepted(ctx, inv, path, flat, start, end, skill_script):
                continue
            place = where(ctx, path)
            if place:
                reasons.append(f'{tag} the code {program} runs names the relative path {spelt}, which from the '
                               f'folder {inv.cwd} lies in a protected folder ({place}): the model may neither read '
                               f'nor write there')
        shell_style = found.family in ('python', 'ipython') and 'expandvars' in flat
        for key, (place, strong) in protected_variables(ctx, inv).items():
            if not strong and key.upper() in HOME_VARIABLES:
                continue  # the home a session runs in, as `expanduser('~')` gives it
            registry = key.upper() in REGISTRY_VARIABLES and any(v == key for v in copies.values())
            # a short name such as `D` or `_` is an ordinary word in code: only its lookup counts
            for start, end in variable_hits(flat, key, strong and bool(WORD_NAME.fullmatch(key)), shell_style):
                if registry and in_context(flat, start, end, READ_FORMS, quoted=False):
                    continue
                reasons.append(f'{tag} the code {program} runs names the variable {key}, whose value lies in a '
                               f'protected folder ({place}): the model may neither read nor write there')
                break
    return reasons
