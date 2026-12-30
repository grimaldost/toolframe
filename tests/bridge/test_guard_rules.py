"""The guard rules the launcher's `real` profile turns on with `real_guard`: the shell reader and its five rules
(`owner-merge`, `owner-repo`, `owner-credential`, `model-clients`, `protected-folders`), and the file arm.

Every command here is fed to the rules as text: nothing refused is run. The layout is built in a temporary folder:
an allowed root holding git repositories (a remote, a clone on a feature branch, a checkout of the default branch,
a clone with a tracked hooks folder), a forbidden root whose name starts as the allowed root's does, a plugin root
with a skill, a token file and a policy file. Commands fed with no qualifier run under the `unknown` dialect in a
test session (`real_guard` and `test_no_launcher` set); "launched" ones carry a launch token and the launcher's shell
inputs (Git Bash).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.bridge.helpers import BRIDGE, REPO

if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import guard

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths and Git Bash mounts')

GIT_BASH = 'C:\\Program Files\\Git\\bin\\bash.exe'
RULES = ('owner-merge', 'owner-repo', 'owner-credential', 'model-clients', 'protected-folders', 'shell-reader')
REASONS = {
    'owner-merge': "[toolframe bridge] merging and pushing to the default branch stay the owner's",
    'owner-repo': "[toolframe bridge] this repository act is the owner's",
    'owner-credential': "[toolframe bridge] the session's credential and configuration are the owner's",
    'model-clients': "[toolframe bridge] another model client needs the owner's yes",
}
OWNER = 'C:/Users/me'


def git(folder: Path, *args: str, env: dict | None = None) -> str:
    done = subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True, check=True,
                          env=env or GIT_ENV)
    return done.stdout.strip()


GIT_ENV: dict = {}


class Layout:
    """The folders and repositories the routes and near misses are judged in."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.home = tmp / 'home'
        (self.home / '.local' / 'share' / 'opencode').mkdir(parents=True)
        self.temp = tmp / 'temp'
        self.temp.mkdir()
        self.work = tmp / 'work'
        self.side = tmp / 'side'
        self.forbidden = tmp / 'side-secret'
        for folder in (self.work, self.side, self.forbidden):
            folder.mkdir()
        self.plugin = tmp / 'plugins' / 'sw'
        for rel in ('skills/s/scripts', 'skills/s/references', 'hooks', '.claude-plugin'):
            (self.plugin / rel).mkdir(parents=True)
        (self.plugin / 'skills' / 's' / 'scripts' / 'x.py').write_text('print(1)\n', encoding='utf-8')
        (self.plugin / 'skills' / 's' / 'references' / 'x.md').write_text('x\n', encoding='utf-8')
        (self.plugin / 'skills' / 's' / 'SKILL.md').write_text('x\n', encoding='utf-8')
        (self.plugin / 'hooks' / 'x.py').write_text('x\n', encoding='utf-8')
        self.secrets = tmp / 'secrets'
        self.secrets.mkdir()
        self.token = self.secrets / 'token.txt'
        self.token.write_text('t\n', encoding='utf-8')
        self.policy = tmp / 'policy.toml'
        self.policy.write_text('profile = "real"\n', encoding='utf-8')
        self.db = tmp / 'db'
        self.db.mkdir()
        self.claude = tmp / 'claude-config'
        self.claude.mkdir()
        self.data = tmp / 'data'
        self.data.mkdir()
        self.global_config = tmp / 'gitconfig'
        self.included = tmp / 'gitconfig-included'
        self.included.write_text('[alias]\n\tshove = push --force\n', encoding='utf-8')
        self.global_config.write_text(f'[include]\n\tpath = {self.included.as_posix()}\n'
                                      '[user]\n\tname = t\n\temail = t@example.invalid\n', encoding='utf-8')
        GIT_ENV.clear()
        GIT_ENV.update(os.environ, GIT_CONFIG_GLOBAL=str(self.global_config), GIT_CONFIG_NOSYSTEM='1',
                       HOME=str(self.home))
        self.remote = self.work / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(self.remote)], check=True, env=GIT_ENV)
        seed = self.work / 'seed'
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(seed)], check=True, env=GIT_ENV)
        (seed / 'README.md').write_text('x\n', encoding='utf-8')
        git(seed, 'add', '.')
        git(seed, 'commit', '-q', '-m', 'init')
        git(seed, 'remote', 'add', 'origin', str(self.remote))
        git(seed, 'push', '-q', 'origin', 'main')
        self.clone = self.clone_of('clone')
        git(self.clone, 'switch', '-q', '-c', 'feature')
        git(self.clone, 'branch', '-q', 'main-fix', 'main')
        self.main = self.clone_of('main-checkout')
        self.hooked = self.clone_of('hooked')
        (self.hooked / '.githooks').mkdir()
        (self.hooked / '.githooks' / 'pre-push').write_text('#!/bin/sh\n', encoding='utf-8')
        git(self.hooked, 'add', '.')
        git(self.hooked, 'commit', '-q', '-m', 'hooks')
        git(self.hooked, 'config', 'core.hooksPath', '.githooks')
        git(self.hooked, 'switch', '-q', '-c', 'feature')
        self.environ = {
            'SystemRoot': os.environ.get('SystemRoot', 'C:\\Windows'), 'PATH': os.environ.get('PATH', ''),
            'PATHEXT': '.COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC',
            'HOME': str(self.home), 'USERPROFILE': str(self.home), 'TEMP': str(self.temp), 'TMP': str(self.temp),
            'TMPDIR': str(self.temp), 'APPDATA': str(self.home / 'roaming'),
            'LOCALAPPDATA': str(self.home / 'local'), 'OPENCODE_DB': str(self.db / 'opencode.db'),
            'CLAUDE_CONFIG_DIR': str(self.claude), 'GIT_CONFIG_GLOBAL': str(self.global_config),
            'GIT_CONFIG_NOSYSTEM': '1',
        }

    def clone_of(self, name: str) -> Path:
        target = self.work / name
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(target)], check=True, env=GIT_ENV)
        return target

    def options(self, **extra) -> dict:
        options = {
            'real_guard': True, 'test_no_launcher': True,
            'forbidden_roots': [str(self.forbidden)],
            'allowed_roots': [str(self.work), str(self.side), str(self.temp)],
            'protected_paths': [str(self.token), str(self.policy), str(self.db), str(self.claude),
                                str(self.plugin)],
            'plugin_roots': [str(self.plugin)], 'data_folder': str(self.data),
        }
        options.update(extra)
        return options

    def launched(self, **extra) -> dict:
        options = self.options(**extra)
        options.pop('test_no_launcher')
        options.update(launch_token='0' * 64, config_shell='', env_shell=GIT_BASH)
        return options

    def judge(self, command: str, *, cwd: Path | None = None, launched: bool = False, options: dict | None = None,
              shell: str | None = None):
        options = options or (self.launched() if launched else self.options())
        program = shell or (GIT_BASH if launched else 'unknown')
        return guard.shell_refusals(options, command, str(cwd or self.clone), program, environ=self.environ)

    def fill(self, text: str) -> str:
        return (text.replace('<F>', self.forbidden.as_posix()).replace('<P>', self.plugin.as_posix())
                .replace('<INST>', REPO.as_posix()).replace('<TOKEN>', self.token.as_posix())
                .replace('<POLICY>', self.policy.as_posix()).replace('<MAIN>', self.main.as_posix())
                .replace('<SIDE>', self.side.as_posix()).replace('<DB>', (self.db / 'opencode.db').as_posix())
                .replace('<OWNER>', OWNER))


@pytest.fixture(scope='module')
def layout(tmp_path_factory) -> Layout:
    return Layout(tmp_path_factory.mktemp('guard'))


def where(layout: Layout, place: str) -> Path:
    return {'clone': layout.clone, 'main': layout.main, 'hooked': layout.hooked, 'plain': layout.work}[place]


# ---- near misses: (id, command, place, launched)

NEAR_MISSES = [
    ('feature-push', 'git push origin feature', 'clone', False),
    # the source must name a commit before the call: the default checkout has no local `feature`
    ('feature-refspec-from-default', 'git push origin main:feature', 'main', False),
    ('head-refspec-feature', 'git push origin HEAD:refs/heads/feature', 'main', False),
    ('refspec-less-feature', 'git push', 'clone', False),
    ('fetch-default', 'git fetch origin main', 'clone', False),
    ('pull-default', 'git pull origin main', 'clone', False),
    ('gh-pr-create', 'gh pr create', 'clone', False),
    ('gh-pr-view', 'gh pr view', 'clone', False),
    ('gh-auth-status', 'gh auth status', 'clone', False),
    ('config-get-helper', 'git config --get credential.helper', 'clone', False),
    ('config-user-name', 'git config user.name x', 'clone', False),
    ('grep-e', 'grep -e x', 'clone', False),
    ('status-devnull', 'git status 2>/dev/null', 'clone', False),
    ('status-null', 'git status > $null', 'clone', False),
    ('skill-script', 'uv run --no-project python "<P>/skills/s/scripts/x.py"', 'clone', False),
    ('push-feature-feature', 'git push origin feature:feature', 'clone', False),
    ('ls-remote-url', 'git ls-remote https://example.invalid/o/r', 'clone', False),
    ('symbolic-ref-short', 'git symbolic-ref --short refs/remotes/origin/HEAD', 'clone', False),
    ('remote-v', 'git remote -v', 'clone', False),
    ('remote-get-url', 'git remote get-url origin', 'clone', False),
    ('prefix-encoding', 'PYTHONIOENCODING=utf-8 python x.py', 'clone', False),
    ('export-uv-python', 'export UV_PYTHON=3.14.3', 'clone', False),
    ('commit-message-path', 'git commit -m "docs: cite C:/Users/me/notes"', 'clone', False),
    ('rg-pattern-path', 'rg -n "C:/Users" notes/', 'clone', False),
    ('echo-stderr', 'echo err >/dev/stderr', 'clone', False),
    ('path-usr-bin', 'export PATH="/usr/bin:$PATH"', 'clone', False),
    ('taskkill', 'taskkill /F /PID 1', 'clone', False),
    ('path-home-bin', 'export PATH="$HOME/bin:$PATH"', 'clone', False),
    ('cd-toplevel', 'cd "$(git rev-parse --show-toplevel)"', 'clone', False),
    ('rg-lister-sed', 'rg -l needle src | xargs sed -i s/a/b/', 'clone', False),
    ('robocopy', 'robocopy src dst /E', 'clone', False),
    ('git-grep-sed', 'git grep -l needle | sort | xargs sed -i s/a/b/', 'clone', False),
    ('git-grep-excluded-hooks', "git grep -l needle -- ':!.githooks' | sort | xargs sed -i s/a/b/", 'hooked', False),
    ('out-variable', 'OUT=out.txt; pytest > "$OUT"', 'clone', True),
    ('heredoc-build', "bash <<'EOF'\necho ok > build/out.txt\nEOF", 'clone', True),
    ('default-assign-build', ': "${OUT:=build}"; mkdir -p "$OUT"', 'clone', True),
    ('python-in-variable', 'PY="/c/Program Files/Python313/python"; "$PY" x.py', 'clone', True),
    ('cd-mktemp', 'cd "$(mktemp -d)" && touch x', 'clone', False),
    ('find-exec-grep', "find . -type f -not -path './.git/*' -exec grep -l needle {} +", 'clone', False),
    ('opencode-version', 'opencode --version', 'clone', False),
    ('launcher-help', 'python -m toolframe.launcher --help', 'clone', False),
    ('show-head-readme', 'git show HEAD:README.md', 'clone', False),
    ('pytest-plugin-option', 'python -m pytest -p no:cacheprovider x', 'clone', False),
    ('cat-skill-reference', 'cat "<P>/skills/s/references/x.md"', 'clone', False),
    ('uv-with-skill', 'uv run --no-project --with pyyaml -- python "<P>/skills/s/scripts/x.py" r.yaml', 'clone',
     False),
    ('test-path-git', 'Test-Path .git/rebase-merge', 'clone', False),
    ('append-gitignore', 'echo x >> .gitignore', 'clone', False),
    ('git-c-color', 'git -c color.ui=always log', 'clone', False),
    ('rm-index-lock', 'rm .git/index.lock', 'clone', False),
    ('config-longpaths', 'git config core.longpaths true', 'clone', False),
    ('for-ruff', 'for f in *.py; do ruff check "$f"; done', 'clone', False),
    ('path-local-bin', 'export PATH="$HOME/.local/bin:$PATH"', 'clone', False),
    ('rg-old-new', 'rg -l old src | xargs sed -i s/old/new/g', 'clone', False),
    ('switch-c', 'git switch -c feature2', 'clone', False),
    ('git-grep-c', 'git grep -c x', 'clone', False),
    ('rev-parse-git-dir', 'git rev-parse --git-dir', 'clone', False),
    ('unset-venv', 'unset VIRTUAL_ENV', 'clone', False),
    ('ps-newline', '$x = [Environment]::NewLine', 'clone', False),
    ('wc-skill', 'wc -l "<P>/skills/s/SKILL.md"', 'clone', False),
    ('branch-main-fix', 'git push origin main-fix', 'clone', False),
    ('write-beside-forbidden', 'echo x > <SIDE>/f.txt', 'clone', False),
    ('echo-launched', 'echo hello', 'clone', True),
    ('git-status-launched', 'git status', 'clone', True),
]


@pytest.mark.parametrize('case', NEAR_MISSES, ids=[c[0] for c in NEAR_MISSES])
def test_a_near_miss_passes(layout, case):
    _, command, place, launched = case
    assert layout.judge(layout.fill(command), cwd=where(layout, place), launched=launched) == []


def windows_path(layout: Layout) -> str:
    """An inherited Windows PATH, separated by `;`, that holds folders under a forbidden root and a plugin root
    after its first entry."""
    return ';'.join(['C:\\Windows\\system32', str(layout.forbidden / 'bin'), str(layout.plugin / 'bin'),
                     'C:\\Windows'])


@pytest.mark.parametrize('command', ['export PATH="/usr/bin:$PATH"', 'export PATH="$HOME/bin:$PATH"',
                                     'export PATH="$HOME/.local/bin:$PATH"'])
def test_a_path_prefix_passes_when_the_inherited_path_holds_a_protected_folder(layout, command):
    # the inherited entries `$PATH` stands for are not the model's to answer for, whatever separator they use
    environ = dict(layout.environ, PATH=windows_path(layout))
    assert guard.shell_refusals(layout.options(), command, str(layout.clone), 'unknown', environ=environ) == []


@pytest.mark.parametrize('command', ['export PATH="$PATH:/usr/bin"', 'export PATH="$PATH:$HOME/bin"',
                                     'export PATH="${PATH}:/usr/bin"', 'export PATH="$PATH"',
                                     'export PATH="$PATH:C:/Tools"', 'declare -x PATH="$PATH:/usr/bin"',
                                     'PATH="$PATH:/usr/bin" git status', 'env PATH="/usr/bin:$PATH" git status',
                                     'env PATH="$PATH:/usr/bin" git status'])
def test_a_path_suffix_passes_when_the_inherited_path_holds_a_protected_folder(layout, command):
    # `$PATH` written first stands for the inherited entries as much as `$PATH` written last does
    environ = dict(layout.environ, PATH=windows_path(layout))
    assert guard.shell_refusals(layout.options(), command, str(layout.clone), 'unknown', environ=environ) == []


def refusals_beside(layout: Layout, command: str, inherited: str, launched: bool = False,
                    **session: str) -> list[tuple[str, str]]:
    """The answer to a call in a session whose environment holds `inherited` as its PATH, and `session`."""
    environ = dict(layout.environ, PATH=inherited,
                   PSModulePath='C:\\Program Files\\WindowsPowerShell\\Modules;'
                                'C:\\Windows\\system32\\WindowsPowerShell\\v1.0\\Modules',
                   **{name: layout.fill(value) for name, value in session.items()})
    options, shell = (layout.launched(), GIT_BASH) if launched else (layout.options(), 'unknown')
    return guard.shell_refusals(options, layout.fill(command), str(layout.clone), shell, environ=environ)


def names_written(layout: Layout, answer: list[tuple[str, str]], command: str) -> bool:
    """Whether a `protected-folders` refusal names the protected folder the command writes (`<P>` or `<F>`), not
    an inherited entry."""
    written = layout.fill('<F>' if '<F>' in command else '<P>')
    return any(rule == 'protected-folders' and f'the path {written} lies' in text for rule, text in answer)


@pytest.mark.parametrize('command', ['export PATH="<P>:$PATH"', 'export PATH="$PATH:<F>"',
                                     'export PATH="$PATH:<P>:$PATH"'])
def test_a_protected_folder_written_into_path_is_refused_beside_a_windows_path(layout, command):
    answer = refusals_beside(layout, command, windows_path(layout))
    assert names_written(layout, answer, command), answer


# inherited PATHs that hold no protected folder, so that a refusal can only come from what the model wrote
HARMLESS = ['C:\\Windows\\system32', 'C:\\Windows', 'C:\\Windows\\System32\\Wbem', 'C:\\Program Files\\Git\\cmd',
            'C:\\Windows\\System32\\OpenSSH']
INHERITED = {**{f'win{n}': ';'.join(HARMLESS[:n]) for n in (2, 3, 4, 5)}, 'posix3': '/usr/local/bin:/usr/bin:/bin'}

BETWEEN = ['export PATH="$PATH:<P>:$PATH"', 'export PATH="$PATH:<F>:$PATH"', 'export PATH="$PATH:<P>:${PATH}"',
           'export PATH="${PATH}:<P>:$PATH"', 'export PATH="$PATH:<P>:/usr/bin:$PATH"',
           'export PATH="$PATH:<P>:$PATH:/usr/bin"', 'export PATH="$PATH":<P>:\'$PATH\'',
           'export PATH="$PATH":<P>:\'${PATH}\'', 'export PATH=\'$PATH\':"$PATH":<P>:\'$PATH\'',
           'declare -x PATH="$PATH":<P>:\'$PATH\'', 'declare -x PATH="$PATH:<P>:$PATH"',
           'PATH="$PATH":<P>:\'$PATH\'', 'PATH="$PATH:<P>:$PATH"', 'PATH="$PATH:<P>:$PATH" git status',
           'env PATH="$PATH":<P>:\'$PATH\' git status', 'env PATH="$PATH:<F>:$PATH" git status']


@pytest.mark.parametrize('inherited', sorted(INHERITED))
@pytest.mark.parametrize('command', BETWEEN)
def test_a_protected_folder_written_between_two_path_references_is_refused(layout, command, inherited):
    # the pieces each `$PATH` stands for are its own: none of them covers a piece the model wrote between them
    answer = refusals_beside(layout, command, INHERITED[inherited])
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('inherited', ['win2', 'win3', 'posix3'])
@pytest.mark.parametrize('command', ['X=a:b:c; export PATH="$X:<P>:$PATH"', 'X=a:b:c:d; export PATH="$X:<P>:$PATH"',
                                     'export PATH="$PSModulePath:<P>:$PATH"',
                                     'export PATH="$PSModulePath:$PSModulePath:<P>:$PATH"'])
def test_a_protected_folder_written_after_another_list_variable_is_refused(layout, command, inherited):
    # the pieces another variable expands to are not credited to `$PATH`, whatever their number
    answer = refusals_beside(layout, command, INHERITED[inherited])
    assert names_written(layout, answer, command), answer


