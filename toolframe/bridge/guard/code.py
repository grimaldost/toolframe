"""The text an interpreter runs as code, as `protected-folders`' shell arm reads it.

`code_texts(inv, reader)` answers the texts an invocation runs as code: an interpreter's code argument (`python -c`,
`py -c`, `node -e`, `-p`, `--eval` and `--print`, `perl -e` and `-E`, `ruby -e`, `php -r`, `-R`, `-B` and `-E`, `deno
eval`, `bun -e`, `-p`, `--eval` and `--print`), and the code that reaches an interpreter on stdin when it is given
no script (a heredoc, a here-string, literal text piped in by `echo` or `printf`), including the stdin of a wrapper
the reader opened around it (`uv run`, `env`, `timeout`, `nohup` and the other prefixes, the package runners).

`refusals(ctx, inv, texts)` answers the reasons that text gives the rule: the absolute path of a protected place in
any spelling (`/`, `\\`, a code string's doubled backslash, the MSYS `/c/` form, any case), and the name of an
environment variable whose value lies in a protected place, the set read from the session's environment and the
protected places, never from a fixed list. The protected places are the arm's own: the forbidden roots, the protected
paths and, when `allowed_roots` is set, everything outside those roots. The arm's exceptions stay: a skill script
under a plugin root, and the copies of the Claude Code registries (`feedback-targets.toml`, `model-mirrors.toml`)
outside the Claude homes.

What the text does not spell out is not read: a path assembled at run time, an obfuscated text, a relative path, or
a program written to a file and then run.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import ntpath
import re

import paths

PYTHON = re.compile(r'^(?:python(?:\d+(?:\.\d+)*)?w?|py|pyw|pypy\d*)$')
CODE_INTERPRETERS = {'node', 'nodejs', 'perl', 'ruby', 'php', 'deno', 'bun'}
# wrappers whose program receives the wrapper's own stdin
STDIN_WRAPPERS = {'package', 'env', '&', 'sudo', 'doas', 'nohup', 'time', 'command', 'exec', 'nice', 'timeout',
                  'stdbuf', 'ionice', 'setsid', 'builtin', 'call', 'coproc', '!'}
REGISTRIES = ('feedback-targets.toml', 'model-mirrors.toml')
# a drive path in the slash-normalised text, and where it ends: a quote, a separator of code or of the shell
DRIVE = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z]:/')
STOPS = set('\'"`\n\r\t;|&<>(){}[],*?')
# an MSYS drive form, only where a path can start in code (the text's start, a space, a quote or `=`), and followed
# by a name, so that a regular expression such as `/c/g` is not read as a drive
MSYS = re.compile(r'(?<![^\s\'"`=])/([A-Za-z])/(?=[\w.$~-]{2,})')

# a variable name looked for in code: two characters at least, a letter after the first, so `_` or `x` is none
WORD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_()]*[A-Za-z][A-Za-z0-9_()]*')

NODE_VALUES = {'-r', '--require', '--import', '--loader', '--experimental-loader', '-C', '--conditions', '--env-file',
               '--title', '--input-type'}
NODE_CODE = {'-e', '--eval', '-p', '--print'}
BUN_CODE = {'-e', '--eval', '-p', '--print'}


def is_interpreter(name: str | None) -> bool:
    return bool(name) and (PYTHON.match(name) is not None or name in CODE_INTERPRETERS)


# ---------------------------------------------------------------- the code an invocation runs


def code_texts(inv, reader) -> list[str]:
    """The texts this invocation runs as code, as far as they can be read; empty for any other program."""
    name = inv.name
    if not is_interpreter(name):
        return []
    values = [a.value for a in inv.args]
    raws = [a.raw for a in inv.args]
    if PYTHON.match(name):
        codes, stdin = python_code(values)
    elif name in ('node', 'nodejs'):
        codes, stdin = flag_code(values, NODE_CODE, NODE_VALUES, bundle='ep')
    elif name == 'bun':
        codes, stdin = flag_code(values, BUN_CODE, set(), bundle='')
        stdin = False
    elif name == 'deno':
        codes, stdin = deno_code(values), False
    elif name == 'perl':
        codes, stdin = letter_code(values, 'eE', attached='IMmiFCxdD', separate='')
    elif name == 'ruby':
        codes, stdin = letter_code(values, 'e', attached='IrCEFxWTK', separate='IrCEF')
    else:  # php
        codes, stdin = letter_code(values, 'rRBE', attached='cdzt', separate='cdzt', script_flag='f')
    texts = [raws[k] if code is None else code for k, code in codes]
    if stdin:
        fed = stdin_text(inv, reader)
        if fed is not None:
            texts.append(fed)
    return texts


def python_code(values: list) -> tuple[list[tuple[int, str | None]], bool]:
    """Python's `-c` text (bundled, attached or the next word) and whether it reads its program from stdin."""
    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            return [], False
        if v == '-':
            return [], True
        if v == '--':
            return [], k + 1 >= len(values) or values[k + 1] == '-'
        if v.startswith('--'):
            k += 1
            continue
        if v.startswith('-') and len(v) > 1:
            letters = v[1:]
            step = 1
            for j, ch in enumerate(letters):
                if ch == 'c':
                    rest = letters[j + 1:]
                    if rest:
                        return [(k, rest)], False
                    return ([(k + 1, values[k + 1])] if k + 1 < len(values) else []), False
                if ch == 'm':
                    return [], False
                if ch in 'WXQ':
                    if not letters[j + 1:]:
                        step = 2
                    break
            k += step
            continue
        return [], False  # a script operand
    return [], True


