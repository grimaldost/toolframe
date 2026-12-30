"""The three shell dialects the guard reads a command in: bash (Git Bash), PowerShell and cmd.

Each lexer turns a command's text into simple commands: a simple command holds its words, the assignments before its
program, its redirections and where it stands (its pipeline and stage, whether PowerShell parenthesised it, the
heredoc or here-string it reads). A word keeps its parts (literal text, a variable, a command substitution, a
PowerShell script block), so the reader can expand it with the variables it knows and say which parts it cannot read.

Nothing here runs a command or touches the filesystem. Text that ends early (an open quote, an unclosed `$(`) is
read up to the end, and the reader judges what it found.

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
ASSIGNMENT = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?=)')
ARRAY_ITEM = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)\[([^\]]*)\](\+?=)')  # bash: `NAME[index]=value`
MAX_BRACE_WORDS = 64
MAX_TEXT = 200_000
TRUNCATED = 'the command is longer than the reader reads, so the rest of it cannot be read'
UNREADABLE = 'the command cannot be read'
# what the bash reader cannot follow, each with what the model can do instead
UNCLOSED = ('a quote, a `$(`, a `${`, a backtick or a `[[` in the command is not closed, so what follows it cannot be '
            'read: close it, or split the call and publish in a call of its own')
FUNCTION_BODY = ("a function's body is not written in `{ }` or `( )`, so where its commands run cannot be read: write "
                 "the body in braces")
FUNCTION_PLAIN = ('a function is defined where the reader cannot tell whether or where it takes effect (in a branch, '
                  'a loop, an `&&`/`||` list, a pipe, the background, a subshell or another function), or defined '
                  'twice, or named like a program the guard reads: define the function plainly, once, under a name of '
                  'its own, or run its commands directly')
EXIT_WORDS = ('break', 'continue', 'return')
NESTED = 'the command nests its groups too deeply to be read'
GLOB_CHARS = re.compile(r'[*?\[{]')  # a glob, or a brace bash may expand to no word
RANGE = re.compile(r'([^{}]*)\{(?:(-?\d{1,9})\.\.(-?\d{1,9})|([A-Za-z])\.\.([A-Za-z]))(?:\.\.-?\d+)?\}([^{}]*)')
ARITH_NAMES = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*(?:(?:[-+*/%&|^]|<<|>>)?=(?!=)|\+\+|--)|'
                         r'(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)')  # the names an arithmetic text assigns
# PowerShell reads the typographic quotes as it reads ' and "
PS_SINGLE = "'\u2018\u2019\u201a\u201b"
PS_DOUBLE = '"\u201c\u201d\u201e'


class Unreadable(Exception):
    """The lexer met text it cannot move past: a pass of its loop consumed nothing."""


@dataclass
class Part:
    kind: str  # 'lit', 'var', 'sub', 'block', 'arith', 'tilde', 'expr'
    text: str = ''
    quoted: bool = False
    op: str | None = None  # a parameter expansion's operator (`:-`, `=`, `#`, ...), or 'other'
    arg: Word | None = None
    dialect: str = 'bash'


@dataclass
class Word:
    parts: list[Part] = field(default_factory=list)
    raw: str = ''

    @property
    def quoted(self) -> bool:
        return any(p.quoted for p in self.parts)

    def literal(self) -> str | None:
        """The word's text when every part is literal, else None."""
        if all(p.kind == 'lit' for p in self.parts):
            return ''.join(p.text for p in self.parts)
        return None


@dataclass
class Redir:
    op: str  # '>', '>>', '<', '<<', '<<<', '&>', '>|', '<>', 'dup'
    fd: str = ''
    target: Word | None = None
    body: str | None = None  # a heredoc's text
    expand: bool = True  # a heredoc whose delimiter is unquoted expands


@dataclass
class Simple:
    words: list[Word] = field(default_factory=list)
    assigns: list[tuple[str, str, Word]] = field(default_factory=list)
    redirs: list[Redir] = field(default_factory=list)
    pipeline: int = 0
    stage: int = 0
    paren: bool = False  # PowerShell: inside `( )` as an expression
    assigned: str | None = None  # PowerShell: the variable `$x = <this command>` assigns
    raw: str = ''
    nonliteral: list[str] = field(default_factory=list)  # names this statement assigns by a non-literal form
    arith: str | None = None
    after: str = ''  # PowerShell and cmd: '&&' when it runs only if the command before it succeeded
    dropped: bool = False  # bash: a dropped part decides whether it runs or what success means (`[[ ]]`, `!`)
    background: bool = False  # PowerShell and cmd: ended by `&`, run apart as a job
    in_loop: int = 0  # cmd: the loop it sits in (numbered from 1), or 0
    loop_body: int = 0  # PowerShell: the loop statement or `ForEach-Object` stage it sits in (from 1), or 0
    starts: list[int] = field(default_factory=list)  # PowerShell and cmd: where each word starts in the text read
    integers: list[str] = field(default_factory=list)  # bash: names this statement gives the result of arithmetic
    arrays: list[tuple[str, str, list[Word]]] = field(default_factory=list)  # bash: `NAME=(...)`, its operator, words
    extra: list[Word] = field(default_factory=list)  # bash: words not run whose substitutions run (`[[ ]]`, a list)


@dataclass
class Script:
    commands: list[Simple] = field(default_factory=list)
    dialect: str = 'bash'
    problems: list[str] = field(default_factory=list)
    text: str = ''  # PowerShell and cmd: the text read, which `starts` index
    tree: Node | None = None  # bash: the commands as the grammar nests them


# ---------------------------------------------------------------- shared scanning


def matching(text: str, i: int, opener: str, closer: str, dialect: str) -> int:
    """The index just past the `closer` that matches the `opener` at `i` (quotes and nesting kept), or len(text)."""
    return matching_closed(text, i, opener, closer, dialect)[0]


def matching_closed(text: str, i: int, opener: str, closer: str, dialect: str) -> tuple[int, bool]:
    """`matching`'s index, and whether the `closer` was found with every quote on the way closed."""
    depth = 0
    n = len(text)
    k = i
    while k < n:
        c = text[k]
        if dialect == 'bash' and c == '\\':
            k += 2
            continue
        if dialect == 'powershell' and c == '`':
            k += 2
            continue
        if dialect == 'powershell' and c in PS_SINGLE[1:] + PS_DOUBLE[1:]:
            quotes = PS_SINGLE if c in PS_SINGLE else PS_DOUBLE
            end = k + 1
            while end < n and text[end] not in quotes:
                end += 1
            k = end + 1
            continue
        if c == "'":
            end = text.find("'", k + 1)
            if dialect == 'powershell':
                while end != -1 and end + 1 < n and text[end + 1] == "'":
                    end = text.find("'", end + 2)
            k = n if end < 0 else end + 1
            continue
        if c == '"':
            k += 1
            while k < n and text[k] != '"':
                if dialect == 'bash' and text[k] == '\\':
                    k += 2
                    continue
                if dialect == 'powershell' and text[k] == '`':
                    k += 2
                    continue
                if text[k] == '$' and k + 1 < n and text[k + 1] == '(':
                    k = matching(text, k + 1, '(', ')', dialect)
                    continue
                k += 1
            k += 1
            continue
        if dialect == 'bash' and c == '`':
            end = k + 1
            while end < n and text[end] != '`':
                end += 2 if text[end] == '\\' else 1
            k = end + 1
            continue
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return k + 1, True
        k += 1
    return n, False


# ---------------------------------------------------------------- bash

META = set(' \t\n;&|()<>')