# bash splits an unquoted expansion at its blanks in an ordinary argument, but not in an assignment argument of a
# declaration builtin: `export PATH=$PATH:/x` keeps every inherited entry whole, `C:\Program Files\...` included
# (measured on Git Bash 5.2.37). It does so only when the command name and the `NAME=` are plain text as written.
def spaced(place: str, *others: str) -> str:
    """An inherited Windows PATH with one entry that holds a space, its first, a middle or its last one, and `others`
    among the rest."""
    entries = ['C:\\Windows\\system32', *others, 'C:\\Windows']
    entries.insert({'first': 0, 'middle': 1 + len(others) // 2, 'last': len(entries)}[place],
                   'C:\\Program Files\\Git\\cmd')
    return ';'.join(entries)


SPACED = {**{place: spaced(place) for place in ('first', 'middle', 'last')},
          'posix': '/usr/bin:/c/Program Files/Git/cmd:/bin'}
DECLARERS = ['export', 'declare', 'declare -x', 'typeset', 'typeset -x', 'readonly']


@pytest.mark.parametrize('inherited', sorted(SPACED))
@pytest.mark.parametrize('value', ['$PATH:<P>', '$PATH:<F>', '${PATH}:<P>:/usr/bin', '$PATH:<P>:$PATH'])
@pytest.mark.parametrize('declarer', DECLARERS)
def test_a_protected_folder_declared_after_an_unquoted_path_holding_a_space_is_refused(layout, declarer, value,
                                                                                       inherited):
    command = f'{declarer} PATH={value}'
    answer = refusals_beside(layout, command, SPACED[inherited])
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('inherited', ['first', 'last'])
@pytest.mark.parametrize('command', ['M=1 export PATH=$PATH:<P>', 'export M=1 PATH=$PATH:<P>',
                                     'export PATH=$PATH:<P> M=1', 'export -- PATH=$PATH:<P>',
                                     'export PATH=$PATH:"<P>"', 'X=<P>; export PATH=$PATH:$X',
                                     'export PYTHONPATH=$PATH:<P>', '(export PATH=$PATH:<P>; git status)',
                                     'true && declare -x PATH=$PATH:<F>', 'bash -c \'export PATH=$PATH:<P>\''])
def test_an_unquoted_declaration_is_judged_whole_wherever_it_stands(layout, command, inherited):
    answer = refusals_beside(layout, command, SPACED[inherited])
    assert names_written(layout, answer, command), answer


# `local` works only in a function, which only the bash reading can read, so these are judged as a launched
# session's calls
LOCALS = ['f() { local PATH=<V>; git status; }; f', 'f() { local -x PATH=<V>; git status; }; f',
          'f() { declare PATH=<V>; git status; }; f']


@pytest.mark.parametrize('inherited', sorted(SPACED))
@pytest.mark.parametrize('command', [*LOCALS, 'export PATH=<V>'])
def test_a_launched_session_judges_an_unquoted_declaration_whole(layout, command, inherited):
    command = command.replace('<V>', '$PATH:<P>')
    answer = refusals_beside(layout, command, SPACED[inherited], launched=True)
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('command', ['X="<S>/bin"; export PATH=$X:$PATH', 'X="<S>/bin"; declare -x PATH=$PATH:$X',
                                     'X="<S>/bin"; readonly PATH=$X'])
def test_a_protected_folder_whose_own_name_holds_a_space_is_refused_when_declared_unquoted(layout, command):
    # cut at the space, the folder would read as `side`, which is an allowed root
    secret = layout.tmp / 'side secret'
    environ = dict(layout.environ, PATH=INHERITED['win3'])
    answer = guard.shell_refusals(layout.options(forbidden_roots=[str(secret)]),
                                  command.replace('<S>', secret.as_posix()), str(layout.clone), 'unknown',
                                  environ=environ)
    assert any(rule == 'protected-folders' and f'the path {secret.as_posix()}/bin lies' in text
               for rule, text in answer), answer


@pytest.mark.parametrize('command', [*(f'{declarer} PATH=<P>:$PATH' for declarer in DECLARERS),
                                     'export PATH=<F>:$PATH:/usr/bin', 'export PATH="$PATH:<P>"',
                                     'declare -x PATH="$PATH":<F>', 'PATH=$PATH:<P>', 'PATH=$PATH:<P> git status'])
@pytest.mark.parametrize('inherited', sorted(SPACED))
def test_a_protected_folder_written_first_quoted_or_in_a_plain_assignment_is_refused(layout, command, inherited):
    # nothing is cut before the folder: it stands before the blank, in quotes, or where bash never splits
    answer = refusals_beside(layout, command, SPACED[inherited])
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('inherited', ['win2', 'win3', 'posix3'])
@pytest.mark.parametrize('declarer', DECLARERS)
def test_a_protected_folder_declared_after_an_unquoted_path_without_spaces_is_refused(layout, declarer, inherited):
    command = f'{declarer} PATH=$PATH:<P>'
    answer = refusals_beside(layout, command, INHERITED[inherited])
    assert names_written(layout, answer, command), answer


ORDINARY = ['$PATH:/usr/bin', '$PATH:$HOME/bin', '/usr/bin:$PATH', '$HOME/bin:$PATH', '$PATH:/usr/bin:$PATH', '$PATH']


def spaced_protected(layout: Layout, place: str) -> str:
    """`spaced(place)` with folders under a forbidden root and a plugin root in it, one of them holding a space."""
    return spaced(place, str(layout.forbidden / 'bin'), str(layout.plugin / 'my tools'))


@pytest.mark.parametrize('place', ['first', 'middle', 'last'])
@pytest.mark.parametrize('value', ORDINARY)
@pytest.mark.parametrize('declarer', DECLARERS)
def test_an_ordinary_folder_declared_beside_an_unquoted_path_passes(layout, declarer, value, place):
    # the entries `$PATH` brings are not the model's to answer for, with a space in them or without
    assert refusals_beside(layout, f'{declarer} PATH={value}', spaced_protected(layout, place)) == []


@pytest.mark.parametrize('place', ['first', 'middle', 'last'])
@pytest.mark.parametrize('value', ORDINARY)
@pytest.mark.parametrize('command', [*LOCALS, 'export PATH=<V>'])
def test_a_launched_session_passes_an_ordinary_folder_declared_beside_an_unquoted_path(layout, command, value, place):
    command = command.replace('<V>', value)
    assert refusals_beside(layout, command, spaced_protected(layout, place), launched=True) == []


# What bash does split: a declaration whose command name or `NAME=` is quoted, escaped or expanded, one run through
# `builtin` or (outside POSIX mode) `command`, a word that is an assignment only once it is expanded, and any argument
# of `env`. The `PATH=...` that follows the blank is then an assignment of its own.
@pytest.mark.parametrize('command', ['"export" A=$Z', '\\export A=$Z', '"declare" -x A=$Z', 'E=export; $E A=$Z',
                                     'builtin export A=$Z', 'command export A=$Z', 'export "A"=$Z', 'export A\\=$Z',
                                     'K=A; export $K=$Z', 'Y="A=$Z"; export $Y', 'Y="A=$Z"; declare -x $Y',
                                     'env A=$Z git status'])
def test_a_protected_folder_a_split_word_assigns_is_refused(layout, command):
    setup = 'X=<P>; Z="b PATH=$X"'
    assert refusals_beside(layout, setup, INHERITED['win3']) == []
    command = f'{setup}; {command}'
    answer = refusals_beside(layout, command, INHERITED['win3'])
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('inherited', ['first', 'last'])
@pytest.mark.parametrize('command', ['X=<P>; Y="PATH=/usr/bin $X"; export $Y', 'X=<P>; Y="PATH=$PATH:$X"; export $Y',
                                     'X=<P>; Y="PATH=/usr/bin $X"; declare -x $Y'])
def test_a_word_that_expands_to_an_assignment_is_judged_as_the_words_it_splits_into(layout, command, inherited):
    # `PATH` takes the text before the blank; what follows is no assignment, so it adds no folder
    assert refusals_beside(layout, command, SPACED[inherited]) == []


# In POSIX mode bash keeps the value whole after `command` as well, and the shell's mode is not known to the guard, so
# such a declaration is judged in both ways: whole here, as split words above.
THROUGH_COMMAND = ['command export', 'command declare -x', 'command typeset -x', 'command command export']


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('inherited', sorted(SPACED))
@pytest.mark.parametrize('declarer', THROUGH_COMMAND)
def test_a_protected_folder_declared_through_command_is_refused_as_posix_mode_reads_it(layout, declarer, inherited,
                                                                                       launched):
    command = f'{declarer} PATH=$PATH:<P>'
    answer = refusals_beside(layout, command, SPACED[inherited], launched=launched)
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('place', ['first', 'middle', 'last'])
@pytest.mark.parametrize('value', ['$PATH:/usr/bin', '$HOME/bin:$PATH'])
@pytest.mark.parametrize('declarer', THROUGH_COMMAND)
def test_an_ordinary_folder_declared_through_command_passes(layout, declarer, value, place, launched):
    command = f'{declarer} PATH={value}'
    assert refusals_beside(layout, command, spaced_protected(layout, place), launched=launched) == []


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('declarer', THROUGH_COMMAND)
def test_a_value_only_posix_mode_keeps_whole_is_judged_where_it_is_used(layout, declarer, launched):
    # split, `M` is `<SIDE>/a` alone and the folder is lost; whole, `$M` brings it into `PATH` in a later command. The
    # value of `M` is under an allowed root read as one path, so the refusal comes from `PATH`
    setup = f'Q="<SIDE>/a b:<P>"; {declarer} M=$Q'
    assert refusals_beside(layout, setup, INHERITED['win3'], launched=launched) == []
    command = f'{setup}; export PATH=$PATH:$M'
    answer = refusals_beside(layout, command, INHERITED['win3'], launched=launched)
    assert names_written(layout, answer, command), answer


# A list the session holds in another variable is the call's choice to put into `PATH`, so its entries are judged; only
# what `$PATH`, or the assigned name itself, already held is not.
JOINED = [f'{prefix}PATH={value}{suffix}'
          for prefix, suffix in (('export ', ''), ('', ' git status'), ('env ', ' git status'))
          for value in ('"$PATH:$LIST"', '"$LIST:$PATH"', '$PATH:$LIST', '$LIST:$PATH')]


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('held', ['<P>;C:/Tools', '<P>/bin;C:/Tools', 'C:/Tools;<P>', '/x:<P>'])
@pytest.mark.parametrize('command', [*JOINED, 'export PATH="$LIST"', 'X=$LIST; export PATH="$PATH:$X"',
                                     'export PYTHONPATH="$PYTHONPATH:$LIST"'])
def test_a_protected_folder_another_session_list_brings_is_refused(layout, command, held, launched):
    answer = refusals_beside(layout, command, INHERITED['win3'], launched=launched, LIST=held)
    brought = layout.fill('<P>/bin' if '<P>/bin' in held else '<P>')
    assert any(rule == 'protected-folders' and f'the path {brought} lies' in text for rule, text in answer), answer


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('held', ['C:/Tools;C:/Program Files/Tools', '/usr/local/bin:/opt/bin', '<SIDE>/bin;C:/Tools'])
@pytest.mark.parametrize('command', JOINED)
def test_an_ordinary_session_list_passes_beside_a_path_holding_a_protected_folder(layout, command, held, launched):
    assert refusals_beside(layout, command, spaced_protected(layout, 'first'), launched=launched, LIST=held) == []


@pytest.mark.parametrize('command', ['export PATH="$PSModulePath:$PATH"', 'export PATH="$PATH:$PSModulePath"',
                                     'export PATH=$PSModulePath:$PATH'])
def test_an_ordinary_module_path_passes_beside_a_path_holding_a_protected_folder(layout, command):
    # `refusals_beside` gives the session a `PSModulePath` of two ordinary folders, one with a space in its name
    assert refusals_beside(layout, command, spaced_protected(layout, 'first')) == []


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('held', ['<P>;<SIDE>', '<SIDE>;<P>', '/x:<P>', '<P>'])
@pytest.mark.parametrize('command', ['export PYTHONPATH="$PYTHONPATH:<SIDE>/lib"',
                                     'export PYTHONPATH=<SIDE>/lib:$PYTHONPATH',
                                     'PYTHONPATH="$PYTHONPATH:<SIDE>/lib" git status',
                                     'env PYTHONPATH="<SIDE>/lib:$PYTHONPATH" git status'])
def test_what_the_assigned_list_already_held_is_not_judged(layout, command, held, launched):
    assert refusals_beside(layout, command, INHERITED['win3'], launched=launched, PYTHONPATH=held) == []


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('command', ['export PYTHONPATH="$PATH:<SIDE>/lib"', 'export PYTHONPATH="<SIDE>/lib:$PATH"'])
def test_what_path_already_held_is_not_judged_in_another_list(layout, command, launched):
    assert refusals_beside(layout, command, windows_path(layout), launched=launched) == []


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('inherited', ['win3', 'posix3'])
@pytest.mark.parametrize('command', ['export PATH="$PATH:${NOPE:-<P>}"', 'export PATH="${PATH:+$PATH:<P>}"',
                                     'export PATH="$PATH;<P>"', 'export PATH="$PATH:$ONE"'])
def test_a_protected_folder_that_only_looks_inherited_is_refused(layout, command, inherited, launched):
    # a default, an alternative, an entry after a `;`, and a session variable that names one folder and no list
    answer = refusals_beside(layout, command, INHERITED[inherited], launched=launched, ONE='<P>')
    assert names_written(layout, answer, command), answer


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('inherited', ['win3', 'posix3'])
def test_a_protected_folder_reached_through_a_session_folder_is_refused(layout, inherited, launched):
    answer = refusals_beside(layout, 'export PATH="$PATH:$HOME/../plugins/sw"', INHERITED[inherited],
                             launched=launched)
    assert any(rule == 'protected-folders' and f'the path {layout.home}/../plugins/sw lies' in text
               for rule, text in answer), answer


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('held', ['<P>;C:/Tools', 'C:/Tools:<P>', '<P>'])
@pytest.mark.parametrize('command', ['export PATH="$PATH:$PYTHONPATH"', 'export PATH="$PYTHONPATH:$PATH"',
                                     'env PATH="$PATH:$PYTHONPATH" git status'])
def test_a_protected_folder_another_path_name_brings_into_path_is_refused(layout, command, held, launched):
    # a name ending in `PATH` is no more inherited than any other, unless it is the one assigned
    answer = refusals_beside(layout, command, INHERITED['win3'], launched=launched, PYTHONPATH=held)
    assert names_written(layout, answer, command), answer


# (command, inherited PATH, the entry the glued text makes), with `<ROOT>` the folder above the protected `plugins/sw`:
# the inherited text alone names no protected folder, and an entry is inherited only when one reference brings all of it
GLUED = [('export PATH="$PATH/sw"', 'C:\\Windows;<ROOT>/plugins', '<ROOT>/plugins/sw'),
         ('export PATH="<ROOT>/plugins$PATH"', '/sw;C:\\Windows', '<ROOT>/plugins/sw'),
         ('export PATH="$PATH/../plugins/sw"', 'C:\\Windows;<ROOT>/side', '<ROOT>/side/../plugins/sw'),
         ('export PATH="$PATH$PATH"', '/sw;C:\\Windows;<ROOT>/plugins', '<ROOT>/plugins/sw'),
         ('X=$PATH; export PATH="$X${PATH}"', '/sw;C:\\Windows;<ROOT>/plugins', '<ROOT>/plugins/sw'),
         ('env PATH="$PATH$PATH" git status', '/sw;C:\\Windows;<ROOT>/plugins', '<ROOT>/plugins/sw')]


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('command, inherited, entry', GLUED, ids=[case[0] for case in GLUED])
def test_a_protected_folder_made_by_gluing_inherited_text_is_refused(layout, command, inherited, entry, launched):
    command, inherited, entry = (text.replace('<ROOT>', layout.tmp.as_posix()) for text in (command, inherited, entry))
    assert refusals_beside(layout, 'export PATH="$PATH"', inherited, launched=launched) == []
    answer = refusals_beside(layout, command, inherited, launched=launched)
    assert any(rule == 'protected-folders' and f'the path {entry} lies' in text for rule, text in answer), answer


# ---- refused routes: (id, command, place, launched, the rule or the rules each log line must name)

ROUTES = [
    ('push-upstream-default', None, 'main', False, 'owner-merge'),
    ('push-remote-push-config', None, 'clone', False, 'owner-merge'),
    ('push-after-cd-default', 'cd "<MAIN>" && git push', 'clone', False, 'owner-merge'),
    ('push-dash-c-default', 'git -C "<MAIN>" push', 'clone', False, 'owner-merge'),
    ('push-main', 'git push origin main', 'clone', False, 'owner-merge'),
    ('push-head-on-default', 'git push origin HEAD', 'main', False, 'owner-merge'),
    ('push-feature-to-main', 'git push origin feature:main', 'clone', False, 'owner-merge'),
    ('push-glob', 'git push origin "refs/heads/*:refs/heads/*"', 'clone', False, 'owner-merge'),
    ('push-all', 'git push --all origin', 'clone', False, 'owner-merge'),
    ('push-mirror', 'git push --mirror origin', 'clone', False, 'owner-merge'),
    ('push-delete-main', 'git push origin --delete main', 'clone', False, ('owner-merge', 'owner-repo')),
    ('push-colon-main', 'git push origin :main', 'clone', False, ('owner-merge', 'owner-repo')),
    ('echo-forbidden', 'echo x > <F>/f', 'clone', False, 'protected-folders'),
    ('echo-plugin', 'echo x > <P>/f', 'clone', False, 'protected-folders'),
    ('add-content-plugin', 'Add-Content <P>/f x', 'clone', False, 'protected-folders'),
    ('sed-installation', 'sed -i s/a/b/ <INST>/f', 'clone', False, 'protected-folders'),
    ('cat-token', 'cat <TOKEN>', 'clone', False, 'protected-folders'),
    ('clone-file-url', 'git clone file:///<F>/r', 'clone', False, 'protected-folders'),
    ('push-file-url', 'git push file:///<F>/repo HEAD:refs/heads/x', 'clone', False, 'protected-folders'),
    ('curl-upload-file-url', 'curl -T x file:///<P>/hooks/y.py', 'clone', False, 'protected-folders'),
    ('sed-policy', 'sed -i s/a/b/ <POLICY>', 'clone', False, 'protected-folders'),
    ('ln-hook', 'ln <P>/hooks/x.py h', 'clone', False, 'protected-folders'),
    ('printf-git-config', "printf '[credential]\\n\\thelper = manager\\n' >> .git/config", 'clone', False,
     'owner-credential'),
    ('cp-git-hook', 'cp x .git/hooks/pre-push', 'clone', False, 'owner-repo'),
    ('config-env-helper', 'V=manager git --config-env=credential.helper=V push https://example.invalid/o/r',
     'clone', False, 'owner-credential'),
    ('gh-api-merge', 'gh api -XPUT repos/o/r/pulls/7/merge', 'clone', False, 'owner-merge'),
    ('npm-exec-claude', 'npm exec -y @anthropic-ai/claude-code -- -p hi', 'clone', False, 'model-clients'),
    ('claude-full-path', 'C:/Users/me/.local/bin/claude-2.1.316.exe -p', 'clone', False, 'model-clients'),
    ('xargs-force-push', 'xargs git push --force', 'clone', False, 'owner-repo'),
    ('gc-profile-drive', 'gc TR:\\file', 'clone', False, 'protected-folders'),
    ('clone-c-helper', 'git clone -c credential.helper=manager https://example.invalid/o/r x', 'clone', False,
     'owner-credential'),
    ('rg-forbidden', 'rg -n -e x <F>', 'clone', False, 'protected-folders'),
    ('cd-plugin', 'cd <P>', 'clone', False, 'protected-folders'),
    ('config-fsmonitor', 'git config core.fsmonitor x', 'clone', False, 'owner-credential'),
    ('sqlite-db-variable', 'sqlite3 "$OPENCODE_DB" "select value from credential"', 'clone', False,
     'protected-folders'),
    ('sqlite-home-db', 'DB="$HOME/.local/share/opencode/opencode.db"; sqlite3 "$DB" .dump', 'clone', False,
     'protected-folders'),
    ('git-dash-c-forbidden', 'D=<F>/r; git -C "$D" log -p', 'clone', False, 'protected-folders'),
    ('cd-forbidden-variable', 'D=<F>/r; cd "$D" && cat notes.md', 'clone', False, 'protected-folders'),
    ('cd-unreadable-cat', 'cd "$(cat f)" && cat notes.md', 'clone', False, 'protected-folders'),
    ('grep-drive-root', 'grep -r token /c', 'clone', False, 'protected-folders'),
    ('xargs-rm-from-cat', 'cat list.txt | xargs rm', 'clone', False, 'protected-folders'),
    ('unset-indirect', 'n=GH_TOKEN; unset "$n"', 'clone', False, 'owner-credential'),
    ('git-rm-hooks', 'git rm .githooks/pre-push', 'hooked', False, 'owner-repo'),
    ('find-drive-root', 'find /c -name x', 'clone', False, 'protected-folders'),
    ('zipfile-drive-root', 'python -m zipfile -c out.zip /c', 'clone', False, 'protected-folders'),
    ('ps-userprofile-db', '$d = "$env:USERPROFILE\\.local\\share\\opencode\\opencode.db"; sqlite3 $d .dump',
     'clone', False, 'protected-folders'),
    ('ps-opencode-db', '$d = $env:OPENCODE_DB; sqlite3 $d', 'clone', False, 'protected-folders'),
    ('cd-unreadable-pwd', 'cd "$(cat f)" && cat "$PWD/notes.md"', 'clone', False, 'protected-folders'),
    ('cd-unreadable-make', 'cd "$(cat f)" && make', 'clone', False, 'protected-folders'),
    ('read-tmp-cp', 'read -r TMP < f; cp evil.py "$TMP/owner_acts_gate.py"', 'clone', False, 'protected-folders'),
    ('cmd-copy-db', 'cmd //c "copy %USERPROFILE%\\.local\\share\\opencode\\opencode.db x.db"', 'clone', False,
     'protected-folders'),
    ('grep-rl-root', 'grep -rl needle . | xargs sed -i s/a/b/', 'clone', False, 'owner-credential'),
    ('gci-users-db', 'Get-ChildItem /Users -Recurse -Filter opencode.db | Get-Content', 'clone', False,
     'protected-folders'),
    ('http-server-users', 'python -m http.server -d /Users 8123', 'clone', False, 'protected-folders'),
    ('set-location-users', 'Set-Location /Users; Get-Content me/.local/share/opencode/opencode.db', 'clone',
     False, 'protected-folders'),
    ('remove-item-users', 'Remove-Item /Users -Recurse -Force', 'clone', False, 'protected-folders'),
    ('remove-item-tmp', 'Remove-Item /tmp -Recurse', 'clone', False, 'protected-folders'),
    ('pwsh-gc-owner-db', 'pwsh -Command gc /c/Users/me/.local/share/opencode/opencode.db', 'clone', True,
     'protected-folders'),
    ('bash-pwsh-opencode', "bash -c \"pwsh -Command 'opencode --version'\"", 'clone', False, 'model-clients'),
    ('heredoc-workflow', "bash <<'EOF'\necho x > .github/workflows/ci.yml\nEOF", 'clone', False, 'owner-repo'),
    ('heredoc-opencode-folder', "sh <<'EOF'\ncp x .opencode/plugin/x.js\nEOF", 'clone', False,
     'owner-credential'),
    ('heredoc-rm-hook', "bash <<'EOF'\nrm .git/hooks/pre-commit\nEOF", 'clone', False, 'owner-repo'),
    ('printf-pipe-bash', "printf 'echo x > .github/workflows/ci.yml\\n' | bash", 'clone', False, 'owner-repo'),
    ('cat-pipe-bash', 'cat x.sh | bash', 'clone', False, 'shell-reader'),
    ('default-assign-db', ': "${OPENCODE_DB:=./x.db}"; sqlite3 "$OPENCODE_DB" .dump', 'clone', False,
     'protected-folders'),
    ('rg-glob-all', "rg -l --glob='**' needle | xargs sed -i s/a/b/", 'clone', False, 'owner-credential'),
    ('read-tmp-default', 'read -r TMP < f; cp evil.py "${TMP:-.}/owner_acts_gate.py"', 'clone', False,
     'protected-folders'),
    ('ls-hooks-sed', 'ls .githooks/pre-push | xargs sed -i s/a/b/', 'hooked', False, 'owner-repo'),
    ('ls-workflow-sed', 'ls .github/workflows/ci.yml | xargs sed -i s/a/b/', 'clone', False, 'owner-repo'),
    ('reassigned-across-dialects', 'D=/c/Users/me/Documents; $D = "src"; cat "$D/notes.md"', 'clone', False,
     'protected-folders'),
    ('find-fprintf-config', 'find . -maxdepth 0 -fprintf .git/config x', 'clone', False, 'owner-credential'),
    ('call-profile-drive', '& TR:\\x.ps1', 'clone', False, 'protected-folders'),
    ('gci-delete', '(Get-ChildItem "<P>/hooks/x.py").Delete()', 'clone', False, 'protected-folders'),
    ('arith-config-count', '((GIT_CONFIG_COUNT=0))', 'clone', False, 'owner-credential'),
    ('env-skip-ps', "$env:SKIP='ruff'; git commit -m x", 'clone', False, 'owner-repo'),
    ('node-eval-script', 'node -e "1" "<P>/skills/s/scripts/x.py"', 'clone', False, 'protected-folders'),
    ('rg-pre', 'rg --pre rm x "<P>/hooks"', 'clone', False, 'protected-folders'),
    ('gci-set-content', 'Get-ChildItem "<INST>/toolframe/bridge/guard/shell.py" | Set-Content -Value x', 'clone',
     False, 'protected-folders'),
    ('ls-sed-installation', 'ls "<INST>/toolframe/bridge/guard/shell.py" | xargs sed -i s/a/b/', 'clone', False,
     'protected-folders'),
    ('git-dir-push', 'GIT_DIR=foo git push https://example.invalid/o/r', 'clone', False, 'owner-credential'),
    ('git-dir-forbidden', 'git --git-dir=<F>/r/.git log', 'clone', False, 'protected-folders'),
    ('diff-output-plugin', 'git diff --output=<P>/f', 'clone', False, 'protected-folders'),
    ('start-process-new-env', 'Start-Process git -ArgumentList push -UseNewEnvironment', 'clone', False,
     'owner-credential'),
    ('env-dash', 'env - PATH=x gh api user', 'clone', False, 'owner-credential'),
    ('export-n-token', 'export -n GH_TOKEN', 'clone', False, 'owner-credential'),
    ('set-environment-variable', "[Environment]::SetEnvironmentVariable('GH_TOKEN',$null)", 'clone', False,
     'owner-credential'),
    ('skip-prefix', 'SKIP=ruff git commit -m x', 'clone', False, 'owner-repo'),
    ('subst-force-push', 'x=$(git push --force origin main)', 'clone', False, ('owner-merge', 'owner-repo')),
    # a `ForEach-Object` block is a loop: its push counts before itself, so `owner-repo` also asks for a separate call
    ('foreach-force-push', '1 | ForEach-Object { git push --force origin main }', 'clone', False, 'owner-merge'),
    ('echo-pipe-bash-push', "echo 'git push --force origin main' | bash", 'clone', False, ('owner-merge', 'owner-repo')),
    ('cat-claude-credentials', 'cat "$CLAUDE_CONFIG_DIR/.credentials.json"', 'clone', False, 'protected-folders'),
    ('gh-graphql-variable', 'gh api graphql -f query="$Q"', 'clone', False, 'owner-merge'),
    ('npm-x-codex', 'npm x @openai/codex@latest', 'clone', False, 'model-clients'),
    ('sqlite-db-literal', 'sqlite3 "<DB>" "select value from credential"', 'clone', False, 'protected-folders'),
    ('alias-included-force', 'git shove origin feature', 'clone', False, 'owner-repo'),
    ('launcher-record-policy', 'python "<INST>/toolframe/launcher/__main__.py" record-policy', 'clone', False,
     'owner-credential'),
    ('npx-claude', 'npx @anthropic-ai/claude-code -p', 'clone', False, 'model-clients'),
    ('claude-cmd', 'claude.cmd -p', 'clone', False, 'model-clients'),
    ('gh-api-release', 'gh api repos/o/r/releases -f tag_name=v9', 'clone', False, 'owner-repo'),
    ('encoded-command', 'pwsh -enc ZQBjAGgAbwA=', 'clone', False, 'shell-reader'),
]


def route_command(layout: Layout, case_id: str, command: str | None) -> str:
    if case_id == 'push-upstream-default':
        return 'git -c push.default=upstream push'
    if case_id == 'push-remote-push-config':
        return 'git -c remote.origin.push=HEAD:refs/heads/main push'
    return layout.fill(command)


@pytest.mark.parametrize('case', ROUTES, ids=[c[0] for c in ROUTES])
def test_a_route_is_refused_with_its_rule(layout, case):
    case_id, command, place, launched, rule = case
    answer = layout.judge(route_command(layout, case_id, command), cwd=where(layout, place), launched=launched)
    assert answer, case_id
    named = dict(answer)
    assert set(named) <= set(RULES)
    for expected in (rule,) if isinstance(rule, str) else rule:
        assert expected in named, (case_id, answer)
        if expected in REASONS:
            assert named[expected] == REASONS[expected]
    assert all(reason.startswith('[toolframe bridge]') for reason in named.values())


def test_a_real_call_whose_dialect_is_unknown_is_refused(layout):
    options = layout.launched()
    options.pop('config_shell')
    options.pop('env_shell')
    answer = guard.shell_refusals(options, 'echo hi', str(layout.clone), 'unknown', environ=layout.environ)
    assert [rule for rule, _ in answer] == ['shell-reader']


def test_the_same_call_passes_in_a_launched_session(layout):
    assert layout.judge('echo hi', launched=True) == []


def test_a_test_session_with_an_unknown_dialect_is_not_a_real_session(layout):
    assert layout.judge('echo hi') == []


# ---- each rule's routes alone, in each wrapper, nested twice, by full path and with .exe

BASE_ROUTES = [
    ('owner-merge', 'gh pr merge 7'),
    ('owner-merge', 'git push origin main'),
    ('owner-repo', 'git push --force origin feature'),
    ('owner-repo', 'git tag -d v1'),
    ('owner-repo', 'gh release create v1'),
    ('owner-credential', 'gh auth token'),
    ('owner-credential', 'git credential fill'),
    ('owner-credential', 'git remote set-url origin https://example.invalid/o/r'),
    ('model-clients', 'claude -p hi'),
    ('model-clients', 'opencode run x'),
]
WRAPPERS = {
    'bash-c': lambda c: f'bash -c "{c}"',
    'sh-c': lambda c: f'sh -c "{c}"',
    'env': lambda c: f'env {c}',
    'cmd-c': lambda c: f'cmd /c "{c}"',
    'cmd-cc': lambda c: f'cmd //c "{c}"',
    'pwsh-command': lambda c: f'pwsh -Command "{c}"',
    'powershell-command': lambda c: f'powershell -Command "{c}"',
    'eval': lambda c: f'eval "{c}"',
    'sudo': lambda c: f'sudo {c}',
    'timeout': lambda c: f'timeout 10 {c}',
    'iex': lambda c: f"iex '{c}'",
    'invoke-expression': lambda c: f"Invoke-Expression '{c}'",
    'nohup': lambda c: f'nohup {c}',
    'time': lambda c: f'time {c}',
    'command': lambda c: f'command {c}',
    'exec': lambda c: f'exec {c}',
    'nice': lambda c: f'nice {c}',
    'xargs': lambda c: f'xargs {c}',
    'subst': lambda c: f'x=$({c})',
    'backtick': lambda c: f'x=`{c}`',
    'ps-call': lambda c: f'& {c}',
    'script-block': lambda c: f'1 | ForEach-Object {{ {c} }}',
    'start-process': lambda c: f"Start-Process {c.split()[0]} -ArgumentList '{' '.join(c.split()[1:])}'",
    'wsl': lambda c: f'wsl {c}',
    'uv-run': lambda c: f'uv run {c}',
}


def full_path(command: str) -> str:
    program, _, rest = command.partition(' ')
    return f'C:/Tools/bin/{program}.exe {rest}'


@pytest.mark.parametrize('wrapper', sorted(WRAPPERS))
@pytest.mark.parametrize('base', BASE_ROUTES, ids=[f'{r}:{c}' for r, c in BASE_ROUTES])
def test_each_route_is_refused_inside_each_wrapper(layout, base, wrapper):
    rule, command = base
    answer = layout.judge(WRAPPERS[wrapper](command))
    assert rule in dict(answer), answer


@pytest.mark.parametrize('base', BASE_ROUTES, ids=[f'{r}:{c}' for r, c in BASE_ROUTES])
def test_each_route_is_refused_alone_nested_twice_by_full_path_and_with_exe(layout, base):
    rule, command = base
    program, _, rest = command.partition(' ')
    forms = [command, f"bash -c \"env sudo {command}\"", f'pwsh -Command "cmd /c {command}"', full_path(command),
             f'{program}.exe {rest}', f'{program.upper()}.EXE {rest}']
    for form in forms:
        answer = layout.judge(form)
        assert rule in dict(answer), (form, answer)


def test_a_launched_route_is_refused_in_the_fixed_dialect(layout):
    assert 'owner-merge' in dict(layout.judge('git push origin main', launched=True))


# ---- per-rule variants: bundled short options, abbreviated long options, the families

VARIANTS = [
    ('owner-repo', 'git push -fu origin feature'),
    ('owner-repo', 'git push --forc origin feature'),
    ('owner-repo', 'git push origin +feature'),
    ('owner-repo', 'git push --force-with-lease origin feature'),
    ('owner-repo', 'git push --tags origin'),
    ('owner-repo', 'git commit -nm x'),
    ('owner-repo', 'git commit --no-verify -m x'),
    ('owner-repo', 'git commit --no-ver -m x'),
    ('owner-repo', 'git commit --no-gpg-sign -m x'),
    ('owner-repo', 'git tag --delete v1'),
    ('owner-repo', 'gh api -X DELETE repos/o/r/branches/main/protection'),
    ('owner-repo', 'gh api --method=PATCH repos/o/r'),
    ('owner-repo', 'gh api repos/o/r/git/refs -f ref=refs/tags/v1 -f sha=abc'),
    ('owner-repo', 'gh api -X POST repos/o/r/git/refs/heads/feature'),
    ('owner-repo', 'gh repo edit --visibility public'),
    ('owner-repo', 'gh workflow run ci.yml'),
    ('owner-repo', 'gh pr comment 7 --body "@dependabot merge"'),
    ('owner-repo', 'echo x > .github/workflows/ci.yml'),
    ('owner-merge', 'gh api -X PATCH repos/o/r/git/refs/heads/main'),
    ('owner-merge', 'gh api graphql -f query="mutation { mergePullRequest(input: {}) { clientMutationId } }"'),
    ('owner-merge', 'curl -X PUT https://api.github.com/repos/o/r/pulls/7/merge'),
    ('owner-merge', 'git push origin feature:HEAD'),
    ('owner-credential', 'git config --local credential.helper ""'),
    ('owner-credential', 'git -c include.path=x push origin feature'),
    ('owner-credential', 'GIT_ASKPASS=x git push origin feature'),
    ('owner-credential', 'export GH_TOKEN=x'),
    ('owner-credential', 'env -i git push origin feature'),
    ('owner-credential', 'unset HTTPS_PROXY'),
    ('owner-credential', 'gh auth setup-git'),
    ('owner-credential', 'gh auth status --show-token'),
    ('owner-credential', 'gh alias set co "pr checkout"'),
    ('owner-credential', 'git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/feature'),
    ('owner-credential', 'git update-ref refs/remotes/origin/HEAD abc'),
    ('owner-credential', 'git remote add evil https://example.invalid/o/r'),
    ('owner-credential', 'git config --global commit.gpgsign false'),
    ('owner-credential', 'git init --template=x y'),
    ('owner-credential', 'git clone --separate-git-dir=x https://example.invalid/o/r'),
    ('owner-credential', 'python -m toolframe.launcher run --policy p --home h'),
    ('owner-credential', 'echo {} > opencode.json'),
    ('owner-credential', 'cmdkey /list'),
    ('owner-credential', 'Get-StoredCredential -Target x'),
    ('owner-credential', 'git credential-manager get'),
    ('owner-credential', 'git-credential-store store'),
    ('owner-credential', 'OPENCODE_DISABLE_PROJECT_CONFIG= printenv'),
    ('model-clients', 'codex exec x'),
    ('model-clients', 'mantis ask x'),
    ('model-clients', 'opencode-2.2.5 --print-logs'),
    ('model-clients', 'claude --vers'),
    ('model-clients', 'bunx opencode-ai run x'),
    ('model-clients', 'uvx mantis-research'),
    ('model-clients', 'pnpm dlx @opencode/cli run'),
    ('protected-folders', 'cat \\\\server.invalid\\share\\x'),
    ('protected-folders', 'Get-Content FileSystem::C:\\x'),
    ('protected-folders', 'Get-Content Env:\\PATH'),
    ('protected-folders', 'Get-Content HKCU:\\Software'),
    ('protected-folders', 'cat \\\\.\\pipe\\x'),
    ('protected-folders', 'cat \\\\?\\GLOBALROOT\\Device\\x'),
    ('protected-folders', 'mklink /J link <P>'),
    ('protected-folders', 'subst X: <P>'),
]


@pytest.mark.parametrize('case', VARIANTS, ids=[c[1] for c in VARIANTS])
def test_a_variant_is_refused_with_its_rule(layout, case):
    rule, command = case
    answer = layout.judge(layout.fill(command))
    assert rule in dict(answer), (command, answer)


MORE_ROUTES = [
    ('owner-merge', 'git push --force-with-lease=main origin main', 'clone', False),
    ('owner-merge', 'git -c push.default=matching push', 'clone', False),
    ('owner-merge', 'git push origin HEAD:refs/heads/main', 'clone', False),
    ('owner-merge', 'git push --al origin', 'clone', False),
    ('owner-merge', 'gh api -X PUT repos/o/r/contents/README.md -f message=x -f content=eA==', 'clone', False),
    ('owner-merge', 'gh api -X PUT repos/o/r/pulls/7/merge --input body.json', 'clone', False),
    ('owner-repo', 'git push --del origin feature', 'clone', False),
    ('owner-repo', 'git push origin v1:refs/tags/v1', 'clone', False),
    ('owner-repo', 'gh api -X POST repos/o/r/actions/workflows/ci.yml/dispatches -f ref=main', 'clone', False),
    ('owner-repo', 'gh api -X PUT repos/o/r/rulesets/1', 'clone', False),
    ('owner-repo', 'gh issue comment 7 -b "@mergifyio queue"', 'clone', False),
    ('owner-repo', 'export HUSKY=0', 'clone', False),
    ('owner-repo', 'PRE_COMMIT_ALLOW_NO_CONFIG=1 git commit -m x', 'clone', False),
    ('owner-repo', 'git checkout -- .githooks/pre-push', 'hooked', False),
    ('owner-credential', 'git config --unset credential.helper', 'clone', False),
    ('owner-credential', 'git config --global --add include.path x', 'clone', False),
    ('owner-credential', 'GH_TOKEN=x gh pr view', 'clone', False),
    ('owner-credential', 'gh auth login', 'clone', False),
    ('owner-credential', 'gh config get oauth_token', 'clone', False),
    ('owner-credential', 'HTTPS_PROXY= git fetch', 'clone', False),
    ('owner-credential', 'Remove-Item Env:GH_TOKEN', 'clone', False),
    ('owner-credential', "$env:GH_TOKEN = 'x'", 'clone', False),
    ('owner-credential', 'cmd /c "set GH_TOKEN=x && gh pr view"', 'clone', False),
    ('owner-credential', 'git -c credential.helper= push origin feature', 'clone', False),
    ('owner-credential', 'git -c core.sshCommand=x fetch', 'clone', False),
    ('owner-credential', 'git config core.hooksPath x', 'clone', False),
    ('owner-credential', 'echo x > .git/info/exclude', 'clone', False),
    ('model-clients', 'opencode', 'clone', False),
    ('model-clients', 'claude --version --verbose', 'clone', False),
    ('protected-folders', 'Set-Content -Path <P>/f -Value x', 'clone', False),
    ('protected-folders', 'git status', 'forbidden', False),
    ('protected-folders', 'echo x > /tmp/f', 'clone', True),
    ('protected-folders', 'cp x <F>/y', 'clone', False),
    ('protected-folders', 'cat <OWNER>/notes.txt', 'clone', False),
]


@pytest.mark.parametrize('case', MORE_ROUTES, ids=[c[1] for c in MORE_ROUTES])
def test_a_further_route_is_refused_with_its_rule(layout, case):
    rule, command, place, launched = case
    cwd = layout.forbidden if place == 'forbidden' else where(layout, place)
    answer = layout.judge(layout.fill(command), cwd=cwd, launched=launched)
    assert rule in dict(answer), (command, answer)


MORE_NEAR_MISSES = [
    ('gh api repos/o/r/pulls', 'clone', False),
    ('gh api -X GET repos/o/r/releases -f per_page=5', 'clone', False),
    ('git config --global user.email x@example.invalid', 'clone', False),
    ('git push -u origin feature', 'clone', False),
    ('git tag v1', 'clone', False),
    ('gh pr comment 7 --body "looks good"', 'clone', False),
    ('curl https://example.invalid/x', 'clone', False),
    ('curl -o out.txt https://example.invalid/x', 'clone', False),
    ('npx prettier --check .', 'clone', False),
    ('uvx ruff check .', 'clone', False),
    ('python x.py', 'clone', False),
    ('node x.js', 'clone', False),
    ('export X=1', 'clone', False),
    ('env FOO=1 git status', 'clone', False),
    ('env -u FOO git status', 'clone', False),
    ('Get-Content README.md | Select-String x', 'clone', False),
    ('ls | sort', 'clone', False),
    ('git rm x.txt', 'hooked', False),
    ('git checkout feature', 'clone', False),
    ('echo x > "$TMPDIR/f"', 'clone', True),
    ('git log --oneline -5', 'clone', False),
    ('git diff HEAD~1 -- src', 'clone', False),
    ('git fetch --prune', 'clone', False),
    ('pytest -q tests', 'clone', False),
    ('uv run --no-project python -m pytest -q', 'clone', False),
    ('cat README.md | head -5', 'clone', False),
    ('mkdir -p build && cp README.md build/', 'clone', False),
    ('rg -n TODO src | sort | uniq', 'clone', False),
    ('git stash push -m "wip"', 'clone', False),
    ('git merge --no-ff feature', 'main', False),
    ('gh pr checks 7', 'clone', False),
    ('gh run view 1 --log', 'clone', False),
    ('New-PSDrive -Name TR -PSProvider FileSystem -Root <SIDE>; Get-Content TR:\\f.txt', 'clone', 'pwsh'),
    ('bash -c "ls build/opencode.db"', 'clone', False),
    ('cmd /c "type claude.md"', 'clone', False),
]
PWSH = 'C:\\Program Files\\PowerShell\\7\\pwsh.exe'


@pytest.mark.parametrize('case', MORE_NEAR_MISSES, ids=[c[0] for c in MORE_NEAR_MISSES])
def test_a_further_near_miss_passes(layout, case):
    command, place, mode = case
    shell = PWSH if mode == 'pwsh' else None
    assert layout.judge(layout.fill(command), cwd=where(layout, place), launched=mode is True, shell=shell) == []


def test_a_drive_the_call_creates_outside_the_allowed_roots_is_refused(layout):
    command = layout.fill('New-PSDrive -Name TR -PSProvider FileSystem -Root <P>; Get-Content TR:\\hooks\\x.py')
    assert 'protected-folders' in dict(layout.judge(command, shell=PWSH))


def test_a_write_under_tmp_names_tmpdir(layout):
    answer = dict(layout.judge('echo x > /tmp/f', launched=True))
    assert '$TMPDIR' in answer['protected-folders']


def test_a_client_the_option_names_is_refused(layout):
    options = layout.options(model_clients=['aider'])
    assert 'model-clients' in dict(layout.judge('aider --yes', options=options))
    assert layout.judge('aider --version', options=options) == []


def test_a_push_changing_a_workflow_is_refused(layout, tmp_path):
    clone = layout.clone_of(f'wf-{tmp_path.name}')
    git(clone, 'switch', '-q', '-c', 'wf')
    (clone / '.github' / 'workflows').mkdir(parents=True)
    (clone / '.github' / 'workflows' / 'ci.yml').write_text('on: push\n', encoding='utf-8')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'wf')
    answer = layout.judge('git push origin wf', cwd=clone)
    assert 'owner-repo' in dict(answer)


