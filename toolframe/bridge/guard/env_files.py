"""The `.env` rule: a shell command does not read a file the `read` tool's permission keeps from the session, `.env` and
`.env.*` in any folder. What a command names is not always what it reads, so the rule holds the forms that use a name
alone (a listing, a test, a removal, a stage, a search's exclusion, a destination) apart from those that open the file.
"""
from __future__ import annotations

import fnmatch
import itertools
import os
import re
from dataclasses import replace

from . import gitread
from .shell import HOLE, Arg, Inv, braced_words, joined_text

# what tells a file by its name only, or removes it
NAME_ONLY = {'ls', 'dir', 'gci', 'get-childitem', 'get-item', 'gi', 'test', '[', '[[', 'test-path', 'stat', 'touch',
             'rm', 'del', 'erase', 'ri', 'remove-item', 'find', 'fd', 'basename', 'dirname', 'realpath', 'chmod', 'cd',
             'echo', 'printf', 'file', 'du', 'icacls', 'attrib', 'tree', 'virtualenv', 'write-host', 'write-output',
             'wsl', 'unlink', 'readlink', 'chown', 'chgrp', 'trash'}
FILTERS = {'jq': {'--arg', '--argjson', '--indent', '--tab', '-L'},
           'yq': {'--arg', '--argjson', '-p', '-o', '--input-format', '--output-format', '-I', '--indent'}}
SEARCHES = ('grep', 'rg', 'egrep', 'fgrep', 'findstr', 'select-string', 'sls')
WHERE = ('where-object', 'where', '?')
MOVES = {'mv', 'move', 'mi', 'move-item', 'ren', 'rni', 'rename', 'rename-item'}  # under another name it could be read
GIT_NAME_ONLY = {'add', 'rm', 'check-ignore', 'check-attr', 'ls-files', 'ls-tree', 'status', 'commit', 'checkout',
                 'restore', 'update-index', 'reset', 'stash', 'clean', 'tag', 'notes', 'switch', 'branch'}
GIT_NAMES = {'--name-only', '--name-status', '--stat', '--numstat', '--shortstat', '--summary', '--quiet', '-q',
             '--exit-code'}
# what makes a log print the patch: `-p`, alone or among other letters, a number of context lines, a combined diff
GIT_PATCH = re.compile(r'-(?!-)[A-Za-z]*(?:[pu]|U\d*)[A-Za-z0-9]*|--unified(?:=\d+)?|-W|--function-context|-c|--cc'
                       r'|--binary|--remerge-diff|--dd|--diff-merges(?:=.*)?|--patch(?:-with-stat|-with-raw)?|--word-diff(?:=.*)?|--color-words(?:=.*)?')
GIT_EXCLUDES = re.compile(r':(?:[!^]|\([^)]*\bexclude\b[^)]*\))')
GIT_LOG_VALUES = {'-S', '-G', '--grep', '--author', '--committer', '--since', '--until', '--after', '--before', '-n',
                  '--format', '--date', '-e'}
GH_TEXTS = {'-q', '--jq',
            '-t', '--title', '-b', '--body', '-m', '--notes', '-l', '--label', '-d', '--desc', '--search', '-S'}
PS_READERS = r'(?:gc|get-content|cat|type|select-string|sls|import-csv|copy-item|cpi)'
GLOB = re.compile(r'[*?\[]')
QUOTED = re.compile(r'''"[^"]*"|'[^']*\'''')
URL = re.compile(r'^(?!file:)[A-Za-z][A-Za-z0-9+.-]+://')
# the name in a text that is a pattern (`grep '\.env'`), a script or a command line
IN_TEXT = re.compile(r'(?:^|[^\w-])\\?\.env(?:\.[\w-]+)*(?![\w-])', re.IGNORECASE)
IN_CODE = re.compile(r"""(?:^|['"`=\s(<]|[\w.:}]\\{1,2}|/)(\.env(?:\.[\w-]+)*)(?=[*?]{0,2}['"`)])"""
                     r"""|\b(?:cat|type|more|less|head|tail|sort|grep|source)\s[^'"`;&]*?(\.env(?:\.[\w-]+)*)\b""",
                     re.IGNORECASE)
# what opens a file, or hands its name to something that does, in a program's text
OPENS = re.compile(r"""open|read|load|dotenv|config|parse|stream|glob|getline|system|exec|spawn|popen|subprocess"""
                   r"""|check_output|\brun\(|\bcat\b|\btype\b|\bsource\b|[`<]""", re.IGNORECASE)