class BashLexer:
    def __init__(self, text: str) -> None:
        self.text = text[:MAX_TEXT]
        self.n = len(self.text)
        self.i = 0
        self.tokens: list[tuple[str, object]] = []
        self.pending: list[Redir] = []
        self.problems: list[str] = [TRUNCATED] if len(text) > MAX_TEXT else []
        self.closing = False  # reading the body of a `$( )` or `<( )`: stop just past the `)` that closes it
        self.closed_at: int | None = None
        self.depth = 0  # the subshells `(` open in the body being read
        self.dbracket = False  # inside `[[ ]]`: `(`, `)`, `<` and `>` are part of its words
        self.cases: list[str] = []  # each open `case`: 'word' (before its `in`), 'pattern' or 'body'

    def problem(self, text: str) -> None:
        if text not in self.problems:
            self.problems.append(text)

    def paren_end(self, start: int) -> int:
        """The index just past the `)` that closes a `$(` or `<(` whose body starts at `start`, found as the shell
        finds it (quotes, comments, heredoc bodies, case patterns, nested substitutions); the text's end, and a
        problem, when nothing closes it."""
        sub = BashLexer('')
        sub.text, sub.n, sub.i = self.text, self.n, start
        sub.closing = True
        try:
            sub.run()
        except Unreadable:
            sub.closed_at = None
        for problem in sub.problems:
            self.problem(problem)
        if sub.closed_at is None:
            self.problem(UNCLOSED)
            return self.n
        return sub.closed_at

    # words ---------------------------------------------------------

    def word(self, stop: set[str] | None = None) -> Word:
        stop = META if stop is None else stop
        parts: list[Part] = []
        start = self.i
        text, n = self.text, self.n
        buf: list[str] = []

        def flush(quoted: bool = False) -> None:
            if buf:
                parts.append(Part('lit', ''.join(buf), quoted))
                buf.clear()

        first = True
        while self.i < n:
            c = text[self.i]
            if c in '<>' and first and self.i + 1 < n and text[self.i + 1] == '(' and stop is META:
                # `<( ... )` and `>( ... )`: a process substitution, whose command is read like `$( ... )`
                end = self.paren_end(self.i + 2)
                parts.append(Part('sub', text[self.i + 2:end - 1], dialect='bash', op='process:' + c))
                self.i = end
                first = False
                continue
            if c == '(' and buf and buf[-1] in '?*+@!' and (
                    len(buf) > 1 or parts or buf[-1] != '!' or self.cases[-1:] == ['pattern'] or
                    not self.command_start()):
                # an extended pattern's group (`+([0-9])`, `!(keep)`), read as the pattern `*`; at the start of a
                # command `!(` negates a subshell
                end, closed = matching_closed(text, self.i, '(', ')', 'bash')
                if closed:
                    buf[-1] = '*'
                    flush()
                    parts += expansions(text[self.i + 1:end - 1])
                    self.i = end
                    continue
            if c in stop:
                break
            if c == '\\':
                if self.i + 1 < n:
                    if text[self.i + 1] == '\n':
                        self.i += 2
                        continue
                    flush()
                    parts.append(Part('lit', text[self.i + 1], True))
                    self.i += 2
                else:
                    self.i += 1
                first = False
                continue
            if c == "'":
                flush()
                end = text.find("'", self.i + 1)
                if end < 0:
                    self.problem(UNCLOSED)
                    end = n
                parts.append(Part('lit', text[self.i + 1:end], True))
                self.i = end + 1
                first = False
                continue
            if c == '$' and self.i + 1 < n and text[self.i + 1] == "'":
                flush()
                k = self.i + 2
                out = []
                while k < n and text[k] != "'":
                    if text[k] == '\\' and k + 1 < n:
                        out.append({'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', "'": "'", '"': '"',
                                    'e': '\x1b', 'a': '\a', '0': '\0'}.get(text[k + 1], '\\' + text[k + 1]))
                        k += 2
                        continue
                    out.append(text[k])
                    k += 1
                if k >= n:
                    self.problem(UNCLOSED)
                parts.append(Part('lit', ''.join(out), True))
                self.i = k + 1
                first = False
                continue
            if c == '"':
                flush()
                self.i += 1
                self.double(parts)
                first = False
                continue
            if c == '$':
                flush()
                self.dollar(parts, quoted=False)
                first = False
                continue
            if c == '`':
                flush()
                parts.append(self.backtick(False))
                first = False
                continue
            if c == '~' and first:
                k = self.i + 1
                while k < n and text[k] not in stop and text[k] != '/':
                    k += 1
                parts.append(Part('tilde', text[self.i + 1:k]))
                self.i = k
                first = False
                continue
            buf.append(c)
            self.i += 1
            first = False
        flush()
        return Word(parts, text[start:self.i])

    def double(self, parts: list[Part]) -> None:
        text, n = self.text, self.n
        buf: list[str] = []
        had = False
        while self.i < n and text[self.i] != '"':
            c = text[self.i]
            if c == '\\' and self.i + 1 < n and text[self.i + 1] in '"\\$`\n':
                if text[self.i + 1] != '\n':
                    buf.append(text[self.i + 1])
                self.i += 2
                continue
            if c == '$' and self.i + 1 < n and (text[self.i + 1] in '({' or NAME.match(text, self.i + 1)
                                                 or text[self.i + 1] in '@*#?$!-0123456789'):
                if buf:
                    parts.append(Part('lit', ''.join(buf), True))
                    buf.clear()
                self.dollar(parts, quoted=True)
                had = True
                continue
            if c == '`':
                if buf:
                    parts.append(Part('lit', ''.join(buf), True))
                    buf.clear()
                parts.append(self.backtick(True))
                had = True
                continue
            buf.append(c)
            self.i += 1
        if self.i >= n:
            self.problem(UNCLOSED)
        self.i += 1
        if buf or not had:
            parts.append(Part('lit', ''.join(buf), True))

    def backtick(self, quoted: bool) -> Part:
        text, n = self.text, self.n
        k = self.i + 1
        out = []
        while k < n and text[k] != '`':
            if text[k] == '\\' and k + 1 < n and text[k + 1] in '`\\$':
                out.append(text[k + 1])
                k += 2
                continue
            out.append(text[k])
            k += 1
        if k >= n:
            self.problem(UNCLOSED)
        raw = text[self.i + 1:k]
        self.i = k + 1
        body = ''.join(out)
        # the text as written rides along when the backslash rule changed it, so a form in it is still judged
        return Part('sub', body, quoted, op=('raw:' + raw) if raw != body else None, dialect='bash')

    def dollar(self, parts: list[Part], quoted: bool) -> None:
        text, n = self.text, self.n
        nxt = text[self.i + 1] if self.i + 1 < n else ''
        if nxt == '(' and text.startswith('$((', self.i):
            end, closed = matching_closed(text, self.i + 1, '(', ')', 'bash')
            if closed and text[end - 2:end] == '))' and balanced(text[self.i + 3:end - 2]):
                parts.append(Part('arith', text[self.i + 3:end - 2], quoted))
                self.i = end
                return
            # `$((` that is no arithmetic (`$((git push) 2>&1)`): a substitution whose body starts with a subshell
        if nxt == '(':
            end = self.paren_end(self.i + 2)
            parts.append(Part('sub', text[self.i + 2:end - 1], quoted, dialect='bash'))
            self.i = end
            return
        if nxt == '{':
            end, closed = matching_closed(text, self.i + 1, '{', '}', 'bash')
            if not closed:
                self.problem(UNCLOSED)
            parts.append(self.brace(text[self.i + 2:end - 1], quoted))
            self.i = end
            return
        m = NAME.match(text, self.i + 1)
        if m:
            parts.append(Part('var', m.group(0), quoted))
            self.i = m.end()
            return
        if nxt and nxt in '@*#?$!-0123456789':
            parts.append(Part('var', nxt, quoted))
            self.i += 2
            return
        parts.append(Part('lit', '$', quoted))
        self.i += 1

    def brace(self, inner: str, quoted: bool) -> Part:
        if inner.startswith('!'):
            return Part('var', inner[1:], quoted, op='other')
        if inner.startswith('#') and len(inner) > 1:
            return Part('var', inner[1:], quoted, op='length')
        m = NAME.match(inner) or re.match(r'[0-9]+|[@*#?$!-]', inner)
        if not m:
            return Part('var', inner, quoted, op='other')
        name, rest = m.group(0), inner[m.end():]
        if not rest:
            return Part('var', name, quoted)
        if rest.startswith('['):
            return Part('var', name, quoted, op='other', arg=held(rest))
        for op in (':-', ':=', ':+', ':?', '-', '=', '+', '?'):
            if rest.startswith(op):
                sub = BashLexer(rest[len(op):])
                arg = sub.word(stop=set())
                if quoted:
                    for p in arg.parts:
                        p.quoted = True
                return Part('var', name, quoted, op=op, arg=arg)
        return Part('var', name, quoted, op='other', arg=held(rest))

    # tokens --------------------------------------------------------

    def run(self) -> list[tuple[str, object]]:
        text, n = self.text, self.n
        last = -1
        while self.i < n:
            if self.i == last:
                # every pass consumes at least one character, so no input can make the loop run without end
                raise Unreadable(f'the lexer cannot move past character {self.i}')
            last = self.i
            c = text[self.i]
            if c in ' \t\r':
                self.i += 1
                continue
            if c == '\\' and self.i + 1 < n and text[self.i + 1] == '\n':
                self.i += 2
                continue
            if c == '\n':
                self.tokens.append(('op', '\n'))
                self.i += 1
                if self.pending:
                    self.heredocs()
                continue
            if c == '#' and (not self.tokens or self.tokens[-1][0] == 'op' or text[self.i - 1] in ' \t'):
                end = text.find('\n', self.i)
                self.i = n if end < 0 else end
                continue
            if self.dbracket and c in '()<>':
                # in `[[ ]]` a parenthesis groups and `<` compares: part of the test's words, as `=~ (#[0-9]+)` is
                self.tokens.append(('word', self.word(stop=META - set('()<>'))))
                continue
            pattern = bool(self.cases) and self.cases[-1] == 'pattern'
            if text.startswith(';;&', self.i):
                op = ';;&'
            elif text.startswith(('&&', '||', ';;', '|&', ';&'), self.i):
                op = text[self.i:self.i + 2]
            else:
                op = None
            if op is not None and not (pattern and op in ('||', '|&')):
                if op in (';;', ';;&', ';&') and self.cases and self.cases[-1] == 'body':
                    self.cases[-1] = 'pattern'
                self.tokens.append(('op', op))
                self.i += len(op)
                continue
            if c in ';|&()':
                if c == '(' and text.startswith('((', self.i) and self.command_start():
                    end, closed = matching_closed(text, self.i, '(', ')', 'bash')
                    if closed and text[end - 2:end] == '))' and balanced(text[self.i + 2:end - 2]):
                        self.tokens.append(('arith', text[self.i + 2:end - 2]))
                        self.i = end
                        continue
                    # `((` that is no arithmetic (`((cd app && make) && ls)`): a subshell that starts with another
                if pattern and c in '|()':
                    # a case pattern's alternatives and its closing `)`: no pipe, no subshell
                    self.tokens.append(('op', 'pat' + c))
                    self.i += 1
                    if c == ')':
                        self.cases[-1] = 'body'
                    continue
                if c == '(':
                    self.depth += 1
                elif c == ')':
                    if self.closing and self.depth == 0:
                        self.i += 1
                        self.closed_at = self.i
                        return self.tokens
                    self.depth -= 1
                self.tokens.append(('op', c))
                self.i += 1
                continue
            if c in '<>' or (c == '&' and self.i + 1 < n and text[self.i + 1] == '>'):
                if c in '<>' and self.i + 1 < n and text[self.i + 1] == '(' and self.word_start():
                    self.tokens.append(('word', self.word()))
                    continue
                self.redirection('')
                continue
            if c.isdigit():
                k = self.i
                while k < n and text[k].isdigit():
                    k += 1
                if k < n and text[k] in '<>':
                    fd = text[self.i:k]
                    self.i = k
                    self.redirection(fd)
                    continue
            if c == '{' and self.i + 1 < n and text[self.i + 1] not in ' \t\n' and re.match(
                    r'\{[A-Za-z_][A-Za-z0-9_]*\}[<>]', text[self.i:]):
                k = text.index('}', self.i) + 1
                fd = text[self.i:k]
                self.i = k
                self.redirection(fd)
                continue
            start = self.command_start()
            word = self.word()
            self.tokens.append(('word', word))
            raw = None if word.quoted else word.raw
            if raw == '[[' and start:
                self.dbracket = True
            elif raw == ']]' and self.dbracket:
                self.dbracket = False
            elif raw == 'case' and start:
                self.cases.append('word')
            elif raw == 'in' and self.cases and self.cases[-1] == 'word':
                self.cases[-1] = 'pattern'
            elif raw == 'esac' and start and self.cases and self.cases[-1] != 'word':
                self.cases.pop()
        return self.tokens

    def command_start(self) -> bool:
        return not self.tokens or self.tokens[-1][0] == 'op' or (
            self.tokens[-1][0] == 'word' and self.tokens[-1][1].raw in ('do', 'then', 'else', 'elif', 'if', 'while',
                                                                        'until', '{', '!'))

    def word_start(self) -> bool:
        return self.i == 0 or self.text[self.i - 1] in ' \t\n;|&('

    def redirection(self, fd: str) -> None:
        text, n = self.text, self.n
        for op in ('<<<', '<<-', '<<', '&>>', '&>', '>>', '>|', '<>', '>&', '<&', '>', '<'):
            if text.startswith(op, self.i):
                break
        self.i += len(op)
        if op in ('>&', '<&'):
            k = self.i
            while k < n and text[k] in ' \t':
                k += 1
            m = re.match(r'[0-9]+-?|-', text[k:])
            if m and (k + m.end() >= n or text[k + m.end()] in META):
                self.tokens.append(('redir', Redir('dup', fd)))
                self.i = k + m.end()
                return
            op = '&>' if op == '>&' else '<'
        while self.i < n and text[self.i] in ' \t':
            self.i += 1
        if op in ('<<', '<<-'):
            word = self.word()
            delimiter = ''.join(p.text for p in word.parts if p.kind == 'lit') if word.parts else word.raw
            redir = Redir('<<', fd, word, '', expand=not word.quoted)
            redir.delimiter = delimiter  # type: ignore[attr-defined]
            redir.dash = op == '<<-'  # type: ignore[attr-defined]
            self.pending.append(redir)
            self.tokens.append(('redir', redir))
            return
        substitution = text.startswith(('<(', '>('), self.i) and op in ('<', '>', '>>', '&>', '&>>', '>|', '<>')
        target = self.word() if self.i < n and (text[self.i] not in META or substitution) else None
        self.tokens.append(('redir', Redir(op, fd, target)))

    def heredocs(self) -> None:
        text, n = self.text, self.n
        for redir in self.pending:
            lines = []
            while self.i < n:
                end = text.find('\n', self.i)
                end = n if end < 0 else end
                line = text[self.i:end].rstrip('\r')
                self.i = end + 1
                check = line.lstrip('\t') if getattr(redir, 'dash', False) else line
                if check == getattr(redir, 'delimiter', ''):
                    break
                lines.append(line.lstrip('\t') if getattr(redir, 'dash', False) else line)
            redir.body = '\n'.join(lines) + ('\n' if lines else '')
        self.pending = []