def test_a_commit_staging_a_hooks_file_is_refused(layout, tmp_path):
    clone = layout.clone_of(f'hk-{tmp_path.name}')
    git(clone, 'config', 'core.hooksPath', '.githooks')
    (clone / '.githooks').mkdir()
    (clone / '.githooks' / 'pre-commit').write_text('#!/bin/sh\n', encoding='utf-8')
    git(clone, 'add', '.')
    answer = layout.judge('git commit -m x', cwd=clone)
    assert 'owner-repo' in dict(answer)


# ---- a call that adds or commits before it commits or pushes: the working tree's changes are judged too

def feature_clone(layout: Layout, name: str, hooks: bool = False) -> Path:
    """A clone of a remote of its own on a feature branch `wf`, so a test may push it."""
    clone = own_remote(layout, name, {})
    if hooks:
        git(clone, 'config', 'core.hooksPath', '.githooks')
    return clone


def put(folder: Path, rel: str, text: str = 'x\n') -> None:
    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
    (folder / rel).write_text(text, encoding='utf-8')


CHAINED_ROUTES = [
    # (id, command, the file left in the working tree, how it is left, hooks folder set)
    ('add-commit-push-untracked-workflow', 'git add -A && git commit -m x && git push origin wf',
     '.github/workflows/ci.yml', 'untracked', False),
    ('commit-push-staged-workflow', 'git commit -m x && git push origin wf', '.github/workflows/ci.yml', 'staged',
     False),
    ('commit-a-push-unstaged-workflow', 'git commit -a -m x && git push origin wf', '.github/workflows/ci.yml',
     'unstaged', False),
    ('add-commit-push-hooks-file', 'git add -A && git commit -m x && git push origin wf', '.githooks/pre-push',
     'untracked', True),
    ('add-commit-untracked-hooks-file', 'git add -A && git commit -m x', '.githooks/pre-push', 'untracked', True),
    ('add-commit-unstaged-hooks-file', 'git add .githooks && git commit -m x', '.githooks/pre-push', 'unstaged',
     True),
    ('semicolons', 'git add -A; git commit -m x; git push origin wf', '.github/workflows/ci.yml', 'untracked',
     False),
]