WRITES = re.compile(r"""open\(\s*[^,()]*,\s*(?:mode\s*=\s*)?['"][wax]|write|exists|unlink|is_file""", re.IGNORECASE)
# a call that reads its text argument as a text: the name in it opens nothing
STRING = r"""r?(?:'[^'\n]*'|"[^"\n]*")"""
AS_TEXT = re.compile(rf"""\bread(?:_text)?\([^()]*\)\.replace\(\s*{STRING}\s*,\s*{STRING}"""
                     rf"""|(?<!['"]\.)\b(?:replace|subn?)\(\s*{STRING}(?:\s*,\s*{STRING})?"""
                     rf"""|(?<!stdin\.)\bwrite(?:_text)?\(\s*{STRING}"""
                     r"""|\b(?:print|startswith|endswith|split|count|index|find|removeprefix"""
                     rf"""|removesuffix|(?:console\.)?log|info|warning|error)\(\s*{STRING}"""
                     rf"""|{STRING}\s+(?:not\s+)?in\b(?!\s*[\[(])""", re.IGNORECASE)
# a listing whose names the statement compares and then opens
LISTS = re.compile(r'\b(?:listdir|scandir|walk|iterdir|rglob|glob|iglob|readdir(?:Sync)?)\(')
COMPARES = re.compile(rf'\.startswith\(\s*{STRING}|{STRING}\s+in\b', re.IGNORECASE)
NOT_THOSE = re.compile(rf'(?:\bnot\s+|!\s*)[\w.]+\.(?:startswith|endswith|includes)\(\s*{STRING}'
                       rf'|{STRING}\s+not\s+in\b', re.IGNORECASE)
# where a copy goes, or whether a file is there: nothing of it is read
MADE_OR_ASKED = re.compile(rf'(\b(?:copy\w*|move|rename|renames|os\.replace)\(\s*(?:[^,()]|\([^()]*\))*,\s*'
                           rf'|\bexists(?:Sync)?\(\s*){STRING}')
# a text's `replace` is no copy
COPIES = re.compile(r'\b(?:copy\w*|move|rename|renames|link|symlink|os\.replace)\(|\bPath\([^()]*\)\.replace\(')
LISTED = re.compile(rf"""\br?(?:glob|iglob)\(\s*{STRING}""", re.IGNORECASE)
NAMED = re.compile(r'(?:^|[\s(,{])(?:(?:const|let|var|my|for)\s+)?([$@A-Za-z_]\w*)\s*(?:=(?!=)|\s(?:in|of)\s)')
# PowerShell forms no command holds: a .NET call, a statement's own expression, a drive's variable
PS_FORMS = re.compile(r'\]::\s*(?:Read|Open)\w*\s*\([^)]*\.env\b|\$\{[A-Za-z]:[^}]*\.env\b'
                      rf'|\bin\s+\(?\s*{PS_READERS}\s[^;){{]*\.env\b'
                      r'|\bswitch\b[^{]*\s-file\s+\S*\.env\b', re.IGNORECASE)
# cmd's `for` reads the file its list names under `/f`, and hands the names of any other list to its body
CMD_FORMS = re.compile(r'\bfor\s+/f\b[^(]*\([^)]*\.env\b|'
                       r'\bfor\s+(?:/\w\s+)*%+\w\s+in\s*\([^)]*\.env\b[^)]*\)\s*do\b[^&|]*'
                       r'\b(?:type|more|findstr|copy|sort|xcopy|move)\s', re.IGNORECASE)


def env_file(text: str, ps: bool = False, pattern: bool = True, folder: str | None = None) -> bool:
    """Whether a path, or a pattern the shell expands to one, names a `.env` or `.env.*` file. Bash matches a leading
    dot by a written one only. A pattern that names no letter of it (`*`, `.*`) counts where `folder` holds one."""
    if URL.match(text):
        return False
    text = re.sub(r'::?(?:\$\w+)?$', '', text)  # a file's stream
    last = re.split(r'[\\/:=@<]', text.lower())[-1].rstrip(' ')
    if last == '.env' or last.startswith(('.env.', '.env' + HOLE)):
        return True
    if not (pattern and GLOB.search(last) and (ps or last[0] in '.[') and any(
            fnmatch.fnmatchcase(name, last) for name in ('.env', '.env.local'))):
        return False
    if re.search(r'[env]', re.sub(r'\[[^\]]*\]', '', last)) or '[e]' in last:
        return True
    try:
        held = os.listdir(os.path.join(folder or '', text[:len(text) - len(last)] or '.')) if folder else []
    except OSError:
        return False
    return any(env_file(name, pattern=False) and fnmatch.fnmatchcase(name.lower(), last) for name in held)