def expansions(text: str) -> list[Part]:
    """The parts of a text the shell expands and the reader does not read by value: an arithmetic text, an array's
    index, an extended pattern."""
    if '$' not in text and '`' not in text:
        return []
    return [part for part in BashLexer(text).word(stop=set()).parts if part.kind != 'lit']


def held(text: str) -> Word | None:
    """The command substitutions inside such a text, as a word, or None."""
    word = Word(expansions(text), text)
    return word if has_sub(word) else None


def balanced(text: str) -> bool:
    """Whether every `)` in an arithmetic text closes a `(` before it, and every `(` is closed."""
    depth = 0
    for c in text:
        depth += (c == '(') - (c == ')')
        if depth < 0:
            return False
    return depth == 0


MAX_NESTING = 64


@dataclass
class Node:
    """A bash compound command, or a list, an `&&`/`||` list or a pipe of commands. Its `items`: a list's and an
    `&&`/`||` list's parts, a pipe's stages, a group's or a subshell's commands (the redirections written after a
    compound command come last, as a command of their own), an `if`'s conditions and bodies in turn (an `else` body
    last), a `case`'s arms, a loop's condition (`while`, `until`) and body, a definition's body."""
    kind: str  # 'list', 'andor', 'pipe', 'group', 'sub', 'if', 'case', 'loop', 'def'
    items: list = field(default_factory=list)
    # 'list': each part run in the background; 'andor': each operator; 'case': how each arm ends (`;;`, `;&`, `;;&`)
    ops: list = field(default_factory=list)
    head: Simple | None = None  # the command whose substitutions run first: a `for` list's, a `case` word's
    # 'loop': its variable, its words when each is literal (else None), and the words as written
    loop: tuple | None = None
    name: str | None = None  # 'def': the function's name
    full: bool = False  # 'case': an arm's pattern is `*`, so some arm always runs