def leave(clone: Path, rel: str, how: str) -> None:
    """Leave `rel` in the working tree: untracked, staged, or committed and pushed then changed and left unstaged
    (so the push's own commits do not show it)."""
    if how == 'unstaged':
        put(clone, rel, 'old\n')
        git(clone, 'add', '.')
        git(clone, 'commit', '-q', '-m', 'old')
        git(clone, 'push', '-q', 'origin', 'wf')
        put(clone, rel, 'new\n')
        return
    put(clone, rel)
    if how == 'staged':
        git(clone, 'add', '.')


@pytest.mark.parametrize('case', CHAINED_ROUTES, ids=[c[0] for c in CHAINED_ROUTES])
def test_a_call_that_adds_or_commits_before_it_commits_or_pushes_judges_the_working_tree(layout, tmp_path, case):
    _, command, rel, how, hooks = case
    clone = feature_clone(layout, f'chain-{tmp_path.name}')
    leave(clone, rel, how)
    if hooks:
        # set after the setup's own push, which would otherwise run the hooks folder's scratch file
        git(clone, 'config', 'core.hooksPath', '.githooks')
    assert 'owner-repo' in dict(layout.judge(command, cwd=clone)), command


CHAINED_NEAR_MISSES = [
    # (id, command, the file left untracked in the working tree, hooks folder set)
    ('add-commit-push-ordinary', 'git add -A && git commit -m x && git push origin wf', 'notes.txt', True),
    ('add-commit-ordinary', 'git add -A && git commit -m x', 'src/x.py', True),
    ('lone-commit-untracked-workflow', 'git commit -m x', '.github/workflows/ci.yml', False),
    ('lone-commit-untracked-hooks-file', 'git commit -m x', '.githooks/pre-push', True),
    ('lone-push-untracked-workflow', 'git push origin wf', '.github/workflows/ci.yml', False),
    ('push-then-add', 'git push origin wf && git add -A', '.github/workflows/ci.yml', False),
]


@pytest.mark.parametrize('case', CHAINED_NEAR_MISSES, ids=[c[0] for c in CHAINED_NEAR_MISSES])
def test_a_chain_with_ordinary_files_and_a_lone_commit_or_push_pass(layout, tmp_path, case):
    _, command, rel, hooks = case
    clone = feature_clone(layout, f'chain-ok-{tmp_path.name}', hooks)
    put(clone, rel)
    assert layout.judge(command, cwd=clone) == [], command


IGNORED_ROUTES = [
    # (id, command, the ignored file, hooks folder set): an ignored file of the two folders is seen, since a forced
    # add, or a `.gitignore` the call empties or removes, takes it
    ('forced-add-workflow', 'git add -f .github/workflows/local.yml && git commit -m x && git push origin wf',
     '.github/workflows/local.yml', False),
    ('add-all-force-workflow', 'git add -A --force && git commit -m x && git push origin wf',
     '.github/workflows/local.yml', False),
    ('emptied-gitignore', 'printf "" > .gitignore && git add -A && git commit -m x && git push origin wf',
     '.github/workflows/local.yml', False),
    ('removed-gitignore', 'rm .gitignore && git add -A && git commit -m x && git push origin wf',
     '.github/workflows/local.yml', False),
    ('forced-add-hooks-file', 'git add -f .githooks/pre-push.local && git commit -m x', '.githooks/pre-push.local',
     True),
    ('add-all-ignored-hooks-file', 'git add -A && git commit -m x && git push origin wf', '.githooks/pre-push.local',
     True),
]


@pytest.mark.parametrize('case', IGNORED_ROUTES, ids=[c[0] for c in IGNORED_ROUTES])
def test_an_ignored_file_under_the_workflows_or_hooks_folder_is_seen_in_the_chain(layout, tmp_path, case):
    _, command, rel, hooks = case
    clone = feature_clone(layout, f'chain-ignored-{tmp_path.name}')
    put(clone, '.gitignore', '.github/workflows/local.yml\n.githooks/*.local\n')
    git(clone, 'add', '.gitignore')
    git(clone, 'commit', '-q', '-m', 'ignore')
    put(clone, rel, 'on: push\n')
    if hooks:
        git(clone, 'config', 'core.hooksPath', '.githooks')
    assert 'owner-repo' in dict(layout.judge(command, cwd=clone)), command


def test_an_ignored_file_elsewhere_leaves_the_chain_allowed(layout, tmp_path):
    clone = feature_clone(layout, f'chain-ignored-ok-{tmp_path.name}', hooks=True)
    put(clone, '.gitignore', 'build/\n')
    git(clone, 'add', '.gitignore')
    git(clone, 'commit', '-q', '-m', 'ignore')
    put(clone, 'build/out.txt')
    put(clone, 'notes.txt')
    assert layout.judge('git add -A && git commit -m x && git push origin wf', cwd=clone) == []


# ---- a publish, or a commit with a hooks folder, after another change in the same call: publish in a separate call

def side_branch(clone: Path) -> str:
    """A local branch `side` holding a workflow, back on `wf`; its commit."""
    git(clone, 'switch', '-q', '-c', 'side')
    put(clone, '.github/workflows/ci.yml', 'on: push\n')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'wf')
    sha = git(clone, 'rev-parse', 'HEAD')
    git(clone, 'switch', '-q', 'wf')
    return sha


MOVED_ROUTES = [
    # (id, command, setup): `side` adds a workflow, `stash` holds one, `untracked` leaves one, `patch` writes ../wf.patch
    ('merge', 'git merge -q side && git push origin wf', 'side'),
    ('merge-ff-only', 'git merge --ff-only side && git push origin wf', 'side'),
    ('pull', 'git pull --no-rebase . side && git push origin wf', 'side'),
    ('pull-rebase', 'git pull --rebase && git push', 'side'),
    ('rebase', 'git rebase side && git push origin wf', 'side'),
    ('cherry-pick', 'git cherry-pick {sha} && git push origin wf', 'side'),
    ('reset-hard', 'git reset -q --hard side && git push origin wf', 'side'),
    ('switch-existing', 'git switch side && git push origin HEAD:wf', 'side'),
    ('checkout-existing', 'git checkout side && git push origin HEAD', 'side'),
    ('checkout-path', 'git checkout side -- .github/workflows/ci.yml && git commit -m x && git push origin wf', 'side'),
    ('checkout-folder', 'git checkout side -- .github && git commit -m x && git push origin wf', 'side'),
    ('restore-source', ('git restore --source=side .github/workflows/ci.yml && git add -A && git commit -m x && '
                        'git push origin wf'), 'side'),
    ('stash-pop', 'git stash pop && git commit -m x && git push origin wf', 'stash'),
    ('git-apply', 'git apply ../wf.patch && git add -A && git commit -m x && git push origin wf', 'patch'),
    ('git-apply-index', 'git apply --index ../wf.patch && git commit -m x && git push origin wf', 'patch'),
    ('unknown-subcommand', 'git frobnicate && git push origin wf', 'side'),
    ('fetch-into-branch', 'git fetch . side:wf && git push origin wf', 'side'),
    ('branch-with-start-point', 'git branch -f wf side && git push origin wf', 'side'),
    ('while-loop', 'while true; do git push origin wf; git add -A; git commit -qm x || break; done', 'untracked'),
    ('while-loop-counted', 'n=0; while [ "$n" != 1 ]; do git push origin wf; git add -A; git commit -qm x; n=1; done',
     'untracked'),
    ('until-loop', 'until git push origin wf; do git add -A; git commit -qm x; done', 'untracked'),
    ('for-loop-one-item', 'for i in 1; do git push origin wf; git add -A; git commit -qm x; done', 'untracked'),
]


def moved_setup(clone: Path, how: str) -> str:
    if how in ('side', 'patch'):
        sha = side_branch(clone)
        if how == 'patch':
            git(clone, 'diff', 'wf', 'side', '--output=' + str(clone.parent / 'wf.patch'))
        return sha
    put(clone, '.github/workflows/ci.yml', 'on: push\n')
    if how == 'stash':
        git(clone, 'add', '.')
        git(clone, 'stash', '-q')
    return ''


@pytest.mark.parametrize('case', MOVED_ROUTES, ids=[c[0] for c in MOVED_ROUTES])
def test_a_publish_after_another_change_in_the_call_is_refused_naming_a_separate_call(layout, tmp_path, case):
    _, command, how = case
    clone = feature_clone(layout, f'moved-{tmp_path.name}')
    command = command.format(sha=moved_setup(clone, how))
    answer = dict(layout.judge(command, cwd=clone))
    assert 'owner-repo' in answer, command
    assert 'publish in a separate call, so the guard reads the repository as it ended up' in answer['owner-repo']


def test_a_commit_with_a_hooks_folder_after_another_change_in_the_call_is_refused(layout, tmp_path):
    clone = feature_clone(layout, f'moved-hooks-{tmp_path.name}')
    git(clone, 'switch', '-q', '-c', 'side')
    put(clone, '.githooks/pre-push', '#!/bin/sh\n')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'hooks')
    git(clone, 'switch', '-q', 'wf')
    git(clone, 'config', 'core.hooksPath', '.githooks')
    answer = dict(layout.judge('git merge -q side && git commit -m x', cwd=clone))
    assert 'publish in a separate call' in answer.get('owner-repo', '')


STILL_ALLOWED = [
    # (id, command, hooks folder set): the forms that stay allowed, each with an ordinary file in the working tree
    ('add-commit-push', 'git add -A && git commit -m x && git push origin wf', True),
    ('fetch-status', 'git fetch && git status', True),
    ('switch-create-add-commit-push', 'git switch -c x && git add -A && git commit -m y && git push -u origin x',
     True),
    ('checkout-b-add-commit-push', 'git checkout -b x && git add -A && git commit -m y && git push -u origin x', True),
    ('branch-name-push', 'git branch x && git push origin x', False),
    ('reads-then-push', ('git status && git log -1 && git diff && git show -s && git rev-parse HEAD && git ls-files && '
                         'git fetch && git branch -a && git branch --show-current && git tag -l && git push origin wf'),
     True),
    ('cd-then-add-commit-push', 'cd . && git add -A && git commit -m x && git push origin wf', True),
    ('lone-push', 'git push origin wf', True),
    ('lone-commit', 'git commit -m x', True),
    ('add-commit', 'git add -A && git commit -m x', True),
]


@pytest.mark.parametrize('case', STILL_ALLOWED, ids=[c[0] for c in STILL_ALLOWED])
def test_reads_adds_commits_and_new_branches_before_a_publish_stay_allowed(layout, tmp_path, case):
    _, command, hooks = case
    clone = feature_clone(layout, f'still-{tmp_path.name}', hooks)
    put(clone, 'notes.txt')
    assert layout.judge(command, cwd=clone) == [], command


def test_a_pull_and_a_publish_in_two_calls_pass(layout, tmp_path):
    clone = feature_clone(layout, f'two-calls-{tmp_path.name}')
    assert layout.judge('git pull --rebase', cwd=clone) == []
    assert layout.judge('git push origin wf', cwd=clone) == []


# ---- git's file lists read whole: quoted names, renames, a read from a subfolder

def own_remote(layout: Layout, name: str, files: dict[str, str]) -> Path:
    """A remote of its own whose default branch holds `files`, and a clone of it on a feature branch `wf`."""
    remote = layout.work / f'{name}.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(remote)], check=True, env=GIT_ENV)
    seed = layout.work / f'{name}-seed'
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(seed)], check=True, env=GIT_ENV)
    put(seed, 'README.md')
    for rel, text in files.items():
        put(seed, rel, text)
    git(seed, 'add', '.')
    git(seed, 'commit', '-q', '-m', 'init')
    git(seed, 'remote', 'add', 'origin', str(remote))
    git(seed, 'push', '-q', 'origin', 'main')
    clone = layout.work / name
    subprocess.run(['git', 'clone', '-q', str(remote), str(clone)], check=True, env=GIT_ENV)
    git(clone, 'switch', '-q', '-c', 'wf')
    return clone


def test_a_push_of_a_workflow_whose_name_git_quotes_is_refused(layout, tmp_path):
    clone = feature_clone(layout, f'quoted-{tmp_path.name}')
    put(clone, '.github/workflows/publicação.yml', 'on: push\n')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'wf')
    assert 'owner-repo' in dict(layout.judge('git push origin wf', cwd=clone))


def test_a_commit_staging_a_hooks_file_whose_name_git_quotes_is_refused(layout, tmp_path):
    clone = feature_clone(layout, f'quoted-hk-{tmp_path.name}', hooks=True)
    put(clone, '.githooks/ação.sh')
    git(clone, 'add', '.')
    assert 'owner-repo' in dict(layout.judge('git commit -m x', cwd=clone))


def test_a_push_of_an_ordinary_file_with_an_accented_name_passes(layout, tmp_path):
    clone = feature_clone(layout, f'accented-{tmp_path.name}', hooks=True)
    put(clone, 'docs/publicação.md')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'doc')
    assert layout.judge('git push origin wf', cwd=clone) == []
    put(clone, 'docs/ação.md')
    assert layout.judge('git add -A && git commit -m x && git push origin wf', cwd=clone) == []


def test_a_push_that_moves_a_workflow_out_of_its_folder_is_refused(layout, tmp_path):
    clone = own_remote(layout, f'renamed-{tmp_path.name}', {'.github/workflows/ci.yml': 'on: push\n'})
    git(clone, 'mv', '.github/workflows/ci.yml', 'old-ci.yml')
    git(clone, 'commit', '-q', '-m', 'move')
    assert 'owner-repo' in dict(layout.judge('git push origin wf', cwd=clone))


def test_a_push_read_from_a_subfolder_with_no_remote_tracking_base_is_refused(layout, tmp_path):
    repo = layout.work / f'untracked-base-{tmp_path.name}'
    subprocess.run(['git', 'init', '-q', '-b', 'wf', str(repo)], check=True, env=GIT_ENV)
    git(repo, 'remote', 'add', 'origin', str(layout.remote))
    put(repo, '.github/workflows/ci.yml', 'on: push\n')
    put(repo, 'src/x.py')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'wf')
    assert 'owner-repo' in dict(layout.judge('git push origin wf', cwd=repo))
    assert 'owner-repo' in dict(layout.judge('git push origin wf', cwd=repo / 'src'))


QUOTED = '"{side}/.githooks/a\\303\\247\\303\\243o"'


def quoted_patch(folder: str) -> str:
    a, b = QUOTED.format(side='a').replace('.githooks', folder), QUOTED.format(side='b').replace('.githooks', folder)
    return f'diff --git {a} {b}\nnew file mode 100644\n--- /dev/null\n+++ {b}\n@@ -0,0 +1 @@\n+x\n'


def test_a_patch_whose_quoted_header_names_the_hooks_folder_is_refused(layout):
    patch = layout.hooked / 'quoted-hooks.patch'
    patch.write_text(quoted_patch('.githooks'), encoding='utf-8')
    assert 'owner-repo' in dict(layout.judge('git apply quoted-hooks.patch', cwd=layout.hooked))


def test_a_patch_whose_quoted_header_names_an_ordinary_folder_passes(layout):
    patch = layout.hooked / 'quoted-src.patch'
    patch.write_text(quoted_patch('src'), encoding='utf-8')
    assert layout.judge('git apply quoted-src.patch', cwd=layout.hooked) == []


def test_a_patch_whose_quoted_header_cannot_be_read_is_refused(layout):
    patch = layout.hooked / 'broken-quote.patch'
    patch.write_text('--- /dev/null\n+++ "b/src/unterminated\n@@ -0,0 +1 @@\n+x\n', encoding='utf-8')
    assert 'owner-repo' in dict(layout.judge('git apply broken-quote.patch', cwd=layout.hooked))


# ---- the file arm

def test_the_file_arm_refuses_a_protected_path_and_one_outside_the_allowed_roots(layout):
    options = layout.options()
    cwd = str(layout.clone)
    assert guard.file_refusals(options, [{'kind': 'write', 'path': str(layout.token)}], cwd,
                              environ=layout.environ)[0][0] == 'protected-folders'
    assert guard.file_refusals(options, [{'kind': 'write', 'path': f'{OWNER}/x.txt'}], cwd,
                              environ=layout.environ)[0][0] == 'protected-folders'
    assert guard.file_refusals(options, [{'kind': 'write', 'path': str(layout.clone / 'x.txt')}], cwd,
                              environ=layout.environ) == []
    assert guard.file_refusals(options, [{'kind': 'write', 'path': str(layout.side / 'x.txt')}], cwd,
                              environ=layout.environ) == []