def flag_code(values: list, code_flags: set, value_flags: set, bundle: str) -> tuple[list, bool]:
    """A program whose code follows a flag (`node -e`, `bun --eval`, `--eval=...`), and whether it reads stdin."""
    codes: list[tuple[int, str | None]] = []
    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            return codes, False
        if v == '-':
            return codes, not codes
        if v == '--':
            return codes, not codes and k + 1 >= len(values)
        name, eq, attached = v.partition('=')
        if name in code_flags:
            if eq:
                codes.append((k, attached))
                k += 1
            else:
                codes.append((k + 1, values[k + 1] if k + 1 < len(values) else ''))
                k += 2
            continue
        if bundle and re.fullmatch(rf'-[A-Za-z]*[{bundle}]', v):
            codes.append((k + 1, values[k + 1] if k + 1 < len(values) else ''))
            k += 2
            continue
        if v.startswith('-'):
            k += 2 if v in value_flags else 1
            continue
        return codes, False  # a script operand
    return codes, not codes


def letter_code(values: list, code_letters: str, attached: str, separate: str,
                script_flag: str = '') -> tuple[list, bool]:
    """A program whose code follows a one-letter switch, bundled or not (`perl -le '...'`, `ruby -e`, `php -r`), any
    number of times, and whether it reads its program from stdin."""
    codes: list[tuple[int, str | None]] = []
    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            return codes, False
        if v == '-':
            return codes, not codes
        if v == '--':
            break
        if v.startswith('-') and len(v) > 1 and not v.startswith('--'):
            letters = v[1:]
            step = 1
            for j, ch in enumerate(letters):
                rest = letters[j + 1:]
                if ch in code_letters:
                    if rest:
                        codes.append((k, rest))
                    else:
                        codes.append((k + 1, values[k + 1] if k + 1 < len(values) else ''))
                        step = 2
                    break
                if script_flag and ch == script_flag:
                    return codes, False
                if ch in attached:
                    if not rest and ch in separate:
                        step = 2
                    break
            k += step
            continue
        if v.startswith('--'):
            k += 1
            continue
        return codes, False  # a script operand, or the files a code argument reads
    return codes, not codes and k >= len(values)


def deno_code(values: list) -> list[tuple[int, str | None]]:
    """`deno eval [options] <code>`: the first word after the options."""
    if not values or values[0] != 'eval':
        return []
    for k, v in enumerate(values[1:], 1):
        if v is None:
            return [(k, None)]
        if v.startswith('-'):
            continue
        return [(k, v)]
    return []