def arithmetic_names(text: str) -> list[str]:
    return [one or other for one, other in ARITH_NAMES.findall(without_substitutions(text))]


def without_substitutions(text: str) -> str:
    """An arithmetic text without its command substitutions: what one assigns stays in it."""
    for part in expansions(text):
        if part.kind == 'sub':
            text = text.replace(f'$({part.text})', ' ').replace(f'`{part.text}`', ' ')
        elif part.kind == 'arith':
            text = text.replace(part.text, without_substitutions(part.text))
    return text


def loop_words(word: Word) -> list[str] | None:
    """The words a word of a `for` list becomes, its braces and ranges expanded, or None when they are not known (an
    expansion, a glob). Of a long range of integers, the first and the last stand for all."""
    out = []
    for each in braces(word) or [word]:
        text = each.literal()
        open_text = ''.join(part.text for part in each.parts if part.kind == 'lit' and not part.quoted)
        if text is None:
            return None
        if not GLOB_CHARS.search(open_text):
            if text or any(part.quoted for part in each.parts):  # `{,}` makes empty words, which bash drops
                out.append(text)
            continue
        m = RANGE.fullmatch(text) if text == open_text else None
        if m is None or GLOB_CHARS.search(m.group(1) + m.group(6)):
            return None
        if m.group(2) is not None:
            first, last = int(m.group(2)), int(m.group(3))
            made = [m.group(2), m.group(3)] if abs(last - first) > 8 else [
                str(k) for k in range(first, last + (1 if last >= first else -1), 1 if last >= first else -1)]
        else:
            first, last = ord(m.group(4)), ord(m.group(5))
            made = [chr(k) for k in range(first, last + (1 if last >= first else -1), 1 if last >= first else -1)]
        out += [m.group(1) + part + m.group(6) for part in made]
    return out


def has_sub(word: Word) -> bool:
    """Whether a word holds a command substitution, in its own parts or in a parameter expansion's default, or a
    default the expansion assigns (`${X:=y}`)."""
    return any(part.kind == 'sub' or part.kind == 'arith' and held(part.text) is not None or
               part.kind == 'var' and part.arg is not None and
               (part.op in ('=', ':=') or has_sub(part.arg))
               for part in word.parts)


def exit_of(words: list[Word]) -> tuple[str, int | None] | None:
    """The early exit a bash command makes, read after quote removal and behind `command` and `builtin`: `exit`, or a
    `break`, `continue` or `return` with the loops it leaves (1 with no operand, None when the operand cannot be read
    as a count, so the outermost). None when the command makes no exit the parser can see."""
    k = 0
    while k < len(words) and words[k].literal() in ('command', 'builtin'):
        k += 1
        while k < len(words) and words[k].literal() in ('-p', '--'):
            k += 1
    head = words[k].literal() if k < len(words) else None
    if head not in EXIT_WORDS and head != 'exit':
        return None
    count = words[k + 1].literal() if k + 1 < len(words) else '1'
    return head, int(count) if count is not None and count.isdigit() else None  # type: ignore[return-value]