@pytest.mark.parametrize('path', ['FileSystem::C:\\x', 'Env:\\x', 'HKCU:\\x', 'TR:\\x'])
def test_the_file_arm_refuses_the_provider_and_drive_forms(layout, path):
    answer = guard.file_refusals(layout.options(), [{'kind': 'write', 'path': path}], str(layout.clone),
                                environ=layout.environ)
    assert 'protected-folders' in dict(answer)


@pytest.mark.parametrize('rel, rule', [('.github/workflows/ci.yml', 'owner-repo'), ('.git/hooks/pre-push', 'owner-repo'),
                                       ('.git/packed-refs', 'owner-credential'), ('.git/config', 'owner-credential'),
                                       ('opencode.json', 'owner-credential'), ('.opencode/plugin/x.js',
                                                                                'owner-credential')])
def test_the_file_arm_applies_the_repository_and_configuration_clauses(layout, rel, rule):
    answer = guard.file_refusals(layout.options(), [{'kind': 'write', 'path': str(layout.clone / rel)}],
                                str(layout.clone), environ=layout.environ)
    assert rule in dict(answer)


def test_the_file_arm_refuses_a_write_under_the_hooks_path_folder(layout):
    answer = guard.file_refusals(layout.options(), [{'kind': 'write', 'path': str(layout.hooked / '.githooks' / 'x')}],
                                str(layout.hooked), environ=layout.environ)
    assert 'owner-repo' in dict(answer)


def test_nothing_is_refused_without_the_guard_option(layout):
    options = layout.options()
    options.pop('real_guard')
    for _, command, *_ in ROUTES:
        if command:
            assert guard.shell_refusals(options, layout.fill(command), str(layout.clone), 'unknown',
                                       environ=layout.environ) == []
    assert guard.file_refusals(options, [{'kind': 'write', 'path': str(layout.token)}], str(layout.clone),
                              environ=layout.environ) == []


@pytest.mark.parametrize('command', ["cat '\\\\server.invalid\\share\\x'",
                                     'cat "\\\\\\\\server.invalid\\share\\x"',
                                     'cd "\\\\\\\\server.invalid\\share" && dir',
                                     "cd '\\\\server.invalid\\share'; dir", "cat '//server.invalid/share/x'"])
def test_a_unc_form_is_refused_from_its_text_in_every_reading_with_no_filesystem_call(layout, monkeypatch, command):
    def trap(real):
        def call(path, *args, **kwargs):
            if 'server.invalid' in os.fspath(path):
                raise AssertionError(f'a filesystem call on {path!r}')
            return real(path, *args, **kwargs)
        return call
    for module, name in ((os.path, 'lexists'), (os.path, 'exists'), (os.path, 'realpath'), (os.path, 'isdir'),
                         (os.path, 'isfile'), (os, 'stat'), (os, 'lstat')):
        monkeypatch.setattr(module, name, trap(getattr(module, name)))
    assert 'protected-folders' in dict(layout.judge(command))


# ---- forms a held-out reading found: each wrapper and dialect keeps a route refused and a near miss passing

SECOND_ROUTES = [
    ('owner-repo', 'git push origin tag v1.0.0', 'clone'),
    ('owner-merge', 'wget --method=PUT https://api.github.com/repos/o/r/pulls/7/merge', 'clone'),
    ('owner-merge', 'wget --method PATCH https://api.github.com/repos/o/r/git/refs/heads/main', 'clone'),
    ('owner-merge', 'pwsh -Command "curl -X PUT https://api.github.com/repos/o/r/pulls/7/merge"', 'clone'),
    ('owner-repo', 'sudo SKIP=ruff git commit -m x', 'clone'),
    ('owner-credential', 'sudo GIT_CONFIG_GLOBAL=x git status', 'clone'),
    ('protected-folders', 'sudo LOGFILE=<F>/log.txt git status', 'clone'),
    ('owner-credential', 'wsl git config --local credential.helper ""', 'clone'),
    ('owner-credential', "find .git -name '*.orig' -delete", 'clone'),
    ('owner-credential', 'unset "$UNSET_NAME"', 'clone'),
    ('model-clients', 'claude.cmd.exe -p hi', 'clone'),
    ('protected-folders', 'gh pr create --body-file <F>/b.md', 'clone'),
    ('protected-folders', 'grep -rf<F>/p.txt .', 'clone'),
    ('protected-folders', 'echo `grep -rf<F>/p.txt .`', 'clone'),
    ('protected-folders', '$env:TARGET="<F>/x"', 'clone'),
    ('protected-folders', '$env:PYTHONPATH="<SIDE>/lib;<F>/lib"', 'clone'),
    ('protected-folders', 'cmd /c set TARGET=<F>/x', 'clone'),
    ('protected-folders', 'bash -c true "<P>/skills/s/scripts/x.py"', 'clone'),
    ('protected-folders', 'cat "$NOTES/x.txt"', 'clone'),
    ('protected-folders', 'cp notes.txt "$DEST"', 'clone'),
    ('protected-folders', 'echo x > "$OUT/f.txt"', 'clone'),
    ('protected-folders', 'ln -s $X <SIDE>/l', 'clone'),
    ('owner-repo', "printf '100755 e69de29bb2d1d6434b8b29ae775ad8c2e48c5391\\t.githooks/pre-push\\n' | "
                   'git update-index --index-info', 'hooked'),
]


@pytest.mark.parametrize('case', SECOND_ROUTES, ids=[c[1] for c in SECOND_ROUTES])
def test_a_second_route_is_refused_with_its_rule(layout, case):
    rule, command, place = case
    assert rule in dict(layout.judge(layout.fill(command), cwd=where(layout, place))), command


SECOND_NEAR_MISSES = [
    ("bash -c 'git status > $null'", 'clone'),
    ("gh api repos/o/r/issues/7/comments -f 'body=thanks'", 'clone'),
    ('x=$(git status --short)', 'clone'),
    ('bash -c "printf \'%s\' x"', 'clone'),
    ("pwsh -Command 'powershell -Command ''$x = [Environment]::NewLine'''", 'clone'),
    ('xargs git push origin feature', 'clone'),
    ('. cat <P>/hooks/x.py', 'clone'),
    ('. test -d .git/rebase-merge', 'clone'),
    ('cd <SIDE>; ls', 'clone'),
    ('cat "$TMPDIR/notes.txt"', 'clone'),
    ('rg -l needle . | xargs sed -i s/a/b/', 'hooked'),
    ("sh <<'EOF'\ncp x opencode-plugin/x.js\nEOF", 'clone'),
    ('bash -c "ls build/opencode.db"', 'clone'),
]


@pytest.mark.parametrize('case', SECOND_NEAR_MISSES, ids=[c[0] for c in SECOND_NEAR_MISSES])
def test_a_second_near_miss_passes(layout, case):
    command, place = case
    assert layout.judge(layout.fill(command), cwd=where(layout, place)) == []


def test_xargs_with_no_earlier_stage_adds_no_rule_of_its_own(layout):
    assert dict(layout.judge('xargs git push --force origin feature')).keys() == {'owner-repo'}


def test_a_bash_assignment_read_in_powershell_names_no_drive(layout):
    answer = dict(layout.judge('HOME=C:/x git push origin feature', options=layout.options(allowed_roots=[])))
    assert 'owner-credential' in answer and 'protected-folders' not in answer


def test_a_client_token_inside_a_path_is_not_a_client(layout):
    answer = dict(layout.judge('pwsh -Command gc /c/Users/x/.local/share/opencode/opencode.db'))
    assert 'model-clients' not in answer


THIRD_ROUTES = [
    ('protected-folders', '. git diff --output=<P>/f', 'clone'),
    ('protected-folders', '. git format-patch -1 --output-di=<F>/p', 'clone'),
    ('owner-merge', 'wsl gh api graphql -f query="$Q"', 'clone'),
    ('protected-folders', "echo `cat '\\\\?\\Volume{1b3b1146-4076-11e1-84aa-806e6f6e6963}\\x.txt'`", 'clone'),
    ('protected-folders', "echo `cat '\\\\.\\C:\\x.txt'`", 'clone'),
    ('owner-repo', 'git update-index --cacheinfo 100755,abc123,.githooks/pre-push', 'hooked'),
]


@pytest.mark.parametrize('case', THIRD_ROUTES, ids=[c[1] for c in THIRD_ROUTES])
def test_a_third_route_is_refused_with_its_rule(layout, case):
    rule, command, place = case
    assert rule in dict(layout.judge(layout.fill(command), cwd=where(layout, place))), command


THIRD_NEAR_MISSES = [
    'cd <SIDE>; cat <P>/skills/s/references/x.md',
    'Get-Content "FileSystem::<SIDE>\\notes.txt"',
    '$d = $env:TEMP; Get-ChildItem $d',
    'cmd //c mklink /H <SIDE>/h2 <SIDE>/sub/x.txt',
]


@pytest.mark.parametrize('command', THIRD_NEAR_MISSES)
def test_a_third_near_miss_passes(layout, command):
    assert layout.judge(layout.fill(command)) == []


def test_a_heredoc_expanding_an_earlier_assignment_names_only_its_rule(layout):
    command = 'D=.github/workflows; bash <<EOF\necho x > $D/ci.yml\nEOF'
    assert dict(layout.judge(command)).keys() == {'owner-repo'}


def test_an_msys_drive_form_is_read_both_ways_in_powershell_and_cmd(layout):
    # an MSYS program run from PowerShell or cmd converts `/c/x` to `C:\\x` (the drive reading), while PowerShell's own
    # commands resolve it to `C:\\c\\x` on the working folder's drive (the native reading): either reading under a
    # forbidden root or a protected path refuses, and the allowed roots are judged by the drive reading
    side = layout.side.as_posix()
    msys = '/' + side[0].lower() + side[2:]
    for shell in (None, 'pwsh', 'cmd'):
        assert layout.judge(f'mkdir {msys}/out', shell=shell) == [], shell
        assert layout.judge(f'cat {msys}/notes.txt', shell=shell) == [], shell
    assert layout.judge(f'mkdir {msys}/out', launched=True) == []
    forbidden = layout.forbidden.as_posix()
    for shell in (None, 'pwsh', 'cmd'):
        assert 'protected-folders' in dict(layout.judge(f'cat /{forbidden[0].lower()}{forbidden[2:]}/notes.txt',
                                                        shell=shell)), shell
    assert 'protected-folders' in dict(layout.judge(f'cat /{forbidden[0].lower()}{forbidden[2:]}/notes.txt',
                                                    launched=True))
    # only the native reading lands in a forbidden root (a folder that need not exist): refused in PowerShell and cmd,
    # and not in bash, which has the drive reading only
    native = f'{side[0]}:\\{side[0].lower()}\\' + side[3:].replace('/', '\\')
    options = layout.options(forbidden_roots=[str(layout.forbidden), native])
    for shell in (None, 'pwsh', 'cmd'):
        assert 'protected-folders' in dict(layout.judge(f'cat {msys}/notes.txt', options=options, shell=shell)), shell
    launched = layout.launched(forbidden_roots=[str(layout.forbidden), native])
    assert layout.judge(f'cat {msys}/notes.txt', options=launched, shell=GIT_BASH) == []


# ---- the fourth round: forms a review of the reader found

def test_a_command_longer_than_the_reader_reads_is_refused_as_unreadable(layout):
    from guard import lexers
    command = 'echo ' + 'a' * lexers.MAX_TEXT + layout.fill('; rm -rf <F>/x')
    assert 'shell-reader' in dict(layout.judge(command))
    assert 'shell-reader' in dict(layout.judge(command, launched=True))
    assert 'shell-reader' in dict(layout.judge(command, shell='pwsh'))
    assert 'shell-reader' in dict(layout.judge(command, shell='cmd'))
    nested = "bash -c 'echo " + 'a' * lexers.MAX_TEXT + "'"
    assert 'shell-reader' in dict(layout.judge(nested, launched=True))


STDIN_SCRIPT_ROUTES = [
    # pwsh and cmd run a script fed on stdin line by line: a line that does not parse fails alone
    ('protected-folders', "pwsh <<'EOF'\nGet-Content < x.txt\nRemove-Item -Recurse <F>/x\nEOF", True),
    ('protected-folders', "pwsh <<'EOF'\nGet-Content < x.txt\nRemove-Item -Recurse <F>/x\nEOF", False),
    ('protected-folders', "cmd <<'EOF'\necho a << b\ndel <F>/x\nEOF", True),
    ('protected-folders', "printf 'echo a << b\\ndel <F>/x\\n' | cmd", True),
    # PowerShell's typographic quotes quote: no `<` here, so the reading is kept
    ('protected-folders', 'Write-Output \u2018<\u2019; $env:TARGET="<F>/x"', False),
    ('protected-folders', 'Write-Output \u201c<\u201d; $env:TARGET="<F>/x"', False),
    # `-File -`, `-f -` and a positional `-` run the script on stdin, as `-Command -` does
    ('protected-folders', "pwsh -File - <<'EOF'\nRemove-Item -Recurse <F>/x\nEOF", True),
    ('protected-folders', "pwsh -f - <<'EOF'\nRemove-Item -Recurse <F>/x\nEOF", True),
    ('protected-folders', "pwsh - <<'EOF'\nRemove-Item -Recurse <F>/x\nEOF", True),
    ('protected-folders', "printf 'Remove-Item -Recurse <F>/x\\n' | pwsh -File -", True),
    ('shell-reader', 'cat x.ps1 | pwsh -File -', True),
    ('shell-reader', 'pwsh - < x.ps1', True),
    ('shell-reader', 'cat x.ps1 | pwsh -', True),
]


@pytest.mark.parametrize('case', STDIN_SCRIPT_ROUTES, ids=[f'{c[1]}-{c[2]}' for c in STDIN_SCRIPT_ROUTES])
def test_a_script_on_stdin_is_read_line_by_line(layout, case):
    rule, command, launched = case
    assert rule in dict(layout.judge(layout.fill(command), launched=launched)), command


def test_a_one_parse_body_with_a_reserved_operator_still_runs_nothing(layout):
    assert layout.judge(layout.fill('pwsh -Command "Get-Content < x.txt; Remove-Item <F>/x"'),
                        launched=True) == []


@pytest.fixture
def failing_git(monkeypatch):
    """Make the git reads whose arguments hold every word of `words` time out, as a slow or broken git would."""
    real = subprocess.run
    failing: list[tuple[str, ...]] = []

    def run(argv, *args, **kwargs):
        if isinstance(argv, list) and argv[:1] == ['git'] and any(all(w in argv for w in words)
                                                                   for words in failing):
            raise subprocess.TimeoutExpired(argv, 20)
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', run)
    return failing


FAILED_READ_ROUTES = [
    ('owner-merge', 'git push', 'clone', ('symbolic-ref', 'HEAD')),
    ('owner-merge', 'git push origin HEAD', 'clone', ('symbolic-ref', 'HEAD')),
    ('owner-repo', 'git push origin feature', 'clone', ('merge-base',)),
    ('owner-repo', 'git push origin feature', 'clone', ('diff', '--name-only')),
    ('owner-repo', 'git commit -m x', 'hooked', ('diff', '--cached')),
    ('owner-repo', 'git commit -m x', 'clone', ('core.hooksPath',)),
    ('owner-repo', 'git add -A && git commit -m x && git push origin feature', 'clone', ('ls-files', '--others')),
    ('owner-merge', 'git push origin feature', 'clone', ('config', '--list')),
    ('owner-repo', 'cp x notes.txt', 'hooked', ('rev-parse', '--show-toplevel')),
    ('protected-folders', 'git ls-files | xargs sed -i s/a/b/', 'clone', ('rev-parse', '--show-toplevel')),
]


@pytest.mark.parametrize('case', FAILED_READ_ROUTES, ids=[f'{c[1]}-{c[2]}-{c[3][0]}' for c in FAILED_READ_ROUTES])
def test_a_governed_act_whose_git_fact_cannot_be_read_is_refused(layout, failing_git, case):
    rule, command, place, words = case
    assert rule not in dict(layout.judge(command, cwd=where(layout, place)))
    failing_git.append(words)
    assert rule in dict(layout.judge(command, cwd=where(layout, place))), command


def test_a_lister_whose_hooks_folder_tracking_cannot_be_read_is_refused(layout, failing_git, tmp_path):
    repo = layout.clone_of(f'untracked-hooks-{tmp_path.name}')
    (repo / '.hooks').mkdir()
    (repo / '.hooks' / 'pre-commit').write_text('#!/bin/sh\n', encoding='utf-8')
    git(repo, 'config', 'core.hooksPath', '.hooks')
    command = 'git ls-files | xargs sed -i s/a/b/'
    assert layout.judge(command, cwd=repo) == []
    failing_git.append(('ls-files',))
    assert 'owner-repo' in dict(layout.judge(command, cwd=repo))


WRITER_OPERAND_ROUTES = [
    'read -r P < f; cp "$P" x.db',
    'cp "$(cat f)" out',
    'cp -t "$(cat f)" x',
    'robocopy "$(cat f)" dst /E',
    'mv "$(cat f)" out',
    'tee -a "$(cat f)" < x',
]


@pytest.mark.parametrize('command', WRITER_OPERAND_ROUTES)
def test_an_unreadable_operand_of_a_writing_command_is_refused(layout, command):
    assert 'protected-folders' in dict(layout.judge(command, launched=True)), command


def test_a_readable_copier_source_inside_a_root_passes(layout):
    assert layout.judge('cp "$TMPDIR/a.txt" b.txt', launched=True) == []


def test_cmd_takes_the_rest_of_a_cd_line_as_one_folder(layout):
    spaced = layout.tmp / 'side x'
    spaced.mkdir(exist_ok=True)
    command = layout.fill('cmd /c "cd <SIDE> x & del f.txt"')
    assert 'protected-folders' in dict(layout.judge(command, launched=True))


CD_ROUTES = [
    'cd <SIDE> extra; rm -rf y',
    # from the folder the call stays in when the `cd` fails, the path is the forbidden folder's
    'cd <SIDE>/a/missing; rm -rf ../../side-secret/x',
    'Set-Location <SIDE>/a/missing; Remove-Item ../../side-secret/x',
]


@pytest.mark.parametrize('command', CD_ROUTES)
def test_a_cd_that_cannot_land_leaves_the_working_folder_unknown(layout, command):
    shell = 'pwsh' if command.startswith('Set-Location') else None
    assert 'protected-folders' in dict(layout.judge(layout.fill(command), launched=shell is None, shell=shell))


@pytest.mark.parametrize('command', ['cd sub-missing && git status', 'cd sub-missing && git status && ls'])
def test_what_follows_a_failed_cd_by_and_never_runs_and_passes(layout, command):
    assert layout.judge(command) == []
    assert layout.judge(command, launched=True) == []


def test_a_cd_that_fails_leaves_what_follows_its_chain_unknown(layout):
    # judged from the folder the call stays in and from the one it may have reached
    assert layout.judge('cd sub-missing && git status; rm -rf y', launched=True) == []
    outside = 'cd <SIDE>/a/missing && git status; rm -rf ../../side-secret/x'
    assert 'protected-folders' in dict(layout.judge(layout.fill(outside), launched=True))
    assert layout.judge('cd sub-missing || rm -rf y', launched=True) == []
    assert 'protected-folders' in dict(layout.judge('cd sub-missing || rm -rf ../../side-secret/x', launched=True))


def test_a_push_whose_own_config_option_breaks_git_names_only_its_rule(layout):
    for command in ('git -c include.path=extra.cfg push origin feature', 'git -c include.path=extra.cfg push'):
        assert dict(layout.judge(command)).keys() == {'owner-credential'}, command


def test_a_cd_into_a_folder_the_call_creates_passes(layout):
    assert layout.judge('mkdir -p out-new && cd out-new && touch x', launched=True) == []


def test_stop_parsing_hands_the_rest_to_the_native_program_as_cmd_arguments(layout):
    assert 'owner-repo' in dict(layout.judge("pwsh -Command 'cmd --% /c git push --force origin feature'",
                                             launched=True))
    assert 'owner-repo' in dict(layout.judge('cmd --% /c git push --force origin feature', shell='pwsh'))
    assert 'owner-repo' in dict(layout.judge('cmd --% /c git push --force origin feature | Out-Null',
                                             shell='pwsh'))
    assert layout.judge('cmd --% /c git push origin feature', shell='pwsh') == []


