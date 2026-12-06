"""Count the path-specific code of the frame and the bridge.

    python tools/count_lines.py [--root DIR] [--files] [--baseline]

With no argument, run from the repository root, it prints one JSON object, `{"frame": <n>, "bridge": <n>}`: the
non-blank, non-comment lines of each path's own code files (Python and JavaScript), each source file counted once.

- The frame: the translator source (`toolframe/translate.py`), the dispatcher (`toolframe/dispatch.py`), the
  contract event (`toolframe/event.py`), the generator (`toolframe/generate.py`, which holds the generated Claude
  Code entry's template) and the opencode bridge template (`toolframe/bridges/opencode/index.js`). The generated
  shell roots under `probes/overlays/` are copies and output of these and are not counted again.
- The bridge: the opencode bridge (`bridge/opencode/index.js`).

Configuration, read by the code but not code, is listed and not counted: the frame's two per-harness maps
(`toolframe/maps/*.toml`) and the bridge's hand-written Claude Code entry, the one hook object of the overlay's
hooks file that runs `uv_enforce.py`, as the file writes it. `--files` prints their line counts under
`configuration`.

Not counted for either path: the rule each path runs (`uv_enforce.py`, and the frame's handler that calls it), the
probe harness under `probes/`, tests and documentation.

What a line is: Python, a line that holds a token other than a comment, and that is not part of a module, class or
function docstring; JavaScript, a line with a character outside `//` and `/* */` comments (strings, template
literals and regular expression literals are code); TOML, for the configuration listing, a line that is neither
blank nor a `#` comment; JSON, every non-blank line.

`--root DIR` counts another tree laid out like this repository; `--files` also prints each file's count;
`--baseline` adds harness-kit's own count by the same rule, from the craft-collection clone that
`TOOLFRAME_CRAFT_COLLECTION` names (the code files of its `src/` and the uv pack's code, tests left out; its TOML
files are listed as configuration). Exit 0, or 1 when a counted or listed file is missing.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import sys
import tokenize
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

FRAME = (
    'toolframe/translate.py',
    'toolframe/dispatch.py',
    'toolframe/event.py',
    'toolframe/generate.py',
    'toolframe/bridges/opencode/index.js',
)
FRAME_CONFIG = ('toolframe/maps/claude.toml', 'toolframe/maps/opencode.toml')
BRIDGE = ('bridge/opencode/index.js',)
BRIDGE_HOOKS = 'probes/overlays/engineering-discipline/hooks/hooks.json'
BRIDGE_ENTRY = BRIDGE_HOOKS + '#uv_enforce'
RULE_SCRIPT = 'uv_enforce.py'
KIT_SOURCES = ('harness-kit/src/harness_kit',)
KIT_PACK = ('harness-kit/packs/uv/uv_rule.py', 'harness-kit/packs/uv/pack.toml')
CODE_SUFFIXES = ('.py', '.js')
CONFIG_SUFFIXES = ('.toml',)
NOT_CODE = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING,
            tokenize.ENDMARKER}


def python_lines(text: str) -> int:
    """Lines holding a token other than a comment, docstrings left out."""
    code: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type not in NOT_CODE:
            code.update(range(token.start[0], token.end[0] + 1))
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                code.difference_update(range(first.lineno, first.end_lineno + 1))
    lines = text.splitlines()
    return sum(1 for n in code if 0 < n <= len(lines) and lines[n - 1].strip())


REGEX_BEFORE = set('(,=:[!&|?{};+-*%<>~^') | {''}


def js_lines(text: str) -> int:
    """Lines with a character outside `//` and `/* */` comments."""
    code: set[int] = set()
    line, i, n = 1, 0, len(text)
    last = ''  # the last significant character of code, to tell a regular expression from a division
    while i < n:
        c = text[i]
        if c == '\n':
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        nxt = text[i + 1] if i + 1 < n else ''
        if c == '/' and nxt == '/':
            while i < n and text[i] != '\n':
                i += 1
            continue
        if c == '/' and nxt == '*':
            end = text.find('*/', i + 2)
            end = n if end < 0 else end + 2
            line += text.count('\n', i, end)
            i = end
            continue
        if c in '\'"`' or (c == '/' and last in REGEX_BEFORE):
            start_line, quote, i = line, c, i + 1
            in_class = False
            while i < n:
                ch = text[i]
                if ch == '\\':
                    if i + 1 < n and text[i + 1] == '\n':
                        line += 1
                    i += 2
                    continue
                if ch == '\n':
                    line += 1
                    if quote != '`':
                        break
                if quote == '/' and ch == '[':
                    in_class = True
                elif quote == '/' and ch == ']':
                    in_class = False
                elif ch == quote and not in_class:
                    i += 1
                    break
                i += 1
            code.update(range(start_line, line + 1))
            last = quote
            continue
        code.add(line)
        last = c
        i += 1
    lines = text.splitlines()
    return sum(1 for k in code if 0 < k <= len(lines) and lines[k - 1].strip())


def toml_lines(text: str) -> int:
    return sum(1 for raw in text.splitlines() if raw.strip() and not raw.strip().startswith('#'))


def count_text(name: str, text: str) -> int:
    if name.endswith('.py'):
        return python_lines(text)
    if name.endswith('.js'):
        return js_lines(text)
    if name.endswith('.toml'):
        return toml_lines(text)
    return sum(1 for raw in text.splitlines() if raw.strip())


def read(root: Path, name: str) -> str:
    path = root / name
    if not path.is_file():
        raise FileNotFoundError(f'{name}: a counted file is missing under {root}')
    return path.read_text(encoding='utf-8')


def bridge_entry(root: Path) -> int:
    """The overlay's hand-written hook object that runs the rule's script, as the hooks file writes it (indent 2)."""
    hooks = json.loads(read(root, BRIDGE_HOOKS))
    found = [hook for group in hooks.get('hooks', {}).get('PreToolUse', []) for hook in group.get('hooks', [])
             if RULE_SCRIPT in json.dumps(hook)]
    if len(found) != 1:
        raise ValueError(f'{BRIDGE_HOOKS}: {len(found)} PreToolUse entries run {RULE_SCRIPT}, not one')
    return len(json.dumps(found[0], indent=2).splitlines())


def counts(root: Path) -> tuple[dict, dict]:
    """The counted code files of each path, and the configuration each reads, listed apart and not counted."""
    code = {'frame': {name: count_text(name, read(root, name)) for name in FRAME},
            'bridge': {name: count_text(name, read(root, name)) for name in BRIDGE}}
    config = {'frame': {name: count_text(name, read(root, name)) for name in FRAME_CONFIG},
              'bridge': {BRIDGE_ENTRY: bridge_entry(root)}}
    return code, config


def kit_counts(clone: Path) -> tuple[dict, dict]:
    code: dict = {}
    config: dict = {}
    names = [path.relative_to(clone).as_posix() for folder in KIT_SOURCES
             for path in sorted((clone / folder).rglob('*'))
             if path.is_file() and path.suffix in CODE_SUFFIXES + CONFIG_SUFFIXES and '__pycache__' not in path.parts]
    for name in [*names, *KIT_PACK]:
        target = code if name.endswith(CODE_SUFFIXES) else config
        target[name] = count_text(name, read(clone, name))
    return code, config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Count the frame's and the bridge's path-specific code lines.")
    parser.add_argument('--root', default=str(REPO), help='the tree to count (default: this repository)')
    parser.add_argument('--files', action='store_true', help="also print each file's count")
    parser.add_argument('--baseline', action='store_true',
                        help="add harness-kit's own count, from the clone TOOLFRAME_CRAFT_COLLECTION names")
    args = parser.parse_args(argv)
    try:
        found, config = counts(Path(args.root))
        if args.baseline:
            clone = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
            if not clone:
                raise FileNotFoundError('TOOLFRAME_CRAFT_COLLECTION is unset')
            found['baseline'], config['baseline'] = kit_counts(Path(clone))
    except (OSError, ValueError, SyntaxError) as error:
        print(f'count_lines: {error}', file=sys.stderr)
        return 1
    out: dict = {path: sum(files.values()) for path, files in found.items()}
    if args.files:
        out['files'] = found
        out['configuration'] = config
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