class BashParser:
    """Bash's grammar over the lexer's tokens: lists of `&&`/`||` lists of pipes of commands, simple or compound.
    Text that ends early (an `if` with no `fi`) is read up to its end."""

    def __init__(self, tokens: list, lexer: BashLexer) -> None:
        self.tokens, self.lexer, self.k, self.depth = tokens, lexer, 0, 0
        self.leaves: list[Simple] = []  # the simple commands, in the order the text holds them

    def peek(self) -> tuple:
        return self.tokens[self.k] if self.k < len(self.tokens) else ('end', None)

    def word(self, *names: str) -> str | None:
        """The unquoted word at this point when it is one of `names`, else None."""
        kind, value = self.peek()
        return value.raw if kind == 'word' and not value.quoted and value.raw in names else None

    def take(self, *names: str) -> bool:
        if self.word(*names) is None and self.peek() not in [('op', n) for n in names]:
            return False
        self.k += 1
        return True

    def skip(self, *ops: str) -> None:
        while self.peek() in [('op', op) for op in ops]:
            self.k += 1

    def leaf(self, **fields) -> Simple:
        simple = Simple(**fields)
        self.leaves.append(simple)
        return simple

    def parse_list(self, ends: tuple = ()) -> Node:
        node = Node('list')
        while True:
            self.skip('\n', ';', '&')
            kind, value = self.peek()
            if kind == 'end' or kind == 'op' and value in (')', ';;', ';;&', ';&') or self.word(*ends):
                return node
            start = self.k
            node.items.append(self.parse_andor())
            node.ops.append(self.peek() == ('op', '&'))
            if self.k == start:
                self.k += 1  # a token no command starts with: read on past it

    def parse_andor(self):
        items, ops = [self.parse_pipeline()], []
        while self.peek() in (('op', '&&'), ('op', '||')):
            ops.append(self.peek()[1])
            self.k += 1
            self.skip('\n')  # bash reads on: `a &&` at a line's end continues on the next line
            items.append(self.parse_pipeline())
        return Node('andor', items, ops) if ops else items[0]

    def parse_pipeline(self):
        negated = False
        while (prefix := self.word('!', 'time')) is not None:
            self.k += 1
            negated = negated or prefix == '!'
            while prefix == 'time' and self.word('-p', '--'):
                self.k += 1  # `time -p` and `time --`: the reserved word's own options
        stages = [self.parse_command()]
        while self.peek() in (('op', '|'), ('op', '|&')):
            self.k += 1
            self.skip('\n')
            stages.append(self.parse_command())
        for index, stage in enumerate(stages):
            if isinstance(stage, Simple):
                stage.stage = index
        if negated and isinstance(stages[0], Simple):
            stages[0].dropped = True
        return Node('pipe', stages) if len(stages) > 1 else stages[0]

    def parse_command(self):
        self.depth += 1
        try:
            if self.depth > MAX_NESTING:
                raise Unreadable(NESTED)
            node = self.compound()
        finally:
            self.depth -= 1
        if node is None:
            return self.simple()
        redirs = []
        while self.peek()[0] == 'redir':
            redirs.append(self.peek()[1])
            self.k += 1
        return Node('group', [node, self.leaf(redirs=redirs)]) if redirs else node

    def compound(self):
        kind, value = self.peek()
        if (kind, value) == ('op', '('):
            self.k += 1
            body = self.parse_list()
            self.take(')')
            return Node('sub', [body])
        if kind == 'arith':
            self.k += 1
            within = held(value)
            return self.leaf(arith=value, integers=arithmetic_names(value), extra=[within] if within else [])
        reserved = self.word('{', 'if', 'while', 'until', 'for', 'select', 'case', 'function', 'coproc', '[[')
        if reserved is None:
            return None
        self.k += 1
        if reserved == '{':
            body = self.parse_list(('}',))
            self.take('}')
            return Node('group', [body])
        if reserved == 'if':
            items = []
            while True:
                items.append(self.parse_list(('then',)))
                self.take('then')
                items.append(self.parse_list(('elif', 'else', 'fi')))
                if not self.take('elif'):
                    break
            if self.take('else'):
                items.append(self.parse_list(('fi',)))
            self.take('fi')
            return Node('if', items)
        if reserved in ('while', 'until'):
            cond = self.parse_list(('do',))
            self.take('do')
            body = self.parse_list(('done',))
            self.take('done')
            return Node('loop', [cond, body], loop=(None, None, []))
        if reserved in ('for', 'select'):
            return self.for_loop(reserved)
        if reserved == 'case':
            return self.case()
        if reserved == 'function':
            name = self.peek()[1].literal() if self.peek()[0] == 'word' else None
            self.k += 1
            if self.tokens[self.k:self.k + 2] == [('op', '('), ('op', ')')]:
                self.k += 2  # `function name() { ... }`
            return self.definition(name)
        if reserved == 'coproc':
            after = self.tokens[self.k + 1] if self.k + 1 < len(self.tokens) else ('end', None)
            if self.peek()[0] == 'word' and (after == ('op', '(') or after[0] == 'word' and after[1].raw == '{'):
                self.k += 1  # `coproc NAME { ... }`
            return Node('list', [self.parse_command()], [True])  # it runs in the background
        words = []  # `[[ ... ]]`: its words are no command, but their substitutions run to build the test
        while self.k < len(self.tokens) and not (self.peek()[0] == 'word' and self.peek()[1].raw == ']]'):
            if self.peek()[0] == 'word':
                words.append(self.peek()[1])
            self.k += 1
        if self.k >= len(self.tokens):
            self.lexer.problem(UNCLOSED)
        self.k += 1
        return self.leaf(extra=words if any(has_sub(w) for w in words) else [], dropped=True)

    def for_loop(self, keyword: str) -> Node:
        """`for NAME in WORDS`: the words are read by value when each is literal and holds no glob, so the loop surely
        runs once per word; `select`, a list with any other word, `for NAME` (the parameters) and `for ((...))` may run
        their body no times. A body may stand in `{ ...; }` in place of `do ...; done`."""
        kind, value = self.peek()
        name, words, head = (value.raw if kind == 'word' else None), None, None
        found: list[Word] = []
        if kind == 'word':
            self.k += 1
            if self.take('in'):
                while self.peek()[0] == 'word':
                    found.append(self.peek()[1])
                    self.k += 1
                subs = [w for w in found if has_sub(w)]
                head = self.leaf(extra=subs) if subs else None  # the list's substitutions run once, before the loop
                literal = [loop_words(w) for w in found]
                if keyword == 'for' and None not in literal:
                    words = [word for made in literal for word in made]  # type: ignore[union-attr]
        else:
            # `for (( ...; ...; ... ))`: its words and redirections are an arithmetic text
            header, depth = [], 0
            while self.k < len(self.tokens):
                kind, value = self.peek()
                depth += ((kind, value) == ('op', '(')) - ((kind, value) == ('op', ')'))
                header += [value] if kind == 'word' else [value.target] if kind == 'redir' and value.target else []
                self.k += 1
                if depth <= 0:
                    break
            head = self.leaf(extra=[w for w in header if has_sub(w)],
                             integers=arithmetic_names(' ; '.join(w.raw for w in header)))
        self.skip(';', '\n')
        end = '}' if self.take('{') else 'done'
        if end == 'done':
            self.take('do')
        body = self.parse_list((end,))
        self.take(end)
        variable = name if name is not None and NAME.fullmatch(name) else None
        return Node('loop', [body], head=head, loop=(variable, words, found))

    def case(self) -> Node:
        found = []
        while self.peek()[0] == 'word' and self.word('in') is None:
            found.append(self.peek()[1])
            self.k += 1
        self.take('in')
        node = Node('case', head=self.leaf(extra=found) if any(has_sub(w) for w in found) else None)
        self.skip('\n')
        while self.k < len(self.tokens) and not self.take('esac'):
            # a pattern's words are no command: the lexer marks its `(`, `|` and `)`; their substitutions are read
            # before any arm, though bash runs those of a later pattern only when no earlier one matched
            while self.k < len(self.tokens) and self.peek() != ('op', 'pat)'):
                node.full = node.full or self.word('*') is not None
                if self.peek()[0] == 'word' and has_sub(self.peek()[1]):
                    node.head = node.head or self.leaf()
                    node.head.extra = [*node.head.extra, self.peek()[1]]
                self.k += 1
            self.k += 1
            node.items.append(self.parse_list(('esac',)))
            ending = self.peek()
            node.ops.append(ending[1] if self.take(';;', ';;&', ';&') else ';;')
            self.skip('\n')
        return node

    def definition(self, name: str | None) -> Node:
        """A function definition, which takes effect where it stands; its body runs where the function is called."""
        self.skip('\n')
        body = self.parse_command()
        if not isinstance(body, Node) or body.kind not in ('group', 'sub'):
            self.lexer.problem(FUNCTION_BODY)  # a body written as a loop, an `if`, a `case`, a test
        return Node('def', [body], name=name)

    def simple(self):
        node = self.leaf()
        while self.peek()[0] in ('word', 'redir', 'arith'):
            kind, value = self.peek()
            self.k += 1
            if kind == 'redir':
                node.redirs.append(value)
            elif kind == 'arith':
                node.arith = value
                continue
            else:
                bare = not node.words and value.parts and not value.parts[0].quoted
                if bare and (elements := self.array(value)) is not None:
                    m = ASSIGNMENT.match(value.raw)
                    node.arrays.append((m.group(1), m.group(2), elements))  # type: ignore[union-attr]
                    node.extra = [*node.extra, *elements]
                    continue
                value = self.first_element(value)
                item = ARRAY_ITEM.match(value.raw) if bare else None
                if bare and (m := ASSIGNMENT.match(value.raw)):
                    node.assigns.append((m.group(1), m.group(2), strip_prefix(value, len(m.group(0)))))
                elif item and item.group(2) == '0':  # `$NAME` reads the element 0
                    node.assigns.append((item.group(1), item.group(3), strip_prefix(value, len(item.group(0)))))
                elif item:
                    node.nonliteral.append(item.group(1))
                    node.extra = [*node.extra, value]
                else:
                    node.words.append(value)
        if len(node.words) == 1 and not node.assigns and self.tokens[self.k:self.k + 2] == [('op', '('), ('op', ')')]:
            self.k += 2  # `name() { ... }`
            self.leaves.remove(node)
            return self.definition(node.words[0].literal())
        return node


    def array(self, word: Word) -> list[Word] | None:
        """The elements of `NAME=(a b)` or `NAME+=(a b)`, read past; None when the word opens no list of words."""
        if not ASSIGNMENT.fullmatch(word.raw) or self.peek() != ('op', '('):
            return None
        at, elements = self.k + 1, []
        while at < len(self.tokens) and (self.tokens[at][0] == 'word' or self.tokens[at] == ('op', '\n')):
            if self.tokens[at][0] == 'word':
                element = self.tokens[at][1]
                key = re.match(r'\[[^\]]*\]\+?=', element.raw)
                elements.append(strip_prefix(element, len(key.group(0))) if key else element)
            at += 1
        if at >= len(self.tokens) or self.tokens[at] != ('op', ')'):
            return None
        self.k = at + 1
        return elements

    def first_element(self, word: Word) -> Word:
        """For `NAME=(a b)`, the word with the first element's text, which is what `$NAME` reads. The list itself is
        still read after it, as the subshell it looks like."""
        after = self.tokens[self.k:self.k + 2]
        m = ASSIGNMENT.fullmatch(word.raw)
        if not m or m.group(2) != '=' or len(after) < 2 or after[0] != ('op', '(') or after[1][0] != 'word':
            return word
        first = after[1][1]
        key = re.match(r'\[[^\]]*\]\+?=', first.raw)
        first = strip_prefix(first, len(key.group(0))) if key else first
        return Word(word.parts + first.parts, word.raw + first.raw)


def parse_bash(text: str) -> Script:
    lexer = BashLexer(text)
    try:
        parser = BashParser(lexer.run(), lexer)
        tree = parser.parse_list()
        while parser.k < len(parser.tokens):  # a stray `)` or `;;` ends no list here: read on past it
            parser.k += 1
            more = parser.parse_list()
            tree.items += more.items
            tree.ops += more.ops
    except Unreadable as error:
        return Script(dialect='bash', problems=lexer.problems + [NESTED if error.args == (NESTED,) else UNREADABLE])
    return Script(parser.leaves, 'bash', lexer.problems, tree=tree)


def strip_prefix(word: Word, count: int) -> Word:
    """The word without its first `count` characters of literal text (an assignment's `NAME=`)."""
    parts = []
    left = count
    for part in word.parts:
        if left and part.kind == 'lit':
            if len(part.text) <= left:
                left -= len(part.text)
                continue
            parts.append(Part('lit', part.text[left:], part.quoted))
            left = 0
            continue
        parts.append(part)
    return Word(parts, word.raw[count:])


def tildes(value: Word) -> Word:
    """An assignment's value with the tildes bash expands there marked: one that starts it or follows a `:`, and runs
    to a `/`, a `:` or its end."""
    parts: list[Part] = []
    for k, part in enumerate(value.parts):
        if part.kind != 'lit' or part.quoted:
            parts.append(part)
            continue
        text, at = part.text, 0
        for m in re.finditer(r'~[^/:~]*', text):
            opens = text[m.start() - 1] == ':' if m.start() else k == 0
            if not opens or m.end() == len(text) and k < len(value.parts) - 1:
                continue
            if m.start() > at:
                parts.append(Part('lit', text[at:m.start()]))
            parts.append(Part('tilde', m.group(0)[1:]))
            at = m.end()
        if at < len(text):
            parts.append(Part('lit', text[at:]))
    return Word(parts, value.raw)


