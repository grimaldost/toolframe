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

import re
from dataclasses import dataclass, field

NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
ASSIGNMENT = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?=)')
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
EXIT_UNSURE = ('a `break`, `continue` or `return` is held in a variable, or run by `eval` from one or through a '
               'wrapper, so where the loop or function it leaves ends cannot be read: write it as a plain word')
GLOB_CHARS = re.compile(r'[*?\[{]')  # a glob, or a brace bash may expand to no word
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
    opens: int = 0  # the subshells `(` opened just before it
    closes: int = 0  # the subshells `)` closed just after it
    arith: str | None = None
    after: str = ''  # the list operator before it: '&&' when it runs only if the command before succeeded
    # bash: a part the reader drops decides whether it runs or what its success means (a `[[ ]]` test, a `!`, an
    # `if`, a `case`, a function body, a `coproc` just before it, at any position): it is not sure to have run
    dropped: bool = False
    background: bool = False  # ended by `&`: bash and PowerShell run it apart, in a subshell or a job
    bg_list: int = 0  # the backgrounded list it belongs to: its commands share one state, apart from the rest
    inner_bg: int = 0  # the list ended by an inner `&` it belongs to, inside a backgrounded group
    fed_by: tuple[int, int] | None = None  # bash: the commands of the group or subshell piped into it
    loop: tuple[str, list[Word]] | None = None  # bash: a `for NAME in WORDS` loop's variable and its words
    in_loop: int = 0  # bash and cmd: the outermost loop it sits in (numbered from 1), or 0
    # PowerShell: a loop statement (`foreach`, `for`, `while`, `do`) or a `ForEach-Object` stage whose script blocks run
    # once per pass; the commands read from its blocks and conditions sit in this loop (numbered from 1), or 0
    loop_body: int = 0
    starts: list[int] = field(default_factory=list)  # PowerShell and cmd: where each word starts in the text read
    # bash: words the command does not run but whose substitutions run (a `[[ ]]` test's, a case word, a loop's list)
    extra: list[Word] = field(default_factory=list)
    cond: tuple = ()  # bash: the branches it sits in (an `if`'s or a `case`'s, or the command after `||`)
    function: str | None = None  # bash: the function whose body it is, run where the function is called
    # bash: a function definition, which takes effect where it stands: the name and the body's commands. It runs
    # nothing itself
    define: tuple[str, list] | None = None
    # bash, for a definition: whether it runs once, surely, in the caller's own shell (not in a branch, a loop, an
    # `&&`/`||` list, a pipe stage, the background, a `coproc`, a subshell or another function's body), and is the
    # text's only definition of its name. The reader follows only such a definition
    plain: bool = True
    # bash: the parser read it as a `break`, `continue` or `return` (in any form it follows: quoted, behind `command`
    # or `builtin`, in `eval`'s literal text), whether or not it leaves a loop of the caller's shell
    exits: bool = False


@dataclass
class Script:
    commands: list[Simple] = field(default_factory=list)
    dialect: str = 'bash'
    problems: list[str] = field(default_factory=list)
    text: str = ''  # PowerShell and cmd: the text read, which `starts` index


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
            return Part('var', name, quoted, op='other')
        for op in (':-', ':=', ':+', ':?', '-', '=', '+', '?'):
            if rest.startswith(op):
                sub = BashLexer(rest[len(op):])
                arg = sub.word(stop=set())
                if quoted:
                    for p in arg.parts:
                        p.quoted = True
                return Part('var', name, quoted, op=op, arg=arg)
        return Part('var', name, quoted, op='other')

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
                    end = matching(text, self.i, '(', ')', 'bash')
                    self.tokens.append(('arith', text[self.i + 2:end - 2]))
                    self.i = end
                    continue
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


def balanced(text: str) -> bool:
    """Whether every `)` in an arithmetic text closes a `(` before it, and every `(` is closed."""
    depth = 0
    for c in text:
        depth += (c == '(') - (c == ')')
        if depth < 0:
            return False
    return depth == 0