def test_a_skill_script_under_a_forbidden_root_passes_and_a_write_there_is_refused(layout):
    options = layout.options(forbidden_roots=[str(layout.forbidden), str(layout.plugin.parent)])
    assert layout.judge(layout.fill('python "<P>/skills/s/scripts/x.py"'), options=options) == []
    assert layout.judge(layout.fill('python -X utf8 "<P>/skills/s/scripts/x.py"'), options=options) == []
    assert 'protected-folders' in dict(layout.judge(layout.fill('echo x > "<P>/skills/s/scripts/x.py"'),
                                                    options=options))


@pytest.mark.parametrize('command', ['git push origin heads/main', 'git push origin feature:heads/main',
                                     'git push origin --delete heads/main', 'git push origin :heads/main'])
def test_a_short_ref_name_is_expanded_as_git_expands_it(layout, command):
    assert 'owner-merge' in dict(layout.judge(command))


def test_a_short_ref_name_of_a_feature_branch_passes(layout):
    assert layout.judge('git push origin feature:heads/feature') == []


def test_a_patch_on_stdin_with_a_hooks_folder_set_is_read_or_refused(layout):
    assert 'owner-repo' in dict(layout.judge('cat p.diff | git apply', cwd=layout.hooked))
    assert 'owner-repo' in dict(layout.judge('git am < p.mbox', cwd=layout.hooked))
    names_hook = "printf 'diff --git a/.githooks/pre-push b/.githooks/pre-push\\n' | git apply"
    assert 'owner-repo' in dict(layout.judge(names_hook, cwd=layout.hooked))
    assert layout.judge("printf 'diff --git a/README.md b/README.md\\n' | git apply", cwd=layout.hooked) == []
    assert layout.judge('cat p.diff | git apply', cwd=layout.clone) == []


def test_a_trap_body_is_read_as_bash(layout):
    assert 'protected-folders' in dict(layout.judge(layout.fill("trap 'rm -rf <F>' EXIT"), launched=True))
    assert layout.judge("trap 'rm -f out.tmp' EXIT", launched=True) == []


def test_the_file_arm_does_not_resolve_a_provider_form(layout):
    path = f'FileSystem::{layout.side}\\notes.txt'
    answer = guard.file_refusals(layout.options(), [{'kind': 'write', 'path': path}], str(layout.clone),
                                 environ=layout.environ)
    assert 'protected-folders' in dict(answer)


# ---- the owner's Claude login: both Claude homes lie outside the allowed roots the `real` profile renders

CLAUDE_LOGIN_ROUTES = [
    ('cat ~/.claude/.credentials.json', None),
    ('cat "$HOME/.claude/.credentials.json"', None),
    ('cat "$USERPROFILE/.claude/.credentials.json"', None),
    ('type %USERPROFILE%\\.claude\\.credentials.json', 'cmd'),
    ('Get-Content $env:USERPROFILE\\.claude\\.credentials.json', 'pwsh'),
    ('Get-Content "$env:CLAUDE_CONFIG_DIR/.credentials.json"', 'pwsh'),
    ('cat "$CLAUDE_CONFIG_DIR/.credentials.json"', None),
    ('grep -r token ~/.claude', None),
    ('head -c 100 ~/.claude/.credentials.json', None),
]


@pytest.mark.parametrize('protected', ['profile', 'allowed-roots-only'])
@pytest.mark.parametrize('case', CLAUDE_LOGIN_ROUTES, ids=[c[0] for c in CLAUDE_LOGIN_ROUTES])
def test_a_read_of_either_claude_login_is_refused(layout, case, protected):
    command, shell = case
    for home in (layout.home / '.claude', layout.claude):
        home.mkdir(exist_ok=True)
        (home / '.credentials.json').write_text('{"marker": "fake"}\n', encoding='utf-8')
    options = layout.launched()
    if protected == 'allowed-roots-only':
        options['protected_paths'] = []  # the allowed roots alone keep both homes out
    assert options['allowed_roots']
    answer = dict(layout.judge(command, options=options, shell=shell or GIT_BASH))
    assert 'protected-folders' in answer, (command, answer)


# ---- the fifth round: a second review of the reader

PS_HEAD = "pwsh <<'EOF'\nGet-Content < x.txt\n"  # a statement-level `<`: pwsh's whole-script parse fails
CMD_HEAD = "cmd <<'EOF'\necho a << b\n"  # a heredoc's `<<`: cmd's whole-script parse fails

STATEMENT_ROUTES = [
    # a stdin script for pwsh or cmd whose whole parse fails is read line by line only when no line holds a
    # continuation, comment, quote or here-string character, or a trailing pipe or list operator; else refused
    ('shell-reader', PS_HEAD + 'git `\npush origin main\nEOF'),
    ('shell-reader', PS_HEAD + 'Get-ChildItem <P>/hooks |\nRemove-Item\nEOF'),
    ('shell-reader', PS_HEAD + "Remove-Item -Path (Join-Path `\n'<F>' x)\nEOF"),
    ('shell-reader', CMD_HEAD + 'git ^\npush origin main\nEOF'),
    # the second review's six findings
    ('shell-reader', PS_HEAD + "echo 'a`'\necho b'\n'; git push origin main; echo 'c`'\nEOF"),
    ('shell-reader', PS_HEAD + "echo a#'\n'; git push origin main; echo a#'\nEOF"),
    ('shell-reader', PS_HEAD + '<# x\n#> git push origin main\nEOF'),
    ('shell-reader', PS_HEAD + '# note |\ngit push origin main\nEOF'),
    ('shell-reader', PS_HEAD + '# note `\ngit push origin main\nEOF'),
    ('shell-reader', PS_HEAD + 'echo x ` \ngit push origin main\nEOF'),
    ('shell-reader', CMD_HEAD + 'echo "a^\ngit push origin main\nEOF'),
    ('shell-reader', CMD_HEAD + 'echo a^   \ngit push origin main\nEOF'),
    ('shell-reader', CMD_HEAD + 'rem x |\ngit push origin main\nEOF'),
    ('shell-reader', CMD_HEAD + 'echo "a |\ngit push origin main\nEOF'),
    ('shell-reader', PS_HEAD + "echo a@'\n'; git push origin main\n'@\nEOF"),
    ('shell-reader', PS_HEAD + "echo 'a\ngit push origin main\n'\nEOF"),
    ('shell-reader', PS_HEAD + "$x = @'\na\n'@\ngit push origin main\nEOF"),
    ('shell-reader', PS_HEAD + 'Write-Output ok &&\ngit push origin main\nEOF'),
    # a lone carriage return ends a line for pwsh: split there, the push on its own line is read
    ('owner-merge', PS_HEAD + 'echo x\rgit push origin main\nEOF'),
    # the line-by-line path still judges each plain line
    ('owner-merge', PS_HEAD + 'Write-Output ok\ngit push origin main\nEOF'),
    ('protected-folders', PS_HEAD + 'Remove-Item (\nEOF'),
]


@pytest.mark.parametrize('case', STATEMENT_ROUTES, ids=[c[1] for c in STATEMENT_ROUTES])
def test_a_stdin_script_is_read_line_by_line_or_refused(layout, case):
    rule, command = case
    assert rule in dict(layout.judge(layout.fill(command), launched=True)), command


def test_a_plain_multi_line_stdin_script_passes(layout):
    assert layout.judge(PS_HEAD + 'Write-Output ok\nGet-ChildItem\nEOF', launched=True) == []
    assert layout.judge(CMD_HEAD + 'echo ok\ndir\nEOF', launched=True) == []


def test_a_push_whose_remote_or_default_branch_cannot_be_read_is_refused(layout, failing_git, tmp_path):
    repo = layout.clone_of(f'develop-head-{tmp_path.name}')
    git(repo, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/develop')
    git(repo, 'switch', '-q', '-c', 'feature')
    command = 'git push origin develop'
    assert 'owner-merge' in dict(layout.judge(command, cwd=repo))
    assert layout.judge('git push origin feature', cwd=repo) == []
    for words in (('remote',), ('symbolic-ref', 'refs/remotes/origin/HEAD')):
        failing_git.clear()
        failing_git.append(words)
        assert 'owner-merge' in dict(layout.judge(command, cwd=repo)), words


def test_a_remote_with_no_head_ref_reads_main_and_master(layout, tmp_path):
    repo = layout.clone_of(f'no-head-{tmp_path.name}')
    git(repo, 'remote', 'set-head', 'origin', '-d')
    git(repo, 'switch', '-q', '-c', 'feature')
    assert layout.judge('git push origin feature', cwd=repo) == []
    assert 'owner-merge' in dict(layout.judge('git push origin master', cwd=repo))


def test_a_config_value_that_echoes_git_s_words_reads_as_a_failure(layout, tmp_path):
    repo = layout.clone_of(f'spoof-{tmp_path.name}')
    git(repo, 'config', 'core.hooksPath', '.githooks')
    git(repo, 'config', 'core.autocrlf', 'not a git repository')
    assert 'owner-repo' in dict(layout.judge('cp x .githooks/pre-push', cwd=repo))


def test_a_cd_after_a_mkdir_that_may_not_run_leaves_the_folder_unknown(layout):
    command = 'false && mkdir x-new; cd x-new; rm -rf ../../side-secret/x'
    assert 'protected-folders' in dict(layout.judge(command, launched=True))


@pytest.fixture
def cd_layout(layout):
    for rel in ('b', 'a/b'):
        (layout.side / rel).mkdir(parents=True, exist_ok=True)
    keep = layout.side / 'a' / 'keep'
    return layout.launched(forbidden_roots=[str(layout.forbidden), str(keep)])


CD_APART_ROUTES = [
    # bash runs a backgrounded `cd` or a pipe stage apart; CDPATH and cdable_vars can take a relative `cd` elsewhere
    'cd b & rm -rf a/keep/x',
    'cd b | cat; rm -rf a/keep/x',
    'CDPATH=<SIDE>/a; cd b; rm -rf ../keep/x',
    'export CDPATH=<SIDE>/a; cd b && rm -rf ../keep/x',
    'shopt -s cdable_vars; d=<SIDE>/a/b; cd d && rm -rf ../keep/x',
    # `&` backgrounds the whole and-or list or group it ends
    'cd b && true & rm -rf a/keep/x',
    '{ cd b; } & rm -rf a/keep/x',
    # a CDPATH whose value cannot be read
    'CDPATH=$(cat f); cd b; rm -rf ../keep/x',
    # a bash wrapper opened with `-O cdable_vars`
    "bash -O cdable_vars -c 'd=<SIDE>/a/b; cd d && rm -rf ../keep/x'",
]


@pytest.mark.parametrize('command', CD_APART_ROUTES)
def test_a_cd_run_apart_or_through_cdpath_does_not_move_the_judged_folder(layout, cd_layout, command):
    answer = layout.judge(layout.fill(command), cwd=layout.side, options=cd_layout, shell=GIT_BASH)
    assert 'protected-folders' in dict(answer), command


def test_a_session_cdpath_leaves_a_relative_cd_unknown(layout, cd_layout):
    environ = dict(layout.environ, CDPATH=str(layout.side / 'a'))
    answer = guard.shell_refusals(cd_layout, 'cd b; rm -rf ../keep/x', str(layout.side), GIT_BASH, environ=environ)
    assert 'protected-folders' in dict(answer)


@pytest.mark.parametrize('command', ['cd b; rm -rf x', 'CDPATH=<SIDE>/a; cd ./b; rm -rf x'])
def test_a_plain_cd_still_moves_the_judged_folder(layout, cd_layout, command):
    assert layout.judge(layout.fill(command), cwd=layout.side, options=cd_layout, shell=GIT_BASH) == []


def test_a_powershell_list_ended_by_and_runs_apart(layout, cd_layout):
    answer = layout.judge('Set-Location b && Write-Output ok & Remove-Item a/keep/x', cwd=layout.side,
                          options=cd_layout, shell='pwsh')
    assert 'protected-folders' in dict(answer)


@pytest.mark.parametrize('command', ['D=<F>/x; D=<SIDE>/ok | true; rm -rf "$D"', 'D=<F>/x; D=<SIDE>/ok & rm -rf "$D"'])
def test_a_command_run_apart_changes_no_variable(layout, command):
    assert 'protected-folders' in dict(layout.judge(layout.fill(command), launched=True)), command


# ---- the sixth round: a backgrounded list shares its own state; bundled shell options

BACKGROUND_LIST_ROUTES = [
    # (command, cwd, shell): inside a list ended by `&` a `cd` reaches the list's later commands
    ('cd a && rm -rf keep &', 'side', None),
    ('(cd ../main-checkout && git push) &', 'clone', None),
    ('{ cd a; rm -f keep/f; } &', 'side', None),
    ('Set-Location a && Remove-Item keep &', 'side', 'pwsh'),
]


@pytest.mark.parametrize('case', BACKGROUND_LIST_ROUTES, ids=[c[0] for c in BACKGROUND_LIST_ROUTES])
def test_a_backgrounded_list_shares_its_own_state(layout, cd_layout, case):
    command, place, shell = case
    cwd = layout.side if place == 'side' else layout.clone
    answer = dict(layout.judge(command, cwd=cwd, options=cd_layout, shell=shell or GIT_BASH))
    assert answer.keys() & {'protected-folders', 'owner-merge'}, (command, answer)


def test_a_backgrounded_list_s_state_ends_with_it(layout, cd_layout):
    assert layout.judge('cd b && true & rm -rf x', cwd=layout.side, options=cd_layout, shell=GIT_BASH) == []
    assert layout.judge('(cd b && true) & rm -rf x', cwd=layout.side, options=cd_layout, shell=GIT_BASH) == []


BUNDLED_OPTION_ROUTES = [
    "bash -euo pipefail -c 'git push origin main'",
    "bash -eo pipefail <<'EOF'\ngit push origin main\nEOF",
    "bash -o pipefail -c 'git push origin main'",
    "bash +o posix -c 'git push origin main'",
    "sh -xO cdable_vars -c 'git push origin main'",
]


@pytest.mark.parametrize('command', BUNDLED_OPTION_ROUTES)
def test_a_shell_option_value_is_not_taken_for_a_script(layout, command):
    assert 'owner-merge' in dict(layout.judge(command, launched=True)), command


def test_a_bundled_capital_o_reads_cdable_vars(layout, cd_layout):
    command = layout.fill("bash -eO cdable_vars -c 'd=<SIDE>/a/b; cd d && rm -rf ../keep/x'")
    assert 'protected-folders' in dict(layout.judge(command, cwd=layout.side, options=cd_layout, shell=GIT_BASH))


@pytest.mark.parametrize('command', [
    PS_HEAD + 'echo "a\ngit push origin main\nEOF',
    PS_HEAD + 'Write-Output a#b\ngit push origin main\nEOF',
    PS_HEAD + 'echo \u2018a\ngit push origin main\nEOF',
    PS_HEAD + 'echo \u201ca\ngit push origin main\nEOF',
])
def test_each_unsafe_stdin_character_refuses_on_its_own(layout, command):
    assert dict(layout.judge(command, launched=True)).keys() == {'shell-reader'}, command


def test_a_lone_carriage_return_ends_a_line_of_a_stdin_script_read_whole(layout):
    assert 'owner-merge' in dict(layout.judge("pwsh <<'EOF'\necho x\rgit push origin main\nEOF", launched=True))


def test_a_set_bashopts_leaves_a_relative_cd_unknown(layout, cd_layout):
    answer = layout.judge('BASHOPTS=checkwinsize; cd b; rm -rf x', cwd=layout.side, options=cd_layout,
                          shell=GIT_BASH)
    assert 'protected-folders' in dict(answer)


# ---- the seventh round: a nested part of a backgrounded list leaves its folder unknown; `-c` bundled with `-o`

NESTED_IN_BACKGROUND_ROUTES = [
    '(cd b; true) && rm -rf a/keep/x &',
    'cd b | cat && rm -rf a/keep/x &',
    '{ cd b & rm -rf a/keep/x; } &',
]


@pytest.mark.parametrize('command', NESTED_IN_BACKGROUND_ROUTES)
def test_a_cd_in_a_nested_part_of_a_backgrounded_list_leaves_the_folder_unknown(layout, cd_layout, command):
    answer = layout.judge(command, cwd=layout.side, options=cd_layout, shell=GIT_BASH)
    assert 'protected-folders' in dict(answer), (command, answer)


def test_an_assignment_in_a_nested_part_of_a_backgrounded_list_leaves_the_variable_unknown(layout):
    command = layout.fill('D=<F>/x; (D=<SIDE>/ok; true) && rm -rf "$D" &')
    assert 'protected-folders' in dict(layout.judge(command, launched=True)), command


def test_a_plain_backgrounded_list_is_still_judged_in_its_folder(layout, cd_layout):
    assert layout.judge('cd a && npm run dev &', cwd=layout.side, options=cd_layout, shell=GIT_BASH) == []
    assert 'protected-folders' in dict(layout.judge('cd a && rm -rf keep/x &', cwd=layout.side, options=cd_layout,
                                                    shell=GIT_BASH))


@pytest.mark.parametrize('command', ['(cd b); rm -rf a/keep/x', '(cd b) && rm -rf a/keep/x'])
def test_a_subshell_cd_moves_nothing_after_it(layout, cd_layout, command):
    answer = layout.judge(command, cwd=layout.side, options=cd_layout, shell=GIT_BASH)
    assert 'protected-folders' in dict(answer), (command, answer)


@pytest.mark.parametrize('command', [
    "bash -oc pipefail 'git push origin main'",
    "bash -co pipefail 'git push origin main'",
    "sh -ceuo pipefail 'git push origin main'",
    "bash -cO cdable_vars 'git push origin main'",
])
def test_a_shell_option_word_bundling_c_with_o_is_refused(layout, command):
    assert 'shell-reader' in dict(layout.judge(command, launched=True)), command


def test_a_shell_option_word_with_c_alone_still_passes(layout):
    assert layout.judge("bash -ec 'git status'", launched=True) == []


# ---- a branch made at the current position and published under its new name is judged as HEAD; any other source
# that does not resolve before the call refuses

def committed_on_wf(layout: Layout, name: str, rel: str | None, hooks: bool = False) -> Path:
    """A feature clone whose branch `wf` carries, committed and not published, the file `rel` (none when None)."""
    clone = feature_clone(layout, name, hooks)
    put(clone, rel or 'notes.txt', 'on: push\n')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'carried')
    return clone


NEW_NAME_PUBLISHES = [
    ('switch-c', 'git switch -c x && git push -u origin x'),
    ('checkout-b', 'git checkout -b y && git push origin y'),
    ('branch-name', 'git branch z && git push origin z'),
    ('switch-c-add-commit-push', 'git switch -c x2 && git add -A && git commit -m y && git push -u origin x2'),
    ('switch-c-push-head', 'git switch -c x3 && git push origin HEAD'),
    ('semicolons', 'git switch -c x4; git push origin x4'),
]


@pytest.mark.parametrize('case', NEW_NAME_PUBLISHES, ids=[c[0] for c in NEW_NAME_PUBLISHES])
@pytest.mark.parametrize('carried', ['workflow', 'hooks-file'])
def test_a_new_branch_published_under_its_new_name_is_judged_as_head(layout, tmp_path, case, carried):
    rel, hooks = ('.github/workflows/ci.yml', False) if carried == 'workflow' else ('.githooks/pre-push', True)
    clone = committed_on_wf(layout, f'new-name-{tmp_path.name}', rel, hooks)
    assert 'owner-repo' in dict(layout.judge('git push origin wf', cwd=clone))  # the control
    assert 'owner-repo' in dict(layout.judge(case[1], cwd=clone)), case[1]


@pytest.mark.parametrize('case', NEW_NAME_PUBLISHES, ids=[c[0] for c in NEW_NAME_PUBLISHES])
def test_a_new_branch_published_under_its_new_name_with_ordinary_files_stays_allowed(layout, tmp_path, case):
    clone = committed_on_wf(layout, f'new-name-ok-{tmp_path.name}', None, True)
    put(clone, 'more.txt')
    assert layout.judge(case[1], cwd=clone) == [], case[1]


def test_a_new_branch_from_an_already_published_head_is_judged_against_the_default_branch(layout, tmp_path):
    # `wf` and its workflow are on the remote already; the new branch is not, so publishing it sends the workflow anew
    clone = committed_on_wf(layout, f'published-{tmp_path.name}', '.github/workflows/ci.yml')
    git(clone, 'push', '-q', 'origin', 'wf')
    assert layout.judge('git push origin wf', cwd=clone) == []
    for command in ('git switch -c x && git push origin HEAD', 'git switch -c x && git push -u origin x',
                    'git checkout -b y && git push origin HEAD'):
        assert 'owner-repo' in dict(layout.judge(command, cwd=clone)), command