def braces(word: Word) -> list[Word] | None:
    """The words bash makes of a word by its unquoted `{a,b}`; None when they are more than MAX_BRACE_WORDS."""
    atoms: list = []
    for part in word.parts:
        atoms += list(part.text) if part.kind == 'lit' and not part.quoted else [part]
    if '{' not in atoms:
        return [word]
    made = spread(atoms) if atoms.count('{') <= MAX_BRACE_WORDS else None
    if made is None:
        return None
    out = []
    for each in made:
        parts: list[Part] = []
        for literal, run in itertools.groupby(each, key=lambda atom: isinstance(atom, str)):
            parts += [Part('lit', ''.join(run))] if literal else run
        out.append(Word(parts, word.raw))
    return out


def spread(atoms: list) -> list[list] | None:
    for at, atom in enumerate(atoms):
        if atom != '{':
            continue
        depth, cuts = 0, [at]
        for end in range(at, len(atoms)):
            depth += (atoms[end] == '{') - (atoms[end] == '}')
            if depth == 0 or depth == 1 and atoms[end] == ',':
                cuts.append(end)
            if depth == 0:
                break
        if depth or len(cuts) < 3:
            continue  # not closed, or no `,` of its own: bash leaves it as written
        tails = spread(atoms[cuts[-1] + 1:])
        heads = [spread(atoms[i + 1:j]) for i, j in itertools.pairwise(cuts)]
        if tails is None or None in heads or sum(map(len, heads)) * len(tails) > MAX_BRACE_WORDS:
            return None
        return [atoms[:at] + head + tail for some in heads for head in some for tail in tails]
    return [atoms]


# ---------------------------------------------------------------- PowerShell

PS_STOP = set(' \t\n;|&(){}<>')
PS_ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '0': '\0', 'a': '\a', 'b': '\b', 'e': '\x1b', 'f': '\f', 'v': '\v'}


class PsLexer:
    def __init__(self, text: str) -> None:
        self.text = text[:MAX_TEXT]
        self.n = len(self.text)
        self.i = 0
        self.problems: list[str] = [TRUNCATED] if len(text) > MAX_TEXT else []

    def variable(self, parts: list[Part], quoted: bool) -> None:
        text, n = self.text, self.n
        k = self.i + 1
        if k < n and text[k] == '{':
            end = text.find('}', k)
            end = n if end < 0 else end
            parts.append(Part('var', text[k + 1:end], quoted, dialect='powershell'))
            self.i = end + 1
            return
        if k < n and text[k] == '(':
            end = matching(text, k, '(', ')', 'powershell')
            parts.append(Part('sub', text[k + 1:end - 1], quoted, dialect='powershell'))
            self.i = end
            return
        m = re.match(r'(?:[A-Za-z]+:(?!:))?[A-Za-z0-9_?]+|[$^_?]', text[k:])
        if not m:
            parts.append(Part('lit', '$', quoted))
            self.i = k
            return
        parts.append(Part('var', m.group(0), quoted, dialect='powershell'))
        self.i = k + m.end()

    def word(self) -> Word:
        text, n = self.text, self.n
        start = self.i
        parts: list[Part] = []
        buf: list[str] = []

        def flush() -> None:
            if buf:
                parts.append(Part('lit', ''.join(buf)))
                buf.clear()

        while self.i < n:
            c = text[self.i]
            if c in PS_STOP:
                if c == '{' or c == '(':
                    if c == '(' and buf and not parts:
                        pass
                    flush()
                    end = matching(text, self.i, c, '}' if c == '{' else ')', 'powershell')
                    kind = 'block' if c == '{' else 'sub'
                    inner = text[self.i + 1:end - 1]
                    if kind == 'block' and not inner.strip():
                        parts.append(Part('lit', '{}'))
                    else:
                        parts.append(Part(kind, inner, dialect='powershell', op='paren' if c == '(' else None))
                    self.i = end
                    continue
                break
            if c == '`':
                if self.i + 1 < n:
                    if text[self.i + 1] == '\n':
                        self.i += 2
                        continue
                    flush()
                    parts.append(Part('lit', text[self.i + 1], True))
                self.i += 2
                continue
            if c in PS_SINGLE:
                flush()
                k = self.i + 1
                out = []
                while k < n:
                    if text[k] in PS_SINGLE:
                        if k + 1 < n and text[k + 1] in PS_SINGLE:
                            out.append("'")
                            k += 2
                            continue
                        break
                    out.append(text[k])
                    k += 1
                parts.append(Part('lit', ''.join(out), True))
                self.i = k + 1
                continue
            if c in PS_DOUBLE:
                flush()
                self.i += 1
                self.double(parts)
                continue
            if c == '@' and self.i + 1 < n and text[self.i + 1] in '\'"' and re.match(
                    r'[ \t]*\r?\n', text[self.i + 2:]):
                flush()
                quote = text[self.i + 1]
                close = '\n' + quote + '@'
                body_start = text.index('\n', self.i) + 1
                end = text.find(close, body_start - 1)
                end = n if end < 0 else end
                body = text[body_start:end] if end > body_start else ''
                if quote == "'":
                    parts.append(Part('lit', body, True))
                else:
                    sub = PsLexer(body)
                    sub.i = 0
                    sub.double_text(parts)
                self.i = min(n, end + len(close))
                continue
            if c == '@' and self.i + 1 < n and text[self.i + 1] in '({':
                flush()
                closer = ')' if text[self.i + 1] == '(' else '}'
                end = matching(text, self.i + 1, text[self.i + 1], closer, 'powershell')
                kind = 'sub' if closer == ')' else 'expr'
                parts.append(Part(kind, text[self.i + 2:end - 1], dialect='powershell'))
                self.i = end
                continue
            if c == '$':
                flush()
                self.variable(parts, False)
                continue
            if c == '[' and not buf and not parts:
                end = matching(text, self.i, '[', ']', 'powershell')
                k = end
                m = re.match(r'::[A-Za-z_][A-Za-z0-9_]*', text[k:])
                if m:
                    k += m.end()
                    if k < n and text[k] == '(':
                        k = matching(text, k, '(', ')', 'powershell')
                parts.append(Part('expr', text[self.i:k]))
                self.i = k
                continue
            buf.append(c)
            self.i += 1
        flush()
        return Word(parts, text[start:self.i])

    def double(self, parts: list[Part]) -> None:
        text, n = self.text, self.n
        buf: list[str] = []
        had = False
        while self.i < n:
            c = text[self.i]
            if c in PS_DOUBLE:
                if self.i + 1 < n and text[self.i + 1] in PS_DOUBLE:
                    buf.append('"')
                    self.i += 2
                    continue
                break
            if c == '`' and self.i + 1 < n:
                buf.append(PS_ESCAPES.get(text[self.i + 1], text[self.i + 1]))
                self.i += 2
                continue
            if c == '$' and self.i + 1 < n and re.match(r'[A-Za-z_{(?$^]', text[self.i + 1]):
                if buf:
                    parts.append(Part('lit', ''.join(buf), True))
                    buf.clear()
                self.variable(parts, True)
                had = True
                continue
            buf.append(c)
            self.i += 1
        self.i += 1
        if buf or not had:
            parts.append(Part('lit', ''.join(buf), True))

    def double_text(self, parts: list[Part]) -> None:
        self.text = self.text + '"'
        self.n = len(self.text)
        self.double(parts)


# the statements and the pipeline stage whose script blocks PowerShell runs once per pass
# one statement, and the texts between quotes in it, up to a variable each
PS_STATEMENT = re.compile(r'''(?:"(?:[^"`]|`.)*"|'[^']*'|(?<=\+)\s*\n|[^;\n"'])*''')
PS_TEXTS = re.compile(r'''"([^"$]*)[^"]*"|'([^']*)\'''')
PS_LOOPS = {'foreach', 'for', 'while', 'do', 'foreach-object', '%'}
PS_LABEL = re.compile(r':[A-Za-z_][A-Za-z0-9_]*')
# `foreach(` and `for(`: a loop keyword written with no space before its parenthesis
PS_TIGHT_LOOP = re.compile(r'(?:foreach|for)(?=\()', re.IGNORECASE)
# how deeply the reader reads `( )` groups standing for a command inside one another; deeper is refused
PS_MAX_NESTING = 64
# `$name` or `${name}` (a scope such as `env:` included) right before an assignment operator.
def blanks(text: str, at: int) -> int:
    """The offset of the first character from `at` on that is no blank."""
    while at < len(text) and text[at] in ' \t':
        at += 1
    return at