RESERVED_PREFIX = {'if', 'then', 'else', 'elif', 'do', 'while', 'until', '!', '{', 'time', 'coproc'}
RESERVED_END = {'fi', 'done', 'esac', '}'}


def has_sub(word: Word) -> bool:
    """Whether a word holds a command substitution, in its own parts or in a parameter expansion's default."""
    return any(part.kind == 'sub' or part.kind == 'var' and part.arg is not None and has_sub(part.arg)
               for part in word.parts)


def exit_of(words: list[Word]) -> tuple[str, int | None] | None:
    """The early exit a bash command makes, read after quote removal and behind `command` and `builtin`: its word and
    the loops a `break` or `continue` leaves (1 with no operand, None when the operand cannot be read as a count, so
    the outermost); `eval` with literal words makes the exit its text runs, reaching the outermost loop. None when the
    command is no early exit the parser can see."""
    k = 0
    while k < len(words) and words[k].literal() in ('command', 'builtin'):
        k += 1
        while k < len(words) and words[k].literal() in ('-p', '--'):
            k += 1
    if k >= len(words):
        return None
    head = words[k].literal()
    if head in EXIT_WORDS:
        if k + 1 >= len(words):
            return head, 1
        count = words[k + 1].literal()
        return head, int(count) if count is not None and count.isdigit() else None
    if head == 'eval':
        texts = [w.literal() for w in words[k + 1:]]
        if any(t is None for t in texts):
            return None  # the reader reads the expanded text and refuses an exit in it (`EXIT_UNSURE`)
        found = text_exit(' '.join(texts))  # type: ignore[arg-type]
        return (found, None) if found is not None else None
    return None


def text_exit(text: str) -> str | None:
    """The word of an early exit any command of a bash text makes (`return`, or `break` for a `break` or `continue`),
    at any depth, or None."""
    words = []
    for command in parse_bash(text).commands:
        found = exit_of(command.words)
        if found is not None:
            words.append(found[0])
    if not words:
        return None
    return 'return' if 'return' in words else 'break'