def stdin_text(inv, reader) -> str | None:
    """What reaches this invocation on stdin when it is code the reader holds: its own heredoc, here-string or piped
    literal, or that of the wrapper it runs inside."""
    current = inv
    for _ in range(16):
        if current.stdin in ('heredoc', 'herestring', 'literal'):
            return current.stdin_text
        if current.stdin is not None or reader is None or current.depth == 0:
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


# ---------------------------------------------------------------- what the rule refuses in it


def normalised(text: str) -> str:
    """The text with every run of slashes and backslashes written `/` and each MSYS drive form as its drive."""
    text = re.sub(r'[\\/]+', '/', text)
    return MSYS.sub(lambda m: m.group(1) + ':/', text)


def drive_paths(text: str) -> list[str]:
    """Each absolute drive path the text spells, from its drive to the first quote or code separator."""
    found = []
    flat = normalised(text)
    for m in DRIVE.finditer(flat):
        end = m.end()
        while end < len(flat) and flat[end] not in STOPS:
            end += 1
        found.append(flat[m.start():end].rstrip(' .'))
    return found


def where(ctx, path: str) -> str | None:
    """Which protected place a canonical path lies in, in words; None when it lies in none."""
    if ctx.under_forbidden(path):
        return 'a forbidden root'
    if ctx.under_protected(path):
        return 'a protected path'
    if ctx.outside_allowed(path):
        return 'outside the allowed roots'
    return None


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


def excepted(ctx, inv, path: str, skill_script) -> bool:
    """The arm's exceptions: a skill script under a plugin root, and a registry copy outside the Claude homes."""
    if ctx.in_zone(path) and skill_script(inv, 'script', path, ctx):
        return True
    if ntpath.basename(path).lower() in REGISTRIES and not ctx.under_forbidden(path) and \
            not ctx.under_protected(path):
        if not hasattr(ctx, 'claude_home_paths'):
            ctx.claude_home_paths = claude_homes(ctx)
        return not any(paths.inside(path, home) for home in ctx.claude_home_paths)
    return False


def protected_variables(ctx, inv, skill_script) -> dict[str, tuple[str, str]]:
    """The session's variables whose value is one absolute path lying in a protected place: name -> (path, where)."""
    cached = getattr(ctx, 'protected_variables', None)
    if cached is not None:
        return cached
    found: dict[str, tuple[str, str]] = {}
    for key, value in ctx.environ.items():
        if not isinstance(value, str) or ';' in value or not re.match(r'^(?:[A-Za-z]:[\\/]|\\\\\?\\[A-Za-z]:)', value):
            continue
        if not WORD_NAME.fullmatch(key):
            continue  # `_` and the like are ordinary names in code, not a variable's name
        answer = ctx.canon(value, ctx.cwd)
        path = answer['path']
        if not path or excepted(ctx, inv, path, skill_script):
            continue
        place = where(ctx, path)
        if place:
            found[key] = (value, place)
    ctx.protected_variables = found
    return found


def named(text: str, key: str) -> bool:
    """Whether the text names the variable as a whole word, in any case; a name without `_` spelt all in lower case
    (`home`, `public`) is an ordinary word of code and does not count."""
    pattern = rf'(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])'
    for m in re.finditer(pattern, text, re.IGNORECASE):
        word = m.group(0)
        if word == key or '_' in key or not word.islower():
            return True
    return False


def refusals(ctx, inv, texts: list[str], tag: str, skill_script) -> list[str]:
    """The reasons the code texts give `protected-folders`, each naming the path or variable it matched."""
    reasons: list[str] = []
    program = inv.name
    for text in texts:
        for spelt in drive_paths(text):
            answer = ctx.canon(spelt.replace('/', '\\'), inv.cwd or ctx.cwd)
            path = answer['path']
            if not path or excepted(ctx, inv, path, skill_script):
                continue
            place = where(ctx, path)
            if place:
                reasons.append(f'{tag} the code {program} runs names the path {spelt}, which lies in a protected '
                               f'folder ({place}): the model may neither read nor write there')
        for key, (_, place) in protected_variables(ctx, inv, skill_script).items():
            if named(text, key):
                reasons.append(f'{tag} the code {program} runs names the variable {key}, whose value lies in a '
                               f'protected folder ({place}): the model may neither read nor write there')
    return reasons