def texts(arg: Arg) -> list[tuple[str, bool]]:
    """What an argument may hold, each with whether a shell expands it as a pattern: its value, or each value that a
    branch, a loop or a default may leave in it."""
    if arg.value is not None:
        words = braced_words(arg.value) if arg.braced else [arg.value]
        return [(word, GLOB.search(QUOTED.sub('', arg.raw)) is not None) for word in words]
    joined = joined_text(arg.origins)
    return [(piece, True) for piece in {joined, *joined.split(':')}]


def names(arg: Arg, inv: Inv, pattern: bool | None = None) -> bool:
    ps = inv.dialect == 'powershell'
    return any(env_file(part, ps or pattern is True, ps or globs if pattern is None else pattern, inv.cwd)
               for text, globs in texts(arg)
               for part in (text.split(',' if ps else '+') if ps or inv.name == 'copy' else [text]))


def unmagic(arg: Arg) -> Arg:
    """A pathspec without git's `:/` or `:(...)`."""
    return replace(arg, value=re.sub(r'^:(?:\([^)]*\)|/)', '', arg.value)) if arg.value else arg


def shown(arg: Arg) -> str:
    return arg.raw if arg.value is None else arg.value


def read_env_file(inv: Inv, found: list) -> str | None:
    """The `.env` file an invocation reads, as it is written, or None. `found`: its path arguments, each with a role."""
    name = inv.name
    if name is None:
        args = [arg for arg, role, _ in found if role not in ('write', 'redirect', 'cd', 'assign', 'list-element')]
        return next((shown(arg) for arg in args if names(arg, inv)), None)
    for arg in option_files(inv):
        if names(arg, inv, pattern=True if name in SEARCHES else None):
            return shown(arg)
    if inv.xargs is not None and name not in NAME_ONLY and (given := handed(inv.xargs.feeders, inv)):
        return given
    if inv.dialect == 'powershell' and inv.feeders and (
            re.fullmatch(PS_READERS, name) or name in ('foreach-object', '%') and
            any(re.search(rf'\b{PS_READERS}\b', arg.raw, re.IGNORECASE) for arg in inv.args)) and (
            given := handed(inv.feeders, inv)):
        return given
    if name == 'find':
        return found_by_find(inv) or (inv.dialect == 'cmd' and next(
            (shown(arg) for arg, role, _ in found if role == 'redirect-read' and names(arg, inv)), None)) or None
    if name == 'git':
        args = git_reads(inv)
        for arg in args:  # git expands a pattern itself, quoted or not
            if not GIT_EXCLUDES.match(shown(arg)) and names(unmagic(arg), inv, pattern=True):
                return shown(arg)
        return None
    if name == 'npm' and [arg.value for arg in inv.args[:1]] == ['pkg']:
        return None  # its operands are keys of `package.json`
    if name == 'gh':
        args = [arg for k, arg in enumerate(inv.args) if (not k or inv.args[k - 1].value not in GH_TEXTS) and
                not (arg.value or '').startswith('--jq=')]
    elif name in ('if', 'for') and inv.dialect == 'cmd':
        return cmd_statement(inv)
    elif name in NAME_ONLY:
        if name != 'fd' or not any(a.value in ('-x', '-X', '--exec', '--exec-batch') for a in inv.args):
            return None
        args = inv.args
    else:
        args = [arg for arg, role, _ in found if role not in ('write', 'redirect', 'cd', 'assign', 'list-element')]
        if name in ('source', '.') or inv.wrapper == '.':
            args += inv.args[:1]
        if name in MOVES:
            args += inv.args
        left = left_out(inv)
        query = filter_of(inv)
        args = [arg for arg in args if shown(arg) not in left and arg is not query]
    for arg in args:
        if names(arg, inv):
            return shown(arg)
    return None