def parse_bash(text: str) -> Script:
    lexer = BashLexer(text)
    try:
        tokens = lexer.run()
    except Unreadable:
        return Script(dialect='bash', problems=lexer.problems + [UNREADABLE])
    script = Script(dialect='bash')
    pipeline = 0
    stage = 0
    current = Simple(pipeline=pipeline, stage=stage)
    skip_to_separator = False
    pending_scope = 0
    list_start = 0  # the first command of the and-or list being read
    groups: list[int] = []  # the list starts saved at each `{` or `(`
    group_starts: list[int] = []  # the first command of each open `{` or `(`
    closed: tuple[int, int] | None = None  # the commands of the group or subshell that just closed
    loops: list[int] = []  # the loops open from their keyword to their `done`, outermost first
    loop_count = 0
    # a part the reader drops that decides whether what follows runs (a test, an `if`, a `case`, a function body, a
    # `coproc`) was just seen, at any position; a `!` negates the next command's success. Either marks the next
    # command read as not sure to have run
    gated = False
    negated = False
    # the branches open around the command being read (an `if`'s, a `case`'s): what a command in one changes is not
    # known once the branch is left, since the other branch may have run instead
    regions: list[int] = []
    region_count = 0
    joining = False  # the last token was `|`, `|&`, `&&` or `||`: a newline after it continues the line
    after_time = False  # the last word was the reserved word `time`, whose `-p` and `--` are its own
    function_name: str | None = None  # a function was just named: the `{` or `(` that follows is its body
    function_plain = True  # that definition is in no branch, loop, `&&`/`||` list or later pipe stage
    group_functions: list[tuple[str, bool] | None] = []  # for each open `{` or `(`, the function whose body it is
    # for each open `{` or `(`, whether it runs apart from the caller's shell: a subshell that is no function's body,
    # or a group in a later pipe stage or after `coproc` (a group feeding a pipe or put in the background is marked when
    # it closes)
    group_apart: list[bool] = []
    coproc_seen = False
    coproc_pending = False  # `coproc` was just read: the group that follows runs apart
    # the compound commands open around the command being read (a group, a subshell, an `if`, a `case`, a loop, a
    # function's body), outermost first: for each, the region its current list's `&&` chain opened, the region of a
    # loop body that may run no times, the region a `break`, `continue` or `return` opened for the rest of it (or 0
    # each), and its kind. What the right side of an `&&` changes is not known once the list ends, since the left side
    # may have failed; nor what follows an early exit, once its loop or body ends
    levels: list[list] = [[0, 0, 0, 'top']]

    def end_list() -> None:
        if levels[-1][0] in regions:
            regions.remove(levels[-1][0])
        levels[-1][0] = 0

    def open_level(loop_region: int = 0, kind: str = '') -> None:
        levels.append([0, loop_region, 0, kind])

    def close_level() -> None:
        if len(levels) > 1:
            end_list()
            for region in levels[-1][1:3]:
                if region in regions:
                    regions.remove(region)
            levels.pop()

    def early_exit(word: str, count: int | None) -> None:
        """A `break` or `continue` ends its loop's pass early (`count` loops out, the outermost when None), a `return`
        its function's body: what follows it there may not run, so it is a branch until that loop or body ends (the
        whole text when there is none). In a subshell inside that loop or body it leaves nothing."""
        nonlocal region_count
        target = 'body' if word == 'return' else 'loop'
        at = 0
        seen = 0
        for i in range(len(levels) - 1, 0, -1):
            kind = levels[i][3]
            if kind == 'apart':
                if not seen:
                    return
                break
            if kind == 'body' and target == 'loop':
                break
            if kind == target:
                at, seen = i, seen + 1
                if target == 'body' or (count is not None and seen >= count):
                    break
        if not levels[at][2]:
            region_count += 1
            regions.insert(0, region_count)  # under the `if` and `case` regions an `elif` or a pattern replaces
            levels[at][2] = region_count

    def finish(next_pipeline: bool) -> None:
        nonlocal current, pipeline, stage, pending_scope, negated, gated, region_count
        if current.words or current.assigns or current.redirs or current.nonliteral or current.extra or \
                current.arith is not None:
            current.in_loop = loops[0] if loops else 0
            current.dropped = negated or gated
            negated = gated = False
            current.opens += pending_scope
            pending_scope = 0
            current.cond = tuple(regions)
            if current.after == '||':
                # it runs only when the command before it failed: a branch of its own
                region_count += 1
                current.cond += (region_count,)
            script.commands.append(current)
            found = exit_of(current.words) if current.words else None
            if found is not None:
                current.exits = True
                # in a pipe or the background it runs in a subshell of its own, and leaves no loop of the caller's
                apart = current.stage > 0 or not next_pipeline or tokens[k - 1] == ('op', '&')
                if not apart:
                    early_exit(*found)
        if next_pipeline:
            pipeline += 1
            stage = 0
        else:
            stage += 1
        current = Simple(pipeline=pipeline, stage=stage)

    def close_group() -> None:
        """A `}` or `)` closed a group or a subshell: when it was a function's body, its commands are that function's,
        run where the function is called."""
        nonlocal list_start, closed
        if groups:
            list_start = groups.pop()
        close_level()
        defined = group_functions.pop() if group_functions else None
        if group_apart:
            group_apart.pop()
        if group_starts:
            start = group_starts.pop()
            closed = (start, len(script.commands))
            if defined:
                name, plain = defined
                for command in script.commands[start:]:
                    if command.function is None:
                        command.function = name
                body = [c for c in script.commands[start:] if c.function == name]
                # the definition takes effect here, after its body; in another function's body, when that one is called
                plain = plain and not any(group_apart) and not any(group_functions)
                script.commands.append(Simple(pipeline=pipeline, stage=stage, define=(name, body), plain=plain))
            j = k
            while j < len(tokens) and tokens[j][0] == 'redir':
                j += 1
            if j < len(tokens) and tokens[j] in (('op', '|'), ('op', '|&'), ('op', '&')):
                # the group or the definition feeds a pipe or runs in the background: apart from the caller's shell
                for command in script.commands[start:]:
                    if command.define:
                        command.plain = False

    def open_group(subshell: bool = False) -> None:
        nonlocal list_start, function_name, coproc_pending
        groups.append(list_start)
        list_start = len(script.commands)
        group_starts.append(len(script.commands))
        group_apart.append((subshell and not function_name) or current.stage > 0 or coproc_pending)
        coproc_pending = False
        group_functions.append((function_name, function_plain) if function_name else None)
        open_level(kind='body' if function_name else 'apart' if group_apart[-1] else 'group')
        function_name = None

    k = 0
    while k < len(tokens):
        kind, value = tokens[k]
        k += 1
        if kind == 'op' and value == '\n' and joining:
            continue  # bash reads on: `a |`, `a &&` and `a ||` at a line's end continue on the next line
        joining = kind == 'op' and value in ('|', '|&', '&&', '||')
        if kind == 'op':
            after_time = False
            if value in ('pat(', 'pat|', 'pat)'):
                # a case pattern: its words are no command; each `)` opens another branch
                current = Simple(pipeline=pipeline, stage=stage)
                if value == 'pat)' and regions:
                    region_count += 1
                    regions[-1] = region_count
                continue
            if value in ('|', '|&'):
                fed = closed if not (current.words or current.assigns or current.redirs) else None
                finish(False)
                current.fed_by = fed
                closed = None
                skip_to_separator = False
                continue
            closed = None
            if value == '(':
                if current.words and k < len(tokens) and tokens[k] == ('op', ')'):
                    # a function definition `name() { ... }`
                    gated = True
                    function_name = current.words[-1].literal()
                    function_plain = not (regions or loops) and current.after not in ('&&', '||') and \
                        current.stage == 0
                    current = Simple(pipeline=pipeline, stage=stage)
                    k += 1
                    continue
                finish(True)
                pending_scope += 1
                open_group(subshell=True)
            elif value == ')':
                finish(True)
                if script.commands:
                    script.commands[-1].closes += 1
                close_group()
            else:
                finish(True)
                if value in ('&&', '||'):
                    if value == '&&' and not levels[-1][0]:
                        # the rest of the list runs only when the left side succeeded: a branch until the list ends
                        region_count += 1
                        regions.append(region_count)
                        levels[-1][0] = region_count
                else:
                    end_list()
                if value == '&':
                    # `&` runs the whole and-or list (a group or subshell in it included) in the background
                    for command in script.commands[list_start:]:
                        if command.background and not command.inner_bg:
                            command.inner_bg = command.bg_list  # its own `&` ran inside the group
                        command.background = True
                        command.bg_list = list_start + 1
                if value not in ('&&', '||'):
                    list_start = len(script.commands)
                current.after = value if value in ('&&', '||') else ''
                skip_to_separator = False
            continue
        if skip_to_separator:
            continue
        if kind != 'redir':
            closed = None if kind != 'word' or current.words or value.raw != '}' else closed
        if kind == 'arith':
            if function_name is not None:
                lexer.problem(FUNCTION_BODY)
                function_name = None
            names = re.findall(r'([A-Za-z_][A-Za-z0-9_]*)\s*(?:[-+*/%&|^]?=(?!=)|\+\+|--)', value) + \
                re.findall(r'(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*)', value)
            current.arith = value
            current.nonliteral.extend(names)
            continue
        if kind == 'redir':
            current.redirs.append(value)  # type: ignore[arg-type]
            continue
        word: Word = value  # type: ignore[assignment]
        if not current.words:
            raw = word.raw
            if function_name is not None and (raw != '{' or word.quoted):
                lexer.problem(FUNCTION_BODY)  # a body written as a loop, an `if`, a `case`, a test
                function_name = None
            timed, after_time = after_time, False
            if timed and raw in ('-p', '--') and not word.quoted:
                after_time = True  # `time -p` and `time --`: the reserved word's own options
                continue
            if raw in RESERVED_PREFIX and not word.quoted:
                if raw == '!':
                    negated = True
                elif raw not in ('{', 'time'):
                    gated = True
                if raw == 'time':
                    after_time = True
                if raw == 'coproc':
                    coproc_seen = coproc_pending = True
                if raw in ('while', 'until'):
                    loop_count += 1
                    loops.append(loop_count)
                    # its body may run no times: what it changes is not known after the loop
                    region_count += 1
                    regions.append(region_count)
                    open_level(region_count, 'loop')
                if raw == 'if':
                    open_level(kind='if')
                if raw == 'if':
                    region_count += 1
                    regions.append(region_count)
                if raw in ('elif', 'else') and regions:
                    region_count += 1
                    regions[-1] = region_count
                if raw == '{':
                    open_group()
                continue
            if raw in RESERVED_END and not word.quoted:
                if raw == 'done' and loops:
                    loops.pop()
                if raw in ('done', 'fi', 'esac'):
                    close_level()
                if raw in ('fi', 'esac') and regions:
                    regions.pop()
                if raw == '}':
                    close_group()
                continue
            if raw in ('for', 'select') and not word.quoted:
                loop_count += 1
                loops.append(loop_count)
                # a loop whose list holds a word that is surely there (literal, no glob) runs its body; another may
                # run it no times, so what the body changes is not known after the loop, as for `while`
                runs = raw == 'for' and k + 1 < len(tokens) and tokens[k][0] == 'word' and \
                    tokens[k + 1][0] == 'word' and tokens[k + 1][1].raw == 'in' and any(  # type: ignore[union-attr]
                        tokens[i][1].literal() is not None and not any(  # type: ignore[union-attr]
                            not part.quoted and GLOB_CHARS.search(part.text)
                            for part in tokens[i][1].parts)  # type: ignore[union-attr]
                        for i in range(k + 2, next((j for j in range(k + 2, len(tokens)) if tokens[j][0] != 'word'),
                                                   len(tokens))))
                if runs:
                    open_level(kind='loop')
                else:
                    region_count += 1
                    regions.append(region_count)
                    open_level(region_count, 'loop')
                if k < len(tokens) and tokens[k][0] == 'word':
                    name = tokens[k][1].raw  # type: ignore[union-attr]
                    current.nonliteral.append(name)
                    if raw == 'for' and k + 1 < len(tokens) and tokens[k + 1][0] == 'word' and \
                            tokens[k + 1][1].raw == 'in' and NAME.fullmatch(name):  # type: ignore[union-attr]
                        j = k + 2
                        while j < len(tokens) and tokens[j][0] == 'word':
                            j += 1
                        current.loop = (name, [tokens[i][1] for i in range(k + 2, j)])  # type: ignore[misc]
                        # the commands in the list's substitutions run once, before the loop
                        current.extra = [w for w in current.loop[1] if has_sub(w)]
                finish(True)
                skip_to_separator = True
                continue
            if raw == 'case' and not word.quoted:
                gated = True
                skip_to_separator = False
                # `case WORD in`: the word's substitutions run; the patterns are skipped by the lexer's `pat)`
                words: list[Word] = []
                while k < len(tokens) and tokens[k][0] == 'word':
                    w = tokens[k][1]
                    k += 1
                    if w.raw == 'in' and not w.quoted:  # type: ignore[union-attr]
                        break
                    words.append(w)  # type: ignore[arg-type]
                if any(has_sub(w) for w in words):
                    current.extra = words
                    finish(True)
                else:
                    current = Simple(pipeline=pipeline, stage=stage)
                region_count += 1
                regions.append(region_count)
                open_level(kind='case')
                continue
            if raw == 'function' and not word.quoted:
                gated = True
                if k < len(tokens) and tokens[k][0] == 'word':
                    function_name = tokens[k][1].literal()  # type: ignore[union-attr]
                    function_plain = not (regions or loops) and current.after not in ('&&', '||') and \
                        current.stage == 0
                    k += 1
                    if tokens[k:k + 2] == [('op', '('), ('op', ')')]:
                        k += 2  # `function name() { ... }`
                continue
            if raw == '[[' and not word.quoted:
                gated = True
                words = []
                while k < len(tokens) and not (tokens[k][0] == 'word' and tokens[k][1].raw == ']]'):
                    if tokens[k][0] == 'word':
                        words.append(tokens[k][1])  # type: ignore[arg-type]
                    k += 1
                if k >= len(tokens):
                    lexer.problem(UNCLOSED)
                k += 1
                if any(has_sub(w) for w in words):
                    current.extra = words  # the test's substitutions run to build it
                continue
            m = ASSIGNMENT.match(raw)
            if m and not word.parts[0].quoted if word.parts else False:
                name, op = m.group(1), m.group(2)
                value_word = strip_prefix(word, len(m.group(0)))
                current.assigns.append((name, op, value_word))
                continue
        function_name = None
        current.words.append(word)
    finish(True)
    # a definition in a later pipe stage or a backgrounded list, any definition when the text holds a `coproc`, and
    # every definition of a name defined twice is not followed
    piped = {c.pipeline for c in script.commands if c.stage > 0}
    defines = [c for c in script.commands if c.define]
    counts: dict[str, int] = {}
    for command in defines:
        counts[command.define[0]] = counts.get(command.define[0], 0) + 1  # type: ignore[index]
    for command in defines:
        if command.pipeline in piped or command.background or coproc_seen or \
                counts[command.define[0]] > 1:  # type: ignore[index]
            command.plain = False
    script.problems = lexer.problems
    return script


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