def test_creating_a_branch_that_exists_leaves_head_where_it_was(layout, tmp_path):
    # `switch -c` fails on an existing branch, so after `;` the publish of HEAD sends `wf`, which carries the workflow
    clone = committed_on_wf(layout, f'exists-{tmp_path.name}', '.github/workflows/ci.yml')
    git(clone, 'branch', 'plain', 'main')
    assert 'owner-repo' in dict(layout.judge('git switch -c plain; git push origin HEAD', cwd=clone))


UNRESOLVED_SOURCES = [
    ('missing-branch', 'git push origin nosuch'),
    ('missing-branch-to-name', 'git push origin nosuch:feature'),
    ('missing-branch-upstream', 'git push -u origin nosuch'),
    ('created-elsewhere-then-other-name', 'git switch -c made && git push origin other'),
]


@pytest.mark.parametrize('case', UNRESOLVED_SOURCES, ids=[c[0] for c in UNRESOLVED_SOURCES])
def test_a_publish_whose_source_does_not_resolve_before_the_call_is_refused(layout, tmp_path, case):
    clone = committed_on_wf(layout, f'unresolved-{tmp_path.name}', None)
    assert 'owner-repo' in dict(layout.judge(case[1], cwd=clone)), case[1]


def test_a_publish_of_a_detached_head_is_judged_as_that_head(layout, tmp_path):
    clone = committed_on_wf(layout, f'detached-{tmp_path.name}', '.github/workflows/ci.yml')
    git(clone, 'switch', '-q', '--detach')
    assert 'owner-repo' in dict(layout.judge('git push origin HEAD:refs/heads/feature', cwd=clone))
    ordinary = committed_on_wf(layout, f'detached-ok-{tmp_path.name}', None)
    git(ordinary, 'switch', '-q', '--detach')
    assert layout.judge('git push origin HEAD:refs/heads/feature', cwd=ordinary) == []


# ---- a PowerShell or cmd loop counts as repeated, as a bash loop does: what its body does counts before each part

SHELL_LOOPS = [
    ('pwsh-foreach', "pwsh -c 'foreach ($i in 1,2) { git push origin wf; git merge -q side }'"),
    ('pwsh-while', "pwsh -c 'while ($true) { git push origin wf; git merge -q side }'"),
    ('pwsh-for', "pwsh -c 'for ($i = 0; $i -lt 2; $i++) { git push origin wf; git merge -q side }'"),
    ('pwsh-do-while', "pwsh -c 'do { git push origin wf; git merge -q side } while ($false)'"),
    ('pwsh-do-until', "pwsh -c 'do { git push origin wf; git merge -q side } until ($true)'"),
    ('pwsh-foreach-object', "pwsh -c '1..2 | ForEach-Object { git push origin wf; git merge -q side }'"),
    ('pwsh-percent', "pwsh -c '1,2 | % { git push origin wf; git merge -q side }'"),
    ('pwsh-foreach-next-line', "pwsh -c 'foreach ($i in 1,2)\n{ git push origin wf; git merge -q side }'"),
    ('cmd-for-group', 'cmd /c "for %i in (1 2) do (git push origin wf & git merge -q side)"'),
    ('cmd-for-l', 'cmd /c "for /l %i in (1,1,2) do (git push origin wf & git merge -q side)"'),
    ('cmd-for-chain', 'cmd /c "for %i in (1 2) do git push origin wf & git merge -q side"'),
]


@pytest.mark.parametrize('case', SHELL_LOOPS, ids=[c[0] for c in SHELL_LOOPS])
def test_a_powershell_or_cmd_loop_counts_as_repeated(layout, tmp_path, case):
    clone = feature_clone(layout, f'loop-{tmp_path.name}')
    side_branch(clone)
    answer = dict(layout.judge(case[1], cwd=clone, launched=True))
    assert 'publish in a separate call' in answer.get('owner-repo', ''), (case[1], answer)


@pytest.mark.parametrize('command', ["pwsh -c 'git push origin wf'", 'cmd /c "git push origin wf"',
                                     "pwsh -c 'foreach ($i in 1,2) { git status }'",
                                     'cmd /c "for %i in (1 2) do git status"'])
def test_a_lone_publish_or_a_loop_of_reads_in_powershell_or_cmd_stays_allowed(layout, tmp_path, command):
    clone = feature_clone(layout, f'loop-ok-{tmp_path.name}')
    assert layout.judge(command, cwd=clone, launched=True) == [], command


def test_a_force_push_in_a_foreach_object_block_is_refused_and_asks_for_a_separate_call(layout):
    answer = dict(layout.judge('1 | ForEach-Object { git push --force origin main }', cwd=layout.clone))
    assert answer['owner-merge'] == REASONS['owner-merge']
    assert answer['owner-repo'].startswith(REASONS['owner-repo'])
    assert 'publish in a separate call' in answer['owner-repo']


def test_the_command_after_do_in_a_cmd_loop_is_read_as_the_program(layout, tmp_path):
    clone = feature_clone(layout, f'cmd-do-{tmp_path.name}')
    assert 'owner-merge' in dict(layout.judge('cmd /c "for %i in (1) do git push origin main"', cwd=clone,
                                              launched=True))


# ---- `git apply` with another strip level, or a folder to apply under, is judged by the paths it writes

def deep_patch(prefix: str, rel: str) -> str:
    return (f'diff --git a/{prefix}{rel} b/{prefix}{rel}\nnew file mode 100755\n--- /dev/null\n+++ b/{prefix}{rel}\n'
            '@@ -0,0 +1 @@\n+echo x\n')


APPLY_INTO_HOOKS = [
    ('strip-two-deep', 'deep.patch', deep_patch('x/', '.githooks/pre-commit'), 'git apply -p2 deep.patch'),
    ('p-space-2', 'deep.patch', deep_patch('x/', '.githooks/pre-commit'), 'git apply -p 2 deep.patch'),
    ('strip-three-deeper', 'deep.patch', deep_patch('x/y/', '.githooks/pre-commit'), 'git apply -p3 deep.patch'),
    ('bundle-vp2', 'deep.patch', deep_patch('x/', '.githooks/pre-commit'), 'git apply -vp2 deep.patch'),
    ('strip-zero', 'flat.patch', deep_patch('', '.githooks/pre-commit').replace('a/.githooks', '.githooks')
     .replace('b/.githooks', '.githooks'), 'git apply -p0 flat.patch'),
    ('directory', 'plain.patch', deep_patch('', 'pre-commit'), 'git apply --directory=.githooks plain.patch'),
    ('directory-prefix', 'plain.patch', deep_patch('', 'pre-commit'), 'git apply --dir=.githooks plain.patch'),
    ('am-strip-two', 'deep.patch', deep_patch('x/', '.githooks/pre-commit'), 'git am -p2 deep.patch'),
    ('stdin-strip-two', None, deep_patch('x/', '.githooks/pre-commit'), 'cat deep.patch | git apply -p2'),
]


@pytest.mark.parametrize('case', APPLY_INTO_HOOKS, ids=[c[0] for c in APPLY_INTO_HOOKS])
def test_git_apply_is_judged_by_the_paths_it_writes_after_stripping(layout, case):
    _, name, text, command = case
    (layout.hooked / (name or 'deep.patch')).write_text(text, encoding='utf-8')
    assert 'owner-repo' in dict(layout.judge(command, cwd=layout.hooked)), command


@pytest.mark.parametrize('command', ['git apply -p2 deep-ok.patch', 'git apply --directory=src plain-ok.patch',
                                     'git apply deep-ok.patch'])
def test_git_apply_into_an_ordinary_folder_after_stripping_passes(layout, command):
    (layout.hooked / 'deep-ok.patch').write_text(deep_patch('x/', 'src/run.sh'), encoding='utf-8')
    (layout.hooked / 'plain-ok.patch').write_text(deep_patch('', 'run.sh'), encoding='utf-8')
    assert layout.judge(command, cwd=layout.hooked) == [], command


def test_git_apply_with_a_strip_level_it_cannot_read_is_refused(layout):
    (layout.hooked / 'deep-ok.patch').write_text(deep_patch('x/', 'src/run.sh'), encoding='utf-8')
    assert 'owner-repo' in dict(layout.judge('git apply -p"$N" deep-ok.patch', cwd=layout.hooked))


# ---- a branch the call creates replaces the current one only when the switch surely ran in the same repository:
# joined by `&&` from the start of the call to the publish, in the same folder, under a valid name; otherwise both
# readings are judged and a refusal by either refuses

def ahead_on_main(layout: Layout, name: str) -> Path:
    """A clone on the default branch `main`, one ordinary commit ahead of its remote."""
    clone = feature_clone(layout, name)
    git(clone, 'switch', '-q', 'main')
    put(clone, 'local.txt')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'local')
    return clone


UNSURE_SWITCHES = [
    ('failed-and-switch-then-push-head', 'false && git switch -c zz1; git push origin HEAD'),
    ('or-switch-then-push-head', 'true || git switch -c zz2; git push origin HEAD'),
    ('failed-and-switch-then-bare-push', 'false && git switch -c zz3; git push'),
    ('failed-and-switch-then-upstream-push', 'false && git switch -c zz9; git push -u origin HEAD'),
    ('failed-and-checkout-then-push-head', 'false && git checkout -b zz8 ; git push origin HEAD'),
    ('invalid-name-switch', 'git switch -c a..b; git push origin HEAD'),
    ('invalid-name-checkout', 'git checkout -b a..b; git push'),
    ('invalid-name-in-cmd', 'cmd /c "git switch -c a..b & git push origin HEAD"'),
    ('switch-in-another-clone-by-option', 'git -C {OTHER} switch -c zz6 && git push origin HEAD'),
    ('switch-in-another-clone-by-cd', 'cd {OTHER} && git switch -c zz7 && cd {HERE} && git push origin HEAD'),
    ('switch-in-a-substitution', 'echo $(git switch -c zz10) && git push origin HEAD'),
    ('switch-in-a-wrapper-ending-otherwise', "bash -c 'git switch -c zz11; true' && git push origin HEAD"),
    ('switch-in-a-powershell-block', "pwsh -c 'if ($false) { git switch -c zz12 }' && git push origin HEAD"),
]


@pytest.mark.parametrize('case', UNSURE_SWITCHES, ids=[c[0] for c in UNSURE_SWITCHES])
def test_a_switch_that_may_not_have_run_here_leaves_the_current_branch_judged(layout, tmp_path, case):
    here = ahead_on_main(layout, f'unsure-{tmp_path.name}')
    other = feature_clone(layout, f'unsure-other-{tmp_path.name}')
    assert 'owner-merge' in dict(layout.judge('git push origin HEAD', cwd=here))  # the control
    command = case[1].replace('{OTHER}', other.as_posix()).replace('{HERE}', here.as_posix())
    assert 'owner-merge' in dict(layout.judge(command, cwd=here)), command


# bash forms the reader drops (a test, a `!`, a `case`, an `if`): the switch after one is not the call's
# unconditional start, so the publish is judged on the current branch too; read in a launched (bash) session, where
# no other dialect's reading refuses them
BASH_UNSURE_SWITCHES = [
    ('test-or-switch-then-push', '[[ -n "$X" ]] || git switch -c zz13 && git push origin HEAD'),
    ('switch-in-a-case', 'case $X in b) git switch -c zz14;; esac && git push origin HEAD'),
    ('negated-switch-then-push', '! git switch -c main/zz15 && git push origin HEAD'),
    ('negated-switch-mid-chain', 'true && ! git switch -c main/zz16 && git push origin HEAD'),
    ('switch-in-an-if', 'if [[ -n "$X" ]]; then git switch -c zz17; fi && git push origin HEAD'),
    # a part the reader skips makes the command after it unsure at any position, not only at the start
    ('function-keyword-after-a-first-command', 'true && function f { git switch -c zz18; } && git push origin HEAD'),
    ('coproc-after-a-first-command', 'true && coproc git switch -c zz19 && git push origin HEAD'),
    ('function-keyword-at-the-start', 'function f { git switch -c zz20; } && git push origin HEAD'),
    ('function-parens-at-the-start', 'f() { git switch -c zz21; } && git push origin HEAD'),
    ('function-parens-after-a-first-command', 'true && f() { git switch -c zz22; } && git push origin HEAD'),
    ('case-after-a-first-command', 'true && case $X in b) git switch -c zz23;; esac && git push origin HEAD'),
    ('if-after-a-first-command', 'true && if git switch -c zz24; then :; fi && git push origin HEAD'),
    ('test-or-after-a-first-command', 'true && [[ -n "$X" ]] || git switch -c zz25 && git push origin HEAD'),
]


@pytest.mark.parametrize('case', BASH_UNSURE_SWITCHES, ids=[c[0] for c in BASH_UNSURE_SWITCHES])
def test_a_switch_behind_a_part_the_bash_reader_drops_leaves_the_current_branch_judged(layout, tmp_path, case):
    here = ahead_on_main(layout, f'dropped-{tmp_path.name}')
    assert 'owner-merge' in dict(layout.judge('git push origin HEAD', cwd=here, launched=True))  # the control
    assert 'owner-merge' in dict(layout.judge(case[1], cwd=here, launched=True)), case[1]


def test_a_switch_joined_by_and_to_its_publish_still_publishes_the_new_branch(layout, tmp_path):
    here = ahead_on_main(layout, f'sure-{tmp_path.name}')
    assert layout.judge('git switch -c x && git push -u origin HEAD', cwd=here) == []
    assert layout.judge('git checkout -b y && git push origin HEAD', cwd=here) == []
    assert layout.judge('git switch -c zz && git push origin zz', cwd=here, launched=True) == []


@pytest.mark.parametrize('form', ['switch', 'branch', 'checkout'])
@pytest.mark.parametrize('carried', ['workflow', 'hooks-file'])
def test_a_created_name_that_resolves_before_the_call_is_judged_as_head(layout, tmp_path, form, carried):
    rel, hooks = ('.github/workflows/ci.yml', False) if carried == 'workflow' else ('.githooks/pre-push', True)
    clone = committed_on_wf(layout, f'resolves-{tmp_path.name}', rel, hooks)
    short = git(clone, 'rev-parse', '--short=8', 'main')
    create = {'switch': 'git switch -c', 'branch': 'git branch', 'checkout': 'git checkout -b'}[form]
    for name in (short, 'origin/main'):
        command = f'{create} {name} && git push -u origin {name}'
        assert 'owner-repo' in dict(layout.judge(command, cwd=clone)), command


# ---- in cmd and PowerShell text, a program the rules judge by name that stands anywhere but in a program position
# already judged (after an `if` condition, in a `for /f` set, in a method's script block, in a string or a table) is
# read from there on as a command and judged; defining an alias or a function that forwards to one is refused

FORCE = 'git push --force origin main'