def filter_of(inv: Inv) -> Arg | None:
    """The operand of `jq` or `yq` that is its filter, where `.env` is a key: the first one, unless `-f` gives it."""
    if inv.name not in FILTERS:
        return None
    k = 0
    while k < len(inv.args):
        value = inv.args[k].value or ''
        if value in ('-f', '--from-file', '--args', '--jsonargs'):
            return None
        if value in ('--rawfile', '--slurpfile', '--arg', '--argjson'):
            k += 3
        elif value in FILTERS[inv.name]:
            k += 1 if value == '--tab' else 2
        elif value.startswith('-') and value != '-' or inv.name == 'yq' and not k and value in (
                'eval', 'e', 'eval-all', 'ea'):
            k += 1
        else:
            # `yq` alone with one operand reads a file of that name
            alone = inv.name == 'yq' and not inv.args[k + 1:]
            return None if alone else inv.args[k]
    return None


def option_files(inv: Inv) -> list[Arg]:
    """The files an option gives a program or a wrapper: `--env-file`, the list `xargs -a` reads, `rg`'s `-g`."""
    out = []
    if inv.name in NAME_ONLY or inv.name == 'git' or inv.name == 'rg' and any(a.value == '--files' for a in inv.args):
        return out
    for k, arg in enumerate(inv.args):
        value = arg.value if arg.value is not None else joined_text(arg.origins)
        after = inv.args[k + 1:k + 2]
        if value in ('--env-file', '--env-file-if-exists') or inv.name == 'xargs' and value in ('-a', '--arg-file') or \
                inv.name == 'rg' and value in ('-g', '--glob', '--iglob') or \
                inv.name in ('grep', 'egrep', 'fgrep') and value == '--include':
            out += after
        elif m := re.match(r'--(?:env-file|env-file-if-exists|env|arg-file|i?glob)=(.*)', value, re.DOTALL):
            out.append(Arg(m.group(1), m.group(1)))
        elif inv.name == 'xargs' and value.startswith('-a'):
            out.append(Arg(value[2:], value[2:]))
        elif inv.dialect == 'powershell' and (m := re.match(r'-\w+:(.+)', value)):
            out.append(Arg(m.group(1), m.group(1)))
        elif inv.name in ('sed', 'gsed') and re.search(r'(?:^|[\s;{}\d$/])(?:[rR]|e\s+cat)\s*[^\s;]*\.env\b', value):
            out.append(Arg('.env', '.env'))
    return out


def left_out(inv: Inv) -> set[str]:
    """The words of a command that name a file to leave out, to make, or a text to look for."""
    out: set[str] = set()
    values = [arg.value or '' for arg in inv.args]
    if inv.name == 'uv' and values[:1] == ['venv'] or any(values[k:k + 2] == ['-m', 'venv'] for k in range(len(values))):
        return set(values)
    for k, value in enumerate(values):
        option, eq, text = value.partition('=')
        if re.match(r'-{1,2}(?:[a-z-]*exclude|ignore-(?:pattern|file|glob))', option.lower()) or option in (
                {'zip': ('-x',), '7z': ('-x',), 'wget': ('-O', '--output-document', '-o'), 'curl': ('-o', '--output')
                 }.get(inv.name or '', ())):
            out.add(text if eq else values[k + 1] if k + 1 < len(values) else '')
            if inv.name == 'zip':  # `zip -x` takes every word up to the next option
                out |= set(itertools.takewhile(lambda each: not each.startswith('-'), values[k + 1:]))
    if inv.name == 'findstr':
        out |= {value for value in values if value.lower().startswith('/c:')}
        out |= {next((value for value in values if not value.startswith('/')), '')}
    if inv.name == 'find' and inv.dialect == 'cmd':
        out |= {arg.value or '' for arg in inv.args if arg.quoted}
    return out - {''}


def handed(feeders: list[Inv], inv: Inv) -> str | None:
    """The `.env` name that the commands before one in a pipe hand it: a listing's, a search's or a written one."""
    for feeder in feeders:
        if feeder.name == 'find':
            named = positive_names(feeder)
        elif feeder.name == 'rg' and any(a.value == '--files' for a in feeder.args):
            named = [shown(a) for k, a in enumerate(feeder.args) if k and feeder.args[k - 1].value in (
                '-g', '--glob', '--iglob') and names(a, feeder, pattern=True)]
        elif feeder.name in SEARCHES and searches_files(feeder):
            # what it prints is the names or the lines of the files it is given, whatever the text it looks for
            named = [shown(a) for a in file_operands(feeder) if names(a, feeder)]
        elif feeder.name in SEARCHES:
            inverted = any(re.fullmatch(r'-[a-zA-Z]*v[a-zA-Z]*|--invert-match|-notmatch', a.value or '')
                           for a in feeder.args)
            named = [] if inverted else [shown(a) for a in feeder.args if IN_TEXT.search(a.value or '')]
        elif feeder.name in WHERE:
            text = ' '.join(a.raw for a in feeder.args)
            named = [] if re.search(r'-(?:c|i)?(?:not|ne\b)|!', text) else IN_TEXT.findall(text)
        elif feeder.name == 'git' and any(a.value == 'grep' for a in feeder.args[:3]):
            named = [shown(a) for a in git_reads(feeder) if names(a, feeder, pattern=True)]
        elif feeder.name == 'git':  # which expands a pattern itself, quoted or not
            named = [shown(a) for a in feeder.args if not GIT_EXCLUDES.match(shown(a)) and
                     names(unmagic(a), feeder, pattern=True)]
        elif feeder.name in NAME_ONLY:
            left = left_out(feeder)
            named = [shown(a) for k, a in enumerate(feeder.args) if shown(a) not in left and
                     names(a, feeder) and (feeder.args[k - 1].value if k else '') not in ('-Exclude', '-E')]
        else:
            continue
        if named:
            return named[0]
    return None