PS_CALL = {'&', '.'}
# the statements and the pipeline stage whose script blocks PowerShell runs once per pass
PS_LOOPS = {'foreach', 'for', 'while', 'do', 'foreach-object', '%'}
PS_LABEL = re.compile(r':[A-Za-z_][A-Za-z0-9_]*')
# `foreach(` and `for(`: a loop keyword written with no space before its parenthesis
PS_TIGHT_LOOP = re.compile(r'(?:foreach|for)(?=\()', re.IGNORECASE)
# how deeply the reader reads `( )` groups standing for a command inside one another; deeper is refused
PS_MAX_NESTING = 64
NESTED = 'the command nests its groups too deeply to be read'
# `$name` or `${name}` (a scope such as `env:` included) right before an assignment operator.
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
                command.bg_list = list_start + 1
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
            am = re.match(r'([-+*/%]?=)(?!=)', t[k:])
            if am:
                name = word.parts[0].text
                lexer.i = k + am.end()
                while lexer.i < n and t[lexer.i] in ' \t':
                    lexer.i += 1
                rest = PsLexer(t)
                rest.i = lexer.i
                save = lexer.i
                value = rest.word() if lexer.i < n else Word([Part('lit', '')], '')
                after = rest.i
                while after < n and t[after] in ' \t':
                    after += 1
                simple_value = (after >= n or t[after] in '\n;|}') and am.group(1) == '=' and value.raw
                if simple_value and all(p.kind in ('lit', 'var') or (p.kind == 'sub' and p.op != 'paren')
                                        for p in value.parts) and not value.raw.startswith(('[', '(')):
                    current.assigns.append((name, '=', value))
                    lexer.i = after
                    # a variable or a substitution's value may still be read; anything else is not literal
                    finish(True)
                    continue
                current.assigned = name
                current.nonliteral.append(name)
                lexer.i = save
                continue
        if current.words and len(word.parts) == 1 and word.parts[0].kind == 'expr' \
                and word.raw.startswith('['):
            # in argument mode `[Type]::Member` is a bare word, not an expression
            word = Word([Part('lit', word.raw)], word.raw)
        current.words.append(word)
        current.starts.append(word_start)
    finish(True)
    return script


# ---------------------------------------------------------------- cmd

CMD_STOP = set(' \t\n&|()<>;')


def cmd_word(text: str, i: int) -> tuple[Word, int]:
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
        if c in CMD_STOP and not quoted:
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
        word, i = cmd_word(text, i)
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