PS_ASSIGN = re.compile(r'\$(?:\{([^}]+)\}|((?:[A-Za-z]+:)?[A-Za-z_][A-Za-z0-9_]*))(?=\s*[-+*/%]?=(?!=))')


def parse_powershell(text: str, depth: int = 0) -> Script:
    lexer = PsLexer(text)
    try:
        return _parse_powershell(lexer, depth)
    except Unreadable as error:
        nested = [NESTED] if error.args and error.args[0] == NESTED else []
        return Script(dialect='powershell', problems=lexer.problems + [UNREADABLE] + nested)


def _parse_powershell(lexer: PsLexer, depth: int = 0) -> Script:
    script = Script(dialect='powershell', problems=list(lexer.problems), text=lexer.text)
    t, n = lexer.text, lexer.n
    pipeline = 0
    stage = 0
    current = Simple(pipeline=pipeline, stage=stage)
    loop_count = 0
    pending_loop = 0  # a loop statement whose block starts on a later line

    def finish(next_pipeline: bool) -> None:
        nonlocal current, pipeline, stage, loop_count, pending_loop
        if current.words or current.assigns or current.redirs or current.assigned:
            first = current.words[0] if current.words else None
            if first is not None and len(current.words) > 1 and PS_LABEL.fullmatch(first.raw):
                first = current.words[1]  # a loop's label (`:outer foreach ...`) stands before its keyword
            if first is not None and not first.quoted and first.raw.lower() in PS_LOOPS:
                loop_count += 1
                current.loop_body = loop_count
                has_block = any(p.kind == 'block' for w in current.words for p in w.parts)
                pending_loop = 0 if has_block else loop_count
            elif pending_loop and first is not None and first.parts and first.parts[0].kind == 'block':
                current.loop_body = pending_loop
                pending_loop = 0
            else:
                pending_loop = 0
            script.commands.append(current)
        if next_pipeline:
            pipeline += 1
            stage = 0
        else:
            stage += 1
        current = Simple(pipeline=pipeline, stage=stage)

    list_start = 0  # the first command of the `&&`/`||` chain being read
    last = -1
    while lexer.i < n:
        if lexer.i == last:
            # every pass consumes at least one character, so no input can make the loop run without end
            raise Unreadable(f'the PowerShell reader cannot move past character {lexer.i}')
        last = lexer.i
        c = t[lexer.i]
        if c in ' \t\r':
            lexer.i += 1
            continue
        if c == '`' and lexer.i + 1 < n and t[lexer.i + 1] == '\n':
            lexer.i += 2
            continue
        if c == '#':
            end = t.find('\n', lexer.i)
            lexer.i = n if end < 0 else end
            continue
        if t.startswith('<#', lexer.i):
            end = t.find('#>', lexer.i)
            lexer.i = n if end < 0 else end + 2
            continue
        if t.startswith(('&&', '||'), lexer.i):
            finish(True)
            current.after = t[lexer.i:lexer.i + 2] if t.startswith('&&', lexer.i) else ''
            lexer.i += 2
            continue
        if c in '\n;':
            finish(True)
            list_start = len(script.commands)
            lexer.i += 1
            continue
        if c == '|':
            finish(False)
            lexer.i += 1
            continue
        if c == '&' and not current.words:
            current.words.append(Word([Part('lit', '&')], '&'))
            current.starts.append(lexer.i)
            lexer.i += 1
            continue
        if c == '&':
            finish(True)
            for command in script.commands[list_start:]:
                command.background = True  # PowerShell 7's `&` starts the whole chain as a job
            list_start = len(script.commands)
            lexer.i += 1
            continue
        if c == '}' or c == ')':
            lexer.i += 1
            continue
        if c == '(' and not current.words:
            if depth >= PS_MAX_NESTING:
                raise Unreadable(NESTED)
            end = matching(t, lexer.i, '(', ')', 'powershell')
            inner = parse_powershell(t[lexer.i + 1:end - 1], depth + 1)
            if UNREADABLE in inner.problems:
                raise Unreadable(NESTED if NESTED in inner.problems else 'a group the PowerShell reader cannot read')
            for command in inner.commands:
                command.paren = True
                command.pipeline += 10_000 * (pipeline + 1)
                command.starts = [s + lexer.i + 1 for s in command.starts]
                script.commands.append(command)
            lexer.i = end
            # a member access or index after the group (`(...).Delete()`) is part of the expression
            m = re.match(r'(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\([^)]*\))?|\[[^\]]*\])*', t[lexer.i:])
            lexer.i += m.end() if m else 0
            continue
        m = re.match(r'(\d|\*)?(>>|>&1|>&2|>)', t[lexer.i:])
        if m or c == '<':
            if c == '<':
                op, fd, length = '<', '', 1
            else:
                fd, op, length = m.group(1) or '', m.group(2), m.end()
            lexer.i += length
            if op in ('>&1', '>&2'):
                current.redirs.append(Redir('dup', fd))
                continue
            while lexer.i < n and t[lexer.i] in ' \t':
                lexer.i += 1
            target = lexer.word() if lexer.i < n and t[lexer.i] not in '\n;|' else None
            current.redirs.append(Redir(op, fd, target))
            continue
        if c == '.' and not current.words and lexer.i + 1 < n and t[lexer.i + 1] in ' \t':
            current.words.append(Word([Part('lit', '.')], '.'))
            current.starts.append(lexer.i)
            lexer.i += 1
            continue
        if t.startswith('--%', lexer.i) and current.words:
            # stop-parsing: up to the line's end or a pipe, the text goes to the native program as cmd-style
            # arguments, `%NAME%` expanded from the environment
            stop = re.search(r'[\n|]', t[lexer.i:])
            end = n if stop is None else lexer.i + stop.start()
            segment = t[lexer.i + 3:end]
            k = 0
            while k < len(segment):
                if segment[k] in ' \t\r':
                    k += 1
                    continue
                piece, after = cmd_word(segment, k)
                if after == k:
                    piece, after = Word([Part('lit', segment[k])], segment[k]), k + 1
                current.words.append(piece)
                current.starts.append(lexer.i + 3 + k)
                k = after
            lexer.i = end
            continue
        word_start = lexer.i
        head = PS_ASSIGN.match(t, lexer.i) if not current.words and not current.assigned else None
        tight = PS_TIGHT_LOOP.match(t, lexer.i) if not current.words and not current.assigned else None
        if tight:
            # the keyword is a word of its own; the parenthesis and the block after it are read as its next word
            word = Word([Part('lit', tight.group(0))], tight.group(0))
            lexer.i = tight.end()
        elif head:
            word = Word([Part('var', head.group(1) or head.group(2), dialect='powershell')], head.group(0))
            lexer.i += len(head.group(0))
        else:
            word = lexer.word()
        if not word.raw:
            lexer.i += 1
            continue
        if not current.words and not current.assigned and len(word.parts) == 1 and word.parts[0].kind == 'var':
            k = lexer.i
            while k < n and t[k] in ' \t':
                k += 1
            am = re.match(r'([-+*/%]?=|\?\?=)(?!=)', t[k:])
            if am:
                name = word.parts[0].text
                lexer.i = k + am.end()
                while lexer.i < n and t[lexer.i] in ' \t':
                    lexer.i += 1
                rest = PsLexer(t)
                rest.i = lexer.i
                save = lexer.i
                value = rest.word() if lexer.i < n else Word([Part('lit', '')], '')
                after = blanks(t, rest.i)
                environment = name.lower().startswith('env:')  # holds text, so `+` joins it
                while environment and t[after:after + 1] == '+' and value.raw:
                    rest.i = blanks(t, after + 1)
                    more = rest.word()
                    value = Word(value.parts + (more.parts or [Part('expr')]), t[lexer.i:rest.i])
                    after = blanks(t, rest.i)
                simple_value = (after >= n or t[after] in '\n;|}#') and value.raw and (
                    am.group(1) == '=' or am.group(1) == '+=' and environment)
                if simple_value and all(p.kind in ('lit', 'var') or (p.kind == 'sub' and p.op != 'paren')
                                        for p in value.parts) and not value.raw.startswith(('[', '(')):
                    current.assigns.append((name, am.group(1), value))
                    lexer.i = after
                    # a variable or a substitution's value may still be read; anything else is not literal
                    finish(True)
                    continue
                if name.lower() == 'env:path':
                    # an expression whose value is not computed here: each text written in it may stand in the list
                    held = [a or b for a, b in PS_TEXTS.findall(PS_STATEMENT.match(t, save).group(0))]
                    if held:
                        script.commands.append(Simple(pipeline=pipeline, stage=stage, assigns=[
                            (name, '=', Word([Part('lit', ';'.join(held), True)], ';'.join(held)))]))
                current.assigned = name
                current.nonliteral.append(name)
                lexer.i = save
                continue
        if current.words and len(word.parts) == 1 and word.parts[0].kind == 'expr' and word.raw.startswith('['):
            # in argument mode `[Type]::Member` is a bare word, not an expression
            word = Word([Part('lit', word.raw)], word.raw)
        current.words.append(word)
        current.starts.append(word_start)
    finish(True)
    return script