def searches_files(inv: Inv) -> bool:
    """Whether a search walks a folder or reads files it names, and not only what a pipe hands it."""
    if inv.dialect != 'bash' or inv.name not in ('grep', 'egrep', 'fgrep', 'rg'):
        return False
    return bool(file_operands(inv)) or not inv.feeders and inv.stdin is None


def file_operands(inv: Inv) -> list[Arg]:
    """The operands of a `grep` or `rg` after its pattern."""
    given = any(re.match(r'-e|--regexp|-f$|--file(?:=|$)', a.value or '') for a in inv.args)
    valued = {'-e', '-f', '-m', '-A', '-B', '-C', '-g', '-t', '-T', '--glob', '--type', '--include', '--exclude'}
    plain = [a for k, a in enumerate(inv.args) if not (a.value or '').startswith('-') and
             (inv.args[k - 1].value if k else '') not in valued]
    return plain[0 if given else 1:]


def pruned(values: list[str]) -> set[int]:
    """The places of the words of a `find` that say what it does not enter: the test, or the group, before `-prune`."""
    out: set[int] = set()
    for k, value in enumerate(values):
        if value != '-prune':
            continue
        start = k - 2
        if values[k - 1] in (')', '\\)'):
            depth, start = 1, k - 2
            while start > 0 and depth:
                depth += (values[start] in (')', '\\)')) - (values[start] in ('(', '\\('))
                start -= 1
        out |= set(range(max(start, 0), k))
    return out


def positive_names(inv: Inv) -> list[str]:
    """The names a `find` looks for or starts at that are a `.env` file's, but not those it leaves out."""
    out = []
    values = [arg.value or '' for arg in inv.args]
    left = pruned(values)
    for k, arg in enumerate(inv.args):
        test = values[k - 1] if k else ''
        if k in left:
            continue
        if test in ('-name', '-iname', '-path', '-ipath', '-wholename', '-iwholename'):
            if values[k - 2:k - 1] not in (['!'], ['-not'], ['\\!']) and names(arg, inv, pattern=True):
                out.append(shown(arg))
        elif test in ('-regex', '-iregex'):
            out += [shown(arg)] if IN_TEXT.search(values[k]) else []
        elif not any(value.startswith('-') for value in values[:k + 1]) and names(arg, inv):
            out.append(shown(arg))
    return out


def found_by_find(inv: Inv) -> str | None:
    values = [arg.value or '' for arg in inv.args]
    runs = [values[k + 1:] for k, value in enumerate(values) if value in ('-exec', '-execdir', '-ok', '-okdir')]
    if inv.dialect == 'cmd' and not runs:  # cmd's `find "text" file` reads the file
        return next((shown(arg) for arg in inv.args if not arg.quoted and names(arg, inv)), None)
    for run in runs:
        program = re.split(r'[\\/]', ''.join(run[:1]))[-1]
        if program not in NAME_ONLY and not (program == 'git' and run[1:2] and run[1] in GIT_NAME_ONLY - {'commit'}):
            return next(iter(positive_names(inv)), None)
    return None


def cmd_statement(inv: Inv) -> str | None:
    """cmd's `if exist F command` tests a name, and its command may read it; a `for` hands its list on."""
    args = inv.args
    if inv.name == 'for':
        return next((shown(arg) for arg in args if IN_TEXT.search(arg.raw)), None)
    at = next((k + 2 for k, arg in enumerate(args) if (arg.value or '').lower() == 'exist'), 0)
    rest = args[at:]
    if not rest or (rest[0].value or '').lower() in NAME_ONLY:
        return None
    return next((shown(arg) for arg in rest[1:] if names(arg, inv)), None)