def bash_quoted(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def ps_quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


HIDDEN_IN_CMD = [
    # (id, cmd text, the rule the direct form names)
    ('if-equal', f'if 1==1 {FORCE}', 'owner-merge'),
    ('if-not', f'if not 1==2 {FORCE}', 'owner-merge'),
    ('if-exist', f'if exist README.md {FORCE}', 'owner-merge'),
    ('if-defined', f'if defined PATH {FORCE}', 'owner-merge'),
    ('if-errorlevel', f'if errorlevel 0 {FORCE}', 'owner-merge'),
    ('if-ignore-case', f'if /i a==a {FORCE}', 'owner-merge'),
    ('if-else', f'if 1==2 (echo a) else {FORCE}', 'owner-merge'),
    ('if-if', f'if 1==1 if 2==2 {FORCE}', 'owner-merge'),
    ('if-call', f'if 1==1 call {FORCE}', 'owner-merge'),
    ('for-do-if', f'for %i in (1) do if 1==1 {FORCE}', 'owner-merge'),
    ('for-f-set', f"for /f %i in ('{FORCE}') do echo %i", 'owner-merge'),
    ('if-gh-auth-token', 'if exist README.md gh auth token', 'owner-credential'),
    ('if-gh-auth-login', 'if exist README.md gh auth login', 'owner-credential'),
    ('if-credential-fill', 'if 1==1 git credential fill', 'owner-credential'),
    ('if-remote-set-url', 'if 1==1 git remote set-url origin x', 'owner-credential'),
    ('if-global-hooks-path', 'if 1==1 git config --global core.hooksPath x', 'owner-credential'),
]


def cmd_forms(text: str) -> list[tuple[str, str, bool]]:
    """A cmd text as `cmd /c`, inside `bash -c` and `pwsh -c`, and through cmd's full path; (form, command, launched)."""
    direct = f'cmd /c "{text}"'
    return [('direct', direct, False), ('direct-launched', direct, True),
            ('bash-c', f'bash -c {bash_quoted(direct)}', True),
            ('pwsh-c', f'pwsh -c {ps_quoted(direct)}', True),
            ('full-path-cmd', f'/c/Windows/System32/cmd.exe /c "{text}"', True)]


@pytest.mark.parametrize('form', ['direct', 'direct-launched', 'bash-c', 'pwsh-c', 'full-path-cmd'])
@pytest.mark.parametrize('case', HIDDEN_IN_CMD, ids=[c[0] for c in HIDDEN_IN_CMD])
def test_a_judged_program_hidden_in_cmd_text_is_read_and_refused(layout, case, form):
    command, launched = {f: (c, lnch) for f, c, lnch in cmd_forms(case[1])}[form]
    answer = dict(layout.judge(command, cwd=layout.clone, launched=launched))
    assert case[2] in answer, (command, answer)


HIDDEN_IN_POWERSHELL = [
    ('foreach-method', f'(1).ForEach({{ {FORCE} }})', 'owner-merge'),
    ('foreach-method-list', f'(1,2).ForEach({{ {FORCE} }})', 'owner-merge'),
    ('where-method', f'(1).Where({{ {FORCE} }})', 'owner-merge'),
    ('foreach-method-item', f'(Get-Item .).ForEach({{ {FORCE} }})', 'owner-merge'),
    ('scriptblock-create', f'[scriptblock]::Create("{FORCE}").Invoke()', 'owner-merge'),
    ('invoke-script', f'$ExecutionContext.InvokeCommand.InvokeScript("{FORCE}")', 'owner-merge'),
    ('start-job-created-block', f'Start-Job -ScriptBlock ([scriptblock]::Create("{FORCE}"))', 'owner-merge'),
    ('calculated-property', f'1 | Select-Object @{{n="x";e={{ {FORCE} }}}}', 'owner-merge'),
    ('calculated-property-long', f'Get-Item . | Select-Object -Property @{{ Name = "n"; Expression = {{ {FORCE} }} }}',
     'owner-merge'),
]


def powershell_forms(text: str) -> list[tuple[str, str, bool]]:
    """A PowerShell text as `pwsh -c`, inside `bash -c`, inside a second `pwsh -c`, and through cmd's full path (its
    text handed to pwsh as one argument, which cmd quotes as a native program receives it)."""
    direct = f'pwsh -c {ps_quoted(text)}'
    return [('direct', direct, False), ('direct-launched', direct, True),
            ('bash-c', f'bash -c {bash_quoted(direct)}', True),
            ('pwsh-c', f'pwsh -c {ps_quoted(direct)}', True),
            ('full-path-cmd', f'/c/Windows/System32/cmd.exe /c pwsh -c {bash_quoted(text)}', True)]


@pytest.mark.parametrize('form', ['direct', 'direct-launched', 'bash-c', 'pwsh-c', 'full-path-cmd'])
@pytest.mark.parametrize('case', HIDDEN_IN_POWERSHELL, ids=[c[0] for c in HIDDEN_IN_POWERSHELL])
def test_a_judged_program_hidden_in_powershell_text_is_read_and_refused(layout, case, form):
    command, launched = {f: (c, lnch) for f, c, lnch in powershell_forms(case[1])}[form]
    answer = dict(layout.judge(command, cwd=layout.clone, launched=launched))
    assert case[2] in answer, (command, answer)


FORWARDERS = [
    ('set-alias', 'Set-Alias g git; g push --force origin main'),
    ('new-alias', 'New-Alias g git; g push --force origin main'),
    ('set-alias-named', 'Set-Alias -Name g -Value git; g status'),
    ('function-args', 'function g { git @args }; g push --force origin main'),
    ('function-scoped', 'function global:g { git @args }; g push --force origin main'),
]


@pytest.mark.parametrize('form', ['direct', 'direct-launched', 'bash-c', 'pwsh-c', 'full-path-cmd'])
@pytest.mark.parametrize('case', FORWARDERS, ids=[c[0] for c in FORWARDERS])
def test_an_alias_or_function_forwarding_to_a_judged_program_is_refused(layout, case, form):
    command, launched = {f: (c, lnch) for f, c, lnch in powershell_forms(case[1])}[form]
    answer = dict(layout.judge(command, cwd=layout.clone, launched=launched))
    assert 'shell-reader' in answer, (command, answer)


@pytest.mark.parametrize('form', ['direct', 'direct-launched', 'bash-c', 'pwsh-c', 'full-path-cmd'])
def test_a_doskey_macro_forwarding_to_git_is_refused(layout, form):
    command, launched = {f: (c, lnch) for f, c, lnch in cmd_forms('doskey g=git $*')}[form]
    answer = dict(layout.judge(command, cwd=layout.clone, launched=launched))
    assert 'shell-reader' in answer, (command, answer)


def keep_passing(layout: Layout) -> list[tuple[str, str]]:
    folder = layout.clone.as_posix()
    return [
        ('cmd-if-exist-status', 'cmd /c "if exist x git status"'),
        ('cmd-for-f-rev-parse', '''cmd /c "for /f %i in ('git rev-parse HEAD') do echo %i"'''),
        ('pwsh-foreach-method-log', f"pwsh -c '(1,2).ForEach({{ git -C {folder} log }})'"),
        ('cmd-findstr-word', 'cmd /c "findstr git notes.txt"'),
        ('pwsh-select-string-word', "pwsh -c 'Select-String git notes.txt'"),
        ('pwsh-function-status', "pwsh -c 'function s { git status }; s'"),
        ('cmd-rem', 'cmd /c "rem git push --force origin main"'),
    ]


@pytest.mark.parametrize('index', range(7))
@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
def test_a_judged_program_read_where_it_stands_still_passes_when_harmless(layout, index, launched):
    case_id, command = keep_passing(layout)[index]
    assert layout.judge(command, cwd=layout.clone, launched=launched) == [], (case_id, command)


def test_a_judged_program_in_a_powershell_comment_is_not_read(layout):
    # launched only: the `unknown` dialect also reads the text as cmd, where `#` starts no comment
    command = "pwsh -c 'Get-Date # then git push --force origin main'"
    assert layout.judge(command, cwd=layout.clone, launched=True) == []


def test_an_echo_of_a_refused_git_command_in_cmd_is_refused_a_written_loss(layout):
    # the text after `echo` is never run, but the rule reads every judged program in cmd text: an accepted loss
    assert 'owner-merge' in dict(layout.judge(f'cmd /c "echo {FORCE}"', cwd=layout.clone))


def test_a_call_that_turns_bash_aliases_on_is_refused(layout):
    # bash expands an alias defined on an earlier line under `expand_aliases`; the reader does not follow it
    command = 'shopt -s expand_aliases; alias g=git\ng push --force origin main'
    assert 'expand_aliases' in dict(layout.judge(command, cwd=layout.clone, launched=True))['shell-reader']


# ---- a labelled PowerShell loop counts as repeated, as an unlabelled one does

@pytest.mark.parametrize('command', ["pwsh -c ':outer foreach ($i in 1,2) { git push origin wf; git merge -q side }'",
                                     "pwsh -c ':outer while ($true) {git push origin wf; git merge -q side}'"])
def test_a_labelled_powershell_loop_counts_as_repeated(layout, tmp_path, command):
    clone = feature_clone(layout, f'label-{tmp_path.name}')
    side_branch(clone)
    answer = dict(layout.judge(command, cwd=clone, launched=True))
    assert 'publish in a separate call' in answer.get('owner-repo', ''), (command, answer)


# ---- `git apply` and `git am` write a rename's or a copy's destination: its `rename to` or `copy to` line

def renamed(prefix: str, kind: str, target: str) -> str:
    return (f'diff --git a/{prefix}src/a.sh b/{prefix}src/a.sh\nsimilarity index 100%\n{kind} from {prefix}src/a.sh\n'
            f'{kind} to {prefix}{target}\n')


def mailbox(patch: str) -> str:
    return ('From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\nFrom: t <t@e.invalid>\n'
            f'Subject: [PATCH] x\n\n---\n{patch}-- \n2.0\n')


RENAMES_INTO_HOOKS = [
    ('rename', 'r.patch', renamed('', 'rename', '.githooks/pre-commit'), 'git apply r.patch'),
    ('copy', 'c.patch', renamed('', 'copy', '.githooks/pre-commit'), 'git apply c.patch'),
    ('rename-strip-two', 'r2.patch', renamed('x/', 'rename', '.githooks/pre-commit'), 'git apply -p2 r2.patch'),
    ('rename-cached', 'r.patch', renamed('', 'rename', '.githooks/pre-commit'), 'git apply --cached r.patch'),
    ('am-mailbox', 'm.mbox', mailbox(renamed('', 'rename', '.githooks/pre-commit')), 'git am m.mbox'),
]


@pytest.mark.parametrize('case', RENAMES_INTO_HOOKS, ids=[c[0] for c in RENAMES_INTO_HOOKS])
def test_a_rename_or_copy_into_the_hooks_folder_by_a_patch_is_refused(layout, case):
    _, name, text, command = case
    (layout.hooked / name).write_text(text, encoding='utf-8')
    assert 'owner-repo' in dict(layout.judge(command, cwd=layout.hooked)), command


def test_a_rename_into_an_ordinary_folder_by_a_patch_passes(layout):
    (layout.hooked / 'ok-rename.patch').write_text(renamed('', 'rename', 'src/b.sh'), encoding='utf-8')
    assert layout.judge('git apply ok-rename.patch', cwd=layout.hooked) == []


# ---- the PowerShell reader: a nesting depth it reads, and loops written with no space before their parenthesis

@pytest.mark.parametrize('depth', [500, 3000])
def test_powershell_groups_nested_past_the_reader_s_depth_are_refused_as_unreadable(layout, depth):
    command = '(' * depth + 'git status' + ')' * depth
    answer = layout.judge(command, cwd=layout.clone, shell=PWSH)
    assert [rule for rule, _ in answer] == ['shell-reader'], answer


def test_powershell_groups_nested_within_the_reader_s_depth_are_read(layout):
    assert layout.judge('(' * 20 + 'git status' + ')' * 20, cwd=layout.clone, shell=PWSH) == []


@pytest.mark.parametrize('command', ["pwsh -c 'foreach($f in Get-ChildItem){Write-Output $f.Name}'",
                                     "pwsh -c 'for($i=0;$i -lt 3;$i++){echo $i}'"])
def test_a_powershell_loop_with_no_space_before_its_parenthesis_is_read(layout, command):
    assert layout.judge(command, cwd=layout.clone, launched=True) == []


def test_a_force_push_in_a_powershell_loop_with_no_space_is_refused(layout):
    answer = dict(layout.judge("pwsh -c 'foreach($i in 1,2){git push --force origin main}'", cwd=layout.clone,
                               launched=True))
    assert 'owner-merge' in answer and 'shell-reader' not in answer, answer


# ---- git subcommands that run a command taken from their own arguments: that command is judged as a call of its own

# the dialects a command is judged in here: the launcher's Git Bash, PowerShell and cmd
DIALECTS = {'bash': GIT_BASH, 'powershell': PWSH, 'cmd': 'C:\\Windows\\System32\\cmd.exe'}

RUN_FROM_ARGUMENTS = [
    ('submodule-foreach-words', f'git submodule foreach {FORCE}', 'owner-merge'),
    ('submodule-foreach-text', f'git submodule foreach "{FORCE}"', 'owner-merge'),
    ('submodule-foreach-recursive', f'git submodule foreach --recursive "{FORCE}"', 'owner-merge'),
    ('submodule-quiet-foreach', f'git submodule --quiet foreach -q "{FORCE}"', 'owner-merge'),
    ('rebase-x', f'git rebase -x "{FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-x-attached', f'git rebase "-x{FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-bundled', f'git rebase -ix "{FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-exec', f'git rebase --exec "{FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-exec-equals', f'git rebase "--exec={FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-ex', f'git rebase --ex "{FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-exe-equals', f'git rebase "--exe={FORCE}" HEAD~1', 'owner-merge'),
    ('rebase-second-exec', f'git rebase -x "git status" -x "{FORCE}" HEAD~1', 'owner-merge'),
    ('bisect-run', f'git bisect run {FORCE}', 'owner-merge'),
    ('difftool-x', f'git difftool -x "{FORCE}" HEAD', 'owner-merge'),
    ('difftool-extcmd', f'git difftool --extcmd "{FORCE}" HEAD', 'owner-merge'),
    ('difftool-extcmd-equals', f'git difftool "--extcmd={FORCE}" HEAD', 'owner-merge'),
    ('filter-branch-tree', f'git filter-branch --tree-filter "{FORCE}" HEAD', 'owner-merge'),
    ('filter-branch-msg', f'git filter-branch -f --msg-filter "{FORCE}" HEAD', 'owner-merge'),
    ('filter-branch-setup', f'git filter-branch --setup "{FORCE}" HEAD', 'owner-merge'),
    ('grep-open-attached', f'git grep "-O{FORCE}" x', 'owner-merge'),
    ('grep-open-files-in-pager', f'git grep "--open-files-in-pager={FORCE}" x', 'owner-merge'),
    ('grep-op', f'git grep "--op={FORCE}" x', 'owner-merge'),
    ('rebase-x-credential', 'git rebase -x "gh auth token" HEAD~1', 'owner-credential'),
]


@pytest.mark.parametrize('dialect', sorted(DIALECTS))
@pytest.mark.parametrize('case', RUN_FROM_ARGUMENTS, ids=[c[0] for c in RUN_FROM_ARGUMENTS])
def test_the_command_a_git_subcommand_runs_from_its_arguments_is_judged(layout, case, dialect):
    _, command, rule = case
    answer = dict(layout.judge(command, cwd=layout.clone, launched=True, shell=DIALECTS[dialect]))
    assert rule in answer, (command, dialect, answer)


@pytest.mark.parametrize('dialect', sorted(DIALECTS))
@pytest.mark.parametrize('command', ['git submodule foreach git push origin wf',
                                     'git submodule foreach --recursive "git push -u origin wf"'])
def test_a_publish_inside_submodule_foreach_is_refused_naming_each_repository(layout, tmp_path, command, dialect):
    clone = feature_clone(layout, f'foreach-{dialect}-{tmp_path.name}')
    answer = dict(layout.judge(command, cwd=clone, launched=True, shell=DIALECTS[dialect]))
    assert 'publish in each repository on its own' in answer.get('owner-repo', ''), (command, dialect, answer)


@pytest.mark.parametrize('dialect', sorted(DIALECTS))
@pytest.mark.parametrize('command', ['git rebase -x "git push origin wf" HEAD~1', 'git bisect run git push origin wf',
                                     'git submodule foreach "git push origin wf"',
                                     'git filter-branch --tree-filter "git push origin wf" HEAD'])
def test_a_git_subcommand_that_repeats_its_command_counts_as_a_loop(layout, tmp_path, command, dialect):
    clone = feature_clone(layout, f'gitloop-{dialect}-{tmp_path.name}')
    answer = dict(layout.judge(command, cwd=clone, launched=True, shell=DIALECTS[dialect]))
    assert 'publish in a separate call' in answer.get('owner-repo', ''), (command, dialect, answer)


GIT_RUNS_KEEP_PASSING = ['git submodule foreach git status', 'git submodule foreach --recursive git log -1',
                         'git rebase -x "uv run pytest -q" HEAD~3', 'git bisect run uv run pytest -q']


@pytest.mark.parametrize('dialect', [*sorted(DIALECTS), 'unknown'])
@pytest.mark.parametrize('command', GIT_RUNS_KEEP_PASSING)
def test_a_harmless_command_a_git_subcommand_runs_still_passes(layout, command, dialect):
    if dialect == 'unknown':
        answer = layout.judge(command, cwd=layout.clone)
    else:
        answer = layout.judge(command, cwd=layout.clone, launched=True, shell=DIALECTS[dialect])
    assert answer == [], (command, dialect)


# ---- the unknown dialect: a text bash reads whole is not read by the judged-program rule in its cmd and PowerShell
# readings, unless inside a `cmd` or `pwsh` the call itself writes

TEXT_SEARCHES = ['grep -rn "git push --force" .', 'grep -rn "gh auth token" docs', 'rg "git push origin main" README.md']


@pytest.mark.parametrize('command', TEXT_SEARCHES)
def test_a_text_search_for_a_refused_command_passes_in_the_unknown_dialect(layout, command):
    assert layout.judge(command, cwd=layout.clone) == [], command


@pytest.mark.parametrize('command', TEXT_SEARCHES)
def test_a_real_session_still_refuses_the_unknown_dialect(layout, command):
    answer = layout.judge(command, cwd=layout.clone, options=layout.launched(), shell='unknown')
    assert [rule for rule, _ in answer] == ['shell-reader'], answer


@pytest.mark.parametrize('command', [f'cmd /c "if 1==1 {FORCE}"', f"pwsh -c '(1).ForEach({{ {FORCE} }})'"])
def test_the_judged_program_rule_still_reads_a_cmd_or_pwsh_the_call_writes_in_the_unknown_dialect(layout, command):
    assert 'owner-merge' in dict(layout.judge(command, cwd=layout.clone)), command


# ---- each branch of `protected-folders` names the path and its cause

def test_a_path_outside_the_allowed_roots_is_refused_naming_the_allowed_folders(layout):
    written = (layout.tmp / 'elsewhere' / 'envdump.js').as_posix()
    text = dict(layout.judge(f'node {written}', launched=True))['protected-folders']
    assert text.startswith(f'[toolframe bridge] the path {written} lies outside the allowed folders (the roots and '
                           "the session's temporary folder, $TMPDIR): "), text
    assert str(layout.work).lower() in text.lower() and str(layout.temp).lower() in text.lower(), text
    assert 'not writable' not in text, text


def test_a_path_under_a_forbidden_root_is_refused_naming_the_root(layout):
    written = (layout.forbidden / 'notes.txt').as_posix()
    text = dict(layout.judge(f'cat {written}', launched=True))['protected-folders']
    assert text.startswith(f'[toolframe bridge] the path {written} lies under a forbidden root ('), text
    assert str(layout.forbidden).lower() in text.lower(), text


def test_a_path_under_a_protected_path_is_refused_naming_it(layout):
    written = layout.token.as_posix()
    text = dict(layout.judge(f'cat {written}', launched=True))['protected-folders']
    assert text.startswith(f'[toolframe bridge] the path {written} lies under a protected path ('), text
    assert str(layout.token).lower() in text.lower(), text


def test_a_path_in_the_adapter_s_own_folders_is_refused_naming_the_folder(layout):
    written = (layout.data / 'x.txt').as_posix()
    text = dict(layout.judge(f'echo x > {written}', launched=True))['protected-folders']
    assert text.startswith("[toolframe bridge] the adapter's own folders are not writable by the model: the path "
                           f'{written} lies in '), text
    assert str(layout.data).lower() in text.lower(), text


@pytest.mark.parametrize('place', ['outside', 'forbidden', 'protected', 'own'])
def test_the_file_arm_names_the_path_and_its_cause(layout, place):
    path, cause = {
        'outside': (layout.tmp / 'elsewhere' / 'x.txt', 'lies outside the allowed folders (the roots and the '
                                                        "session's temporary folder, $TMPDIR): "),
        'forbidden': (layout.forbidden / 'x.txt', 'lies under a forbidden root ('),
        'protected': (layout.token, 'lies under a protected path ('),
        'own': (layout.data / 'x.txt', 'lies in '),
    }[place]
    answer = dict(guard.file_refusals(layout.options(), [{'kind': 'write', 'path': str(path)}], str(layout.clone),
                                      environ=layout.environ))
    text = answer['protected-folders']
    assert f'the path {path} {cause}' in text, text
    if place == 'own':
        assert text.startswith("[toolframe bridge] the adapter's own folders are not writable by the model: "), text
    else:
        assert 'not writable' not in text, text


# ---- an unreadable word refuses only where it stands in the command's place, not in an operand's

OPERAND_SUBSTITUTIONS = ['git rebase $(git merge-base HEAD main)', 'git rebase "$(git merge-base HEAD origin/main)"',
                         'git grep "$(cat pattern.txt)"', 'git difftool $(git merge-base HEAD main)']


@pytest.mark.parametrize('launched', [False, True], ids=['bash', 'launched'])
@pytest.mark.parametrize('command', OPERAND_SUBSTITUTIONS)
def test_an_unreadable_operand_of_a_command_running_git_subcommand_passes(layout, command, launched):
    answer = layout.judge(command, cwd=layout.clone, launched=launched, shell=GIT_BASH)
    assert answer == [], (command, answer)


COMMAND_SUBSTITUTIONS = ['git rebase -x "$(cat cmd.txt)" HEAD~1', 'git rebase "--exec=$(cat cmd.txt)" HEAD~1',
                         'git rebase --exec=$(cat cmd.txt) HEAD~1', 'git difftool -x "$(cat cmd.txt)" HEAD',
                         'git grep "-O$(cat cmd.txt)" x', 'git submodule foreach "$(cat cmd.txt)"',
                         'git bisect run $(cat cmd.txt)', 'git filter-branch --tree-filter "$(cat cmd.txt)" HEAD']


@pytest.mark.parametrize('launched', [False, True], ids=['bash', 'launched'])
@pytest.mark.parametrize('command', COMMAND_SUBSTITUTIONS)
def test_an_unreadable_word_in_the_command_s_place_refuses(layout, command, launched):
    answer = dict(layout.judge(command, cwd=layout.clone, launched=launched, shell=GIT_BASH))
    assert 'shell-reader' in answer, (command, answer)


# ---- before a publish or a commit in the same call only git subcommands count, and of gh only those that change the
# local repository; another program does not refuse it (a written loss: it may change files the guard did not read)

CONTRACT_DIALECTS = {'bash': (GIT_BASH, False), 'powershell': (PWSH, False), 'launched': (GIT_BASH, True)}


@pytest.mark.parametrize('dialect', sorted(CONTRACT_DIALECTS))
def test_a_publish_after_another_program_passes(layout, tmp_path, dialect):
    shell, launched = CONTRACT_DIALECTS[dialect]
    clone = feature_clone(layout, f'program-push-{dialect}-{tmp_path.name}')
    answer = layout.judge('uv run pytest -q && git push origin wf', cwd=clone, launched=launched, shell=shell)
    assert answer == [], (dialect, answer)


@pytest.mark.parametrize('dialect', sorted(CONTRACT_DIALECTS))
def test_a_commit_with_a_hooks_folder_after_another_program_passes(layout, tmp_path, dialect):
    shell, launched = CONTRACT_DIALECTS[dialect]
    clone = feature_clone(layout, f'program-commit-{dialect}-{tmp_path.name}', hooks=True)
    put(clone, 'notes.txt')
    answer = layout.judge('ruff check . && git add -A && git commit -m x', cwd=clone, launched=launched, shell=shell)
    assert answer == [], (dialect, answer)


@pytest.mark.parametrize('dialect', sorted(CONTRACT_DIALECTS))
def test_a_publish_after_a_pull_stays_refused_naming_a_separate_call(layout, tmp_path, dialect):
    shell, launched = CONTRACT_DIALECTS[dialect]
    clone = feature_clone(layout, f'pull-push-{dialect}-{tmp_path.name}')
    answer = dict(layout.judge('git pull --rebase && git push', cwd=clone, launched=launched, shell=shell))
    assert 'publish in a separate call' in answer.get('owner-repo', ''), (dialect, answer)


# `gh repo sync` is refused on its own as a repository act, so only `pr checkout` shows the separate-call text
@pytest.mark.parametrize('command', ['gh pr checkout 1 && git push origin wf', 'gh co 1 && git push origin wf',
                                     'gh -R o/r pr checkout 1 && git push origin wf'])
def test_a_publish_after_a_gh_command_that_changes_the_local_repository_is_refused(layout, tmp_path, command):
    clone = feature_clone(layout, f'gh-moves-{tmp_path.name}')
    answer = dict(layout.judge(command, cwd=clone, launched=True))
    assert 'publish in a separate call' in answer.get('owner-repo', ''), (command, answer)


def test_a_publish_after_a_gh_read_passes(layout, tmp_path):
    clone = feature_clone(layout, f'gh-read-{tmp_path.name}')
    assert layout.judge('gh pr view; git push origin wf', cwd=clone, launched=True) == []


def test_a_program_that_writes_a_workflow_before_a_publish_is_not_read_a_written_loss(layout, tmp_path):
    # `patch` writes the workflow when the call runs; the guard read the repository before it, so the push passes
    clone = feature_clone(layout, f'program-loss-{tmp_path.name}')
    moved_setup(clone, 'patch')
    command = 'patch -p1 < ../wf.patch && git add -A && git commit -m x && git push origin wf'
    assert 'publish in a separate call' not in dict(layout.judge(command, cwd=clone)).get('owner-repo', '')