# ---------------------------------------------------------------- cmd

CMD_STOP = set(' \t\n&|()<>;')


def cmd_word(text: str, i: int, stop=CMD_STOP) -> tuple[Word, int]:
    n = len(text)
    start = i
    parts: list[Part] = []
    buf: list[str] = []
    quoted = False

    def flush() -> None:
        if buf:
            parts.append(Part('lit', ''.join(buf), quoted))
            buf.clear()

    while i < n:
        c = text[i]
        if c in stop and not quoted:
            break
        if c == '^' and not quoted and i + 1 < n:
            buf.append(text[i + 1])
            i += 2
            continue
        if c == '"':
            flush()
            quoted = not quoted
            i += 1
            continue
        if c in '%!':
            m = re.match(r'%%|%~?[0-9*]' if c == '%' else r'(?!)', text[i:])
            if c == '%' and text.startswith('%%', i):
                flush()
                parts.append(Part('var', text[i:i + 3], quoted, op='other', dialect='cmd'))
                i += 3
                continue
            close = text.find(c, i + 1)
            if close > i + 1 and re.fullmatch(r'[^%!\s"]+', text[i + 1:close]):
                flush()
                inner = text[i + 1:close]
                op = 'other' if ':' in inner else None
                parts.append(Part('var', inner.split(':', 1)[0], quoted, op=op, dialect='cmd'))
                i = close + 1
                continue
            if c == '%' and m:
                flush()
                parts.append(Part('var', text[i:i + m.end()], quoted, op='other', dialect='cmd'))
                i += m.end()
                continue
        buf.append(c)
        i += 1
    flush()
    return Word(parts, text[start:i]), i


def parse_cmd(text: str) -> Script:
    script = Script(dialect='cmd', problems=[TRUNCATED] if len(text) > MAX_TEXT else [])
    text = text[:MAX_TEXT]
    script.text = text
    n = len(text)
    i = 0
    pipeline = 0
    stage = 0
    current = Simple(pipeline=pipeline, stage=stage)

    # a `for` loop: its header up to `do` is read as now; its body, from `do` to the end of the line (or of the group
    # the loop stands in), runs once per pass
    loop_count = 0
    loop_state = ''  # '', 'header' or 'body'
    loop_depth = 0
    depth = 0

    def finish(next_pipeline: bool) -> None:
        nonlocal current, pipeline, stage
        if current.words or current.assigns or current.redirs or current.nonliteral:
            if loop_state == 'body':
                current.in_loop = loop_count
            script.commands.append(current)
        if next_pipeline:
            pipeline += 1
            stage = 0
        else:
            stage += 1
        current = Simple(pipeline=pipeline, stage=stage)

    last = -1
    while i < n:
        if i == last:
            # every pass consumes at least one character, so no input can make the loop run without end
            return Script(dialect='cmd', problems=script.problems + [UNREADABLE])
        last = i
        c = text[i]
        if c in ' \t\r;':
            i += 1
            continue
        if c == '@' and not current.words:
            i += 1
            continue
        if text.startswith(('&&', '||'), i):
            finish(True)
            current.after = '&&' if text.startswith('&&', i) else ''
            i += 2
            continue
        if c in '\n&()':
            finish(True)
            if c == '(':
                depth += 1
            elif c == ')':
                depth = max(0, depth - 1)
            if loop_state and ((c == '\n' and depth <= loop_depth) or (c == ')' and depth < loop_depth)):
                loop_state = ''
            i += 1
            continue
        if c == '|':
            finish(False)
            i += 1
            continue
        m = re.match(r'(\d)?(>>|>&\d|>|<&\d|<)', text[i:])
        if m:
            fd, op = m.group(1) or '', m.group(2)
            i += m.end()
            if '&' in op:
                current.redirs.append(Redir('dup', fd))
                continue
            while i < n and text[i] in ' \t':
                i += 1
            target, i = cmd_word(text, i) if i < n and text[i] not in '\n&|' else (None, i)
            current.redirs.append(Redir(op, fd, target))
            continue
        word_start = i
        setting = [w.raw.lower() for w in current.words] == ['set']
        # `set NAME=value`: the value runs to the end of the command, its `;` and blanks included, unless it is quoted;
        # `path value` sets PATH the same way
        whole = CMD_STOP - set(' \t;,=(') - (set() if depth else {')'})
        m = None if current.words else re.match(r'path(?:[ \t]*=|[ \t])[ \t]*(?=[^\s&|<>;=])', text[i:], re.IGNORECASE)
        if m:
            word, i = cmd_word(text, i + m.end(), whole)
            current.assigns.append(('PATH', '=', word))
            continue
        word, i = cmd_word(text, i, CMD_STOP - {';'} if text[i] in '"/' else whole) if setting else cmd_word(text, i)
        if not word.raw:
            i += 1
            continue
        if not current.words and not word.quoted and word.raw.lower() == 'for' and not loop_state:
            loop_count += 1
            loop_state, loop_depth = 'header', depth
        elif not current.words and not word.quoted and word.raw.lower() == 'do' and loop_state == 'header':
            # `do` opens the body: the command after it is the program
            finish(True)
            loop_state = 'body'
            continue
        if not current.words and word.raw.lower() == 'rem':
            end = text.find('\n', i)
            i = n if end < 0 else end
            continue
        if current.words and current.words[0].raw.lower() == 'set' and len(current.words) == 1:
            literal = ''.join(p.text for p in word.parts)
            if literal.startswith('/'):
                current.words.append(word)
                current.starts.append(word_start)
                continue
            if '=' in word.raw:
                name, _, _ = literal.partition('=')
                value = strip_prefix(Word([Part(p.kind, p.text, p.quoted, p.op, p.arg, p.dialect)
                                           for p in word.parts], word.raw), len(name) + 1)
                if current.words[0].raw.lower() == 'set':
                    current.assigns.append((name.strip(), '=', value))
                    current.words = []
                    current.starts = []
                    continue
        current.words.append(word)
        current.starts.append(word_start)
    finish(True)
    return script


# what a stdin script for pwsh or cmd may hold for the reader to judge it line by line: no continuation, comment,
# quote or here-string character, and no trailing pipe or list operator
STDIN_UNSAFE = re.compile('[`^#\'"\u2018\u2019\u201a\u201b\u201c\u201d\u201e]|@[\'"]|<#|#>|(?:\\||&&|\\|\\|)\\s*$')


def stdin_lines(text: str) -> list[str] | None:
    """A stdin script for pwsh or cmd as the lines those shells read (`\\r\\n` and a lone `\\r` end a line), or None
    when a line holds anything that could join lines or hide one, which the reader does not model."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if any(STDIN_UNSAFE.search(line) for line in lines):
        return None
    return [line for line in lines if line.strip()]


def parse(text: str, dialect: str) -> Script:
    if dialect == 'powershell':
        return parse_powershell(text)
    if dialect == 'cmd':
        return parse_cmd(text)
    return parse_bash(text)