def git_reads(inv: Inv) -> list[Arg]:
    """The words of a git command that name what it prints or takes in: a revision's path, a pathspec of a patch."""
    values = [arg.value for arg in inv.args]
    g = gitread.global_options(values)
    if g is None or g.sub is None:
        return inv.args
    args = inv.args[g.index + 1:]
    held = [arg.value or '' for arg in args]
    cut = held.index('--') if '--' in held else len(held)
    patch = any(GIT_PATCH.fullmatch(value) for value in held[:cut])
    taken = [args[k] for k in range(1, len(args)) if held[k - 1] in ('-F', '--file')] + \
        [Arg(m.group(1), m.group(1)) for value in held if (m := re.match(r'(?:--file=|-F(?=.))(.+)', value))]
    if g.sub in GIT_NAME_ONLY:
        verbose = g.sub == 'commit' and any(value in ('-v', '--verbose') for value in held)
        return taken + (args if patch or verbose else [])
    if g.sub == 'mv':
        return [] if args and names(args[-1], inv) else args
    if g.sub == 'grep':
        given = any(re.match(r'-e|--regexp|-f$|--file', value) for value in held)
        plain = [k for k, value in enumerate(held[:cut]) if not value.startswith('-') and
                 (not k or held[k - 1] not in ('-e', '--regexp', '-f', '-A', '-B', '-C', '-m', '--max-depth'))]
        return [args[k] for k in plain[0 if given else 1:]] + args[cut + 1:]
    if g.sub in ('log', 'shortlog', 'rev-list', 'whatchanged', 'reflog'):
        lines = [arg for k, arg in enumerate(args) if held[k].startswith('-L') or k and held[k - 1] == '-L']
        if not patch or g.sub == 'shortlog':
            return lines
        args = [arg for k, arg in enumerate(args) if k > cut or (k == 0 or held[k - 1] not in GIT_LOG_VALUES) and
                (not held[k].startswith('-') or held[k].startswith('-L'))]
        return args
    if g.sub in ('diff', 'show', 'diff-tree', 'diff-index', 'diff-files') and not patch and any(
            value in GIT_NAMES or value.startswith('--stat') for value in held):
        return [arg for arg in args if ':' in (arg.value or '')]
    return [arg for k, arg in enumerate(args) if (arg.value is None or not re.search(r'\s', arg.value)) and
            (k > cut or not k or held[k - 1] not in ('-S', '-G'))]


def named_in_code(text: str) -> str | None:
    """The `.env` file a program's text opens. A statement that names one counts when it also opens something, or puts
    the name in a variable that a statement which opens something uses."""
    statements = re.split(r'[;\n]', text)
    for statement in statements:
        statement = MADE_OR_ASKED.sub(r'\1', statement)
        if LISTS.search(statement) and COMPARES.search(asked := NOT_THOSE.sub('(', statement)) and \
                IN_CODE.search(asked) and OPENS.search(WRITES.sub('', LISTS.sub('', asked))):
            m = IN_CODE.search(asked)
            return m.group(1) or m.group(2)
        bare = AS_TEXT.sub('(', statement)
        copied = COPIES.search(statement)
        m = IN_CODE.search(bare) or (IN_CODE.search(statement) if copied and re.search(
            r'\b(?:os|shutil|Path)\b', statement) else None)
        if m is None:
            continue
        whole = bare if m.string is bare else statement
        rest = WRITES.sub('', whole)
        kept = NAMED.search(whole[:m.start(1) if m.group(1) else m.start(2)] + ' ')
        if copied or OPENS.search(LISTED.sub('(', rest)) or kept and used(kept.group(1), statements, statement):
            return m.group(1) or m.group(2)
    return None


def used(name: str, statements: list[str], but: str, deep: bool = True) -> bool:
    """Whether a statement that opens something uses a variable, or a loop over it hands it on to one that does."""
    for other in statements:
        if other is but or not re.search(rf'(?<![\w$]){re.escape(name)}(?!\w)', other):
            continue
        if OPENS.search(WRITES.sub('', other)):
            return True
        each = re.search(rf'\bfor\s+(?:const\s+|let\s+|var\s+)?\(?\s*(\w+)\s+(?:in|of)\s+{re.escape(name)}\b', other)
        if deep and each and used(each.group(1), statements, other, False):
            return True
    return False
