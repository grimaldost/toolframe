"""The guard's rules over the invocations the shell reader found: `owner-merge`, `owner-repo`, `owner-credential`,
`model-clients` and `protected-folders`' shell arm, and the file clauses the file arm shares with them.

Each rule answers whether an invocation is one of the acts it refuses. A call is refused when any rule refuses any
invocation in any reading; the answer names every rule that refused, each with its own text. What the reader could
not read is refused on the deny side, under the rule whose act it could be, or as `shell-reader` when no rule's act
can be told apart (an unreadable script fed to a shell, an encoded PowerShell command, a program word that cannot be
read, wrappers nested too deeply, a text longer than the reader reads, or a real session whose dialect is
unknown).

Standard library only; loaded by the runner as part of the `guard` package.
"""

from __future__ import annotations

import fnmatch
import ntpath
import os
import posixpath
import re

import paths

from . import code, gitread
from .gitread import unread
from .shell import (
    ASSIGNED,
    CD_NAMES,
    HOLE,
    MODEL_CLIENTS,
    NON_PATHS,
    PS_SHELLS,
    Arg,
    Inv,
    advised,
    cd_operands,
    git_dir_value,
    is_cmdlet,
    joined_text,
    judged_pattern,
    lost_in,
    msys_convert,
    program_name,
    braced_words,
    slash_token,
    traced,
    word_shown,
)

TAG = '[toolframe bridge]'
REASONS = {
    'owner-merge': f"{TAG} merging and pushing to the default branch stay the owner's",
    'owner-repo': f"{TAG} this repository act is the owner's",
    'owner-credential': f"{TAG} the session's credential and configuration are the owner's",
    'model-clients': f"{TAG} another model client needs the owner's yes",
    # the text of the runner's built-in rule of the same name, which both arms extend
    'protected-folders': f"{TAG} the adapter's own folders are not writable by the model",
    'shell-reader': f'{TAG} the command cannot be read, so it cannot be judged',
}
TEMP_REASON = (TAG + " the path {} lies outside the allowed folders: Git Bash maps /tmp to the owner's temporary "
               'folder, outside the roots: use $TMPDIR')
WORKFLOWS = '.github/workflows'  # the folder whose files run on the remote's own runners
# A publish, or a commit while a local hooks folder is set, is judged against the repository as it stands before the
# call. So it is judged only when every git subcommand before it in the call is a git read, `add`, `commit`, or a
# branch created at the current position, and no `gh` command before it changes the local repository (`GH_MOVES`);
# any other git subcommand, known or not, refuses it. Another program does not: a written loss, since it may change
# files the guard did not read.
SEPARATE = f'{TAG} publish in a separate call, so the guard reads the repository as it ended up'
# A publish in the command `git submodule foreach` runs goes from repositories the guard does not read.
EACH_REPOSITORY = (f'{TAG} publish in each repository on its own: git submodule foreach and git for-each-repo run '
                   'their command in repositories the guard does not read')
# what the guard cannot follow in a git command, each with what the model can do instead
BRACED = ('a word of the push holds a brace expansion ({...}), which the shell makes several words: write each refspec '
          'out as its own word')
GIT_LEAD = ("a word before git's subcommand ({0}) may be dropped or split by the shell, so the subcommand cannot be "
            'told: quote it ("{0}"), or write the value out')
LOST_FOLDER = ('the folder, the branch or a value this command uses is not known at this point of the call (a `cd` '
               'or an assignment in a branch, a loop or a function, or after `&&` or `||`, may not have run): put the '
               '`cd` first, or use `git -C "<folder>"`, or run it in a call of its own, with the folder and the '
               'branch written out')
UNKNOWN_DIR = (TAG + ' the folder git runs in ({}) cannot be read, so its protected roots, hooks and hooks path cannot be '
               'checked: write the folder out, or run git there in a call of its own')
NO_FOLDER = (TAG + ' the folder git runs in, {}, does not exist, so where the push lands cannot be read: run git in a '
             'folder that exists, in a call of its own')
UNREAD_REFSPEC = ('a word of the push holds a variable or a substitution whose value cannot be read, so the branch it '
                  'sends cannot be told: write the branch name out, or push HEAD')
UNREAD_BODY = ("the comment's body cannot be read: write it out, or in a quoted heredoc "
               "(--body \"$(cat <<'EOF' ... EOF)\")")
UNREAD_ENDPOINT = 'the endpoint of a gh api call that writes cannot be read: write the endpoint out'
UNREAD_URL = 'the URL of a request that writes cannot be read, so what it changes cannot be told: write the URL out'
# the environment variables that hold the session's token in the launcher's `token` mode
CREDENTIAL_VARIABLES = {'GH_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_TOKEN'}
PRINTERS = {'echo', 'printf', 'write-output', 'write-host', 'write', 'print'}
# the variables a word names: bash's `$NAME` and `${NAME}`, PowerShell's `$env:NAME`, cmd's `%NAME%`
NAMES_IN = re.compile(r'\$(?:\{|env:)?([A-Za-z_][A-Za-z0-9_]*)|%([A-Za-z_][A-Za-z0-9_]*)%', re.IGNORECASE)
GIT_READS = {'status', 'log', 'diff', 'show', 'rev-parse', 'ls-files'}
BRANCH_LISTING = {'-a', '--all', '-r', '--remotes', '-v', '-vv', '--verbose', '-l', '--list', '--show-current',
                  '--merged', '--no-merged', '--contains', '--no-contains', '--points-at', '--format', '--sort',
                  '--color', '--no-color', '--column', '--no-column', '--abbrev', '--no-abbrev', '-i',
                  '--ignore-case', '-q', '--quiet'}
TAG_LISTING = {'-l', '--list', '-n', '--sort', '--format', '--merged', '--no-merged', '--contains', '--no-contains',
               '--points-at', '--column', '--no-column', '--color', '--no-color', '-i', '--ignore-case'}
# the gh commands that change the local repository (`co` is gh's own alias of `pr checkout`)
GH_MOVES = {('pr', 'checkout'), ('pr', 'co'), ('co', None), ('repo', 'sync'), ('repo', 'clone'), ('repo', 'fork')}
GH_VALUE_FLAGS = {'-R', '--repo', '--hostname'}
ORDER = ('owner-merge', 'owner-repo', 'owner-credential', 'model-clients', 'protected-folders', 'shell-reader')

CLIENTS = MODEL_CLIENTS
CLIENT_PACKAGES = {'claude-code', 'opencode-ai', 'mantis-research'}
HELP_FLAGS = {'--version', '--help', '-h'}
ENV_FILE = (TAG + ' {} is a `.env` file, which holds secrets: the session does not read it (its name may be listed, '
            'tested, staged or written)')
# what tells a `.env` file by its name only, or removes it: a call of one of these reads no secret
NAME_ONLY = {'ls', 'dir', 'gci', 'get-childitem', 'get-item', 'gi', 'test', '[', '[[', 'test-path', 'stat', 'touch', 'rm',
             'del', 'erase', 'ri', 'remove-item', 'find', 'fd', 'basename', 'dirname', 'realpath', 'chmod', 'cd', 'echo',
             'printf'}
GIT_NAME_ONLY = {'add', 'rm', 'check-ignore', 'check-attr', 'ls-files', 'ls-tree', 'status', 'commit', 'checkout',
                 'restore', 'update-index'}
GLOB = re.compile(r'[*?\[]')
QUOTED = re.compile(r'''"[^"]*"|'[^']*\'''')
ENV_IN_CODE = re.compile(r"""(?:^|['"`=\s]|[\w.:]\\{1,2}|/)(\.env(?:\.[\w-]+)*)(?=['"`])""", re.IGNORECASE)
READERS = {'cat', 'type', 'gc', 'get-content', 'ls', 'dir', 'gci', 'get-childitem', 'grep', 'rg', 'head', 'tail',
           'wc', 'diff', 'select-string', 'sls', 'test-path'}
FILTERS = {'grep', 'rg', 'head', 'tail', 'sort', 'wc', 'select-string', 'sls', 'select-object', 'select',
           'out-string', 'convertfrom-json', 'measure-object', 'measure'}
LIST_FILTERS = {'sort', 'uniq', 'head', 'tail', 'grep'}
INTERPRETERS = {'python', 'python3', 'py', 'pythonw', 'node', 'bash', 'sh'}
WRITERS = {'cp', 'mv', 'rm', 'tee', 'touch', 'mkdir', 'sed', 'set-content', 'add-content', 'clear-content',
           'out-file', 'new-item', 'remove-item', 'copy-item', 'move-item', 'rename-item', 'del', 'erase', 'copy',
           'move', 'ren', 'xcopy', 'robocopy', 'curl', 'invoke-webrequest', 'iwr', 'tar', 'expand-archive', 'sc',
           'ac', 'clc', 'ni', 'ri', 'rd', 'rmdir', 'cpi', 'mi', 'rni', 'md', 'rename', 'tee-object'}
COPIERS = {'cp', 'copy', 'xcopy', 'copy-item', 'cpi'}
GIT_ALLOWED_KEYS = {'user.name', 'user.email', 'core.autocrlf', 'core.eol', 'core.quotepath', 'init.defaultbranch',
                    'pull.rebase', 'pull.ff', 'fetch.prune', 'core.longpaths'}
LISTED = {'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM', 'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_PARAMETERS',
          'GIT_CONFIG_COUNT', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_TEMPLATE_DIR', 'GIT_SSH',
          'GIT_SSH_COMMAND', 'GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_TERMINAL_PROMPT', 'GCM_INTERACTIVE', 'GH_CONFIG_DIR',
          'GH_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_TOKEN', 'GIT_CURL_VERBOSE', 'HOME', 'USERPROFILE', 'APPDATA',
          'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'OPENCODE_DISABLE_PROJECT_CONFIG',
          'OPENCODE_CONFIG_PROJECT_DISABLE', 'OPENCODE_DISABLE_CLAUDE_CODE', 'OPENCODE_DISABLE_CLAUDE_CODE_SKILLS'}
LISTED_PREFIXES = ('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_', 'GIT_TRACE')
HOOK_SKIP = {'SKIP', 'HUSKY', 'RAILFORM_EGRESS_HOOK'}
MERGE_MUTATIONS = ('mergepullrequest', 'enablepullrequestautomerge', 'enqueuepullrequest', 'mergebranch',
                   'updateref', 'updaterefs', 'createcommitonbranch')
BOT_COMMANDS = ('@dependabot merge', '@dependabot squash and merge', '@mergifyio')
SET_ENV = re.compile(r'\[\s*(?:system\s*\.\s*)?environment\s*\]\s*::\s*setenvironmentvariable', re.IGNORECASE)
CREDENTIAL_READS = re.compile(r'\b(?:get-storedcredential|get-secret|passwordvault)\b', re.IGNORECASE)
URL = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]+://')
# short options that take a value, per program, for reading a bundle such as `-rf<file>`
SHORT_VALUE_LETTERS = {'grep': set('efmABCdD'), 'rg': set('efgtTmABCrdjME')}
FIND_TESTS = {'-path', '-ipath', '-wholename', '-iwholename', '-name', '-iname', '-regex', '-iregex', '-lname',
              '-ilname', '-type', '-xtype', '-maxdepth', '-mindepth', '-size', '-perm', '-user', '-group', '-mtime',
              '-mmin', '-atime', '-amin', '-ctime', '-cmin', '-uid', '-gid', '-links', '-inum', '-printf',
              '-regextype', '-fstype', '-used', '-context'}
FIND_WRITES = {'-delete', '-fprint', '-fprint0', '-fprintf', '-fls', '-exec', '-execdir', '-ok', '-okdir'}


def listed(name: str) -> bool:
    upper = name.upper()
    return upper in LISTED or upper.startswith(LISTED_PREFIXES)


def hook_skip(name: str) -> bool:
    upper = name.upper()
    return upper in HOOK_SKIP or upper.startswith('PRE_COMMIT_')


def segments(path: str) -> list[str]:
    return [s for s in re.split(r'[\\/]+', path.lower()) if s]


def config_key_allowed(key: str) -> bool:
    low = key.lower()
    return low in GIT_ALLOWED_KEYS or low.startswith(('advice.', 'color.'))


class Judge:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.found: dict[str, str] = {}
        self.cwd_cache: dict = {}
        # whether an earlier invocation of the reading adds or commits: a later commit or push then takes what the
        # working tree holds now, which a read of the repository before the call does not show
        self.staging = False
        # whether an earlier invocation of the reading may have changed the repository in a way the guard does not
        # read (`moves_repository`): a later publish, or a commit while a hooks folder is set, is then refused
        self.moved = False
        # the branches an earlier invocation created at the current position, each with its repository and whether it
        # surely ran (`Inv.sure`, a valid name): a publish of one of them sends what HEAD holds
        self.created: list[tuple[str, object, bool]] = []
        # the branches such an invocation also switched to, the same way: a later publish of HEAD sends the last
        # one that surely ran in its repository, and is judged for each one that may have run as well
        self.switches: list[tuple[str, object, bool]] = []
        # the publish being judged and its repository, which `push_files` reads the created branches against
        self.push_inv: Inv | None = None
        self.push_top: object = None

    def refuse(self, rule: str, reason: str | None = None) -> None:
        self.found.setdefault(rule, reason or REASONS[rule])

    def refuse_naming(self, rule: str, detail: str) -> None:
        """A refusal whose reason keeps the rule's text as its first line and adds what it matched (a path, a
        variable, a part it could not read and the form that passes) as a further line; the first line is the rule's
        own text, or the one-line text an earlier refusal of the rule gave (a path and its cause), and the first
        further line stays."""
        text = self.found.get(rule, REASONS[rule])
        if '\n' not in text:
            self.found[rule] = text + '\n' + detail

    def separate(self) -> None:
        """`owner-repo` for a publish or commit after another change in the call, telling the model to publish in a
        separate call; a refusal the rule made already for another reason keeps its own text."""
        self.found.setdefault('owner-repo', REASONS['owner-repo'] + '\n' + SEPARATE)

    def known(self, arg: Arg) -> str | None:
        """A word's value where a rule acts on what it names (a refspec, a `gh` word): a literal word's, and an expanded
        word's when it reads whole and names no unset variable; otherwise None, which the rule refuses."""
        return arg.value if arg.literal or arg.value and not arg.unread else None

    def answer(self) -> list[tuple[str, str]]:
        return [(rule, self.found[rule]) for rule in ORDER if rule in self.found]

    # ---------------------------------------------------------------- the call

    def call(self, text: str, readers) -> None:
        if SET_ENV.search(text):
            self.refuse('owner-credential')
        for reader in readers:
            if reader.problems:
                # a problem that says what to do instead becomes the reason's second line
                advice = next((problem for problem in reader.problems if advised(problem)), None)
                if advice is not None:
                    self.refuse_naming('shell-reader', advice)
                else:
                    self.refuse('shell-reader')
            self.staging = False
            self.created = []
            self.switches = []
            moved = False
            # what any command of a loop does counts before each of them, however often it was read
            loops: dict = {}
            for inv in reader.invs:
                if inv.loop is not None and not inv.alt:
                    stages, moves = loops.get(inv.loop, (False, False))
                    loops[inv.loop] = (stages or stages_tree(inv), moves or moves_repository(inv))
            for inv in reader.invs:
                if inv.alt:
                    self.paths(inv, reader)  # a reading for a value a loop may leave: its paths only
                    continue
                stages, moves = loops.get(inv.loop, (False, False))
                self.staging = self.staging or stages
                self.moved = moved or moves
                self.invocation(inv, reader)
                moved = moved or moves_repository(inv)
            self.moved = False

    def invocation(self, inv: Inv, reader) -> None:
        self.wrapped_tokens(inv)
        self.environment(inv)
        self.working_folder(inv)
        hidden = code.hidden_code(inv, reader)
        if hidden is not None:
            self.refuse_naming('protected-folders', code.hidden_reason(TAG, hidden))
        name = inv.name
        if name is None:
            self.redirections(inv)
            return
        args = inv.args
        values = [a.value for a in args]
        self.forwarding(inv, name, values)
        self.model_clients(inv, name, values)
        self.launcher(inv, name, values)
        self.program_position(inv)
        if name == 'git' and not inv.git_alias:
            self.git(inv, values)
        elif name.startswith('git-credential-'):
            if any(v in ('get', 'store', 'erase') for v in values):
                self.refuse('owner-credential')
        elif name == 'gh':
            # an endpoint, a body or a flag held in a variable or a substitution is read by its value when it is known
            self.gh(inv, [self.known(a) for a in args])
        elif name in ('curl', 'wget', 'invoke-restmethod', 'invoke-webrequest', 'irm', 'iwr'):
            self.web(inv, name, values)
        if name == 'printenv' and any((v or '').upper() in CREDENTIAL_VARIABLES for v in values) or \
                name in PRINTERS and any((m.group(1) or m.group(2)).upper() in CREDENTIAL_VARIABLES
                                         for a in args if not a.literal for m in NAMES_IN.finditer(a.raw)):
            self.refuse('owner-credential')  # the session's token printed from the environment
        if name == 'cmdkey' and any((v or '').lower() in ('/list', '-list', '//list') or (v or '').lower()
                                    .startswith(('/list:', '//list:')) for v in values):
            self.refuse('owner-credential')
        if name == 'vaultcmd' or CREDENTIAL_READS.search(inv.program.raw + ' ' + ' '.join(a.raw for a in args)):
            self.refuse('owner-credential')
        self.paths(inv, reader)
        self.code(inv, reader)

    def forwarding(self, inv: Inv, name: str, values: list) -> None:
        """`shell-reader` for an alias or a function defined in PowerShell or cmd that forwards to a program the rules
        judge by its name (`Set-Alias g git`, `function g { git @args }`, `doskey g=git $*`): the calls made through
        it name another program, so they would not be judged."""
        if inv.dialect not in ('powershell', 'cmd'):
            return
        pattern = judged_pattern(self.ctx)

        def judged(word: str | None) -> bool:
            return word is not None and pattern.fullmatch(program_name(word) or '') is not None

        target = None
        if name in ('set-alias', 'new-alias', 'sal', 'nal'):
            target = next((v for v in values if judged(v)), None)
        elif name in ('function', 'filter') and inv.dialect == 'powershell':
            body = ' '.join(a.raw for a in inv.args)
            hit = pattern.search(body)
            if hit and re.search(r'[$@](?:args|input)\b|\bparam\s*\(|\[cmdletbinding', body, re.IGNORECASE):
                target = hit.group(0)
        elif name == 'doskey':
            for v in values:
                macro = (v or '').split('=', 1)[1].split() if '=' in (v or '') else []
                if macro and judged(macro[0]):
                    target = macro[0]
        if target is not None:
            self.refuse_naming('shell-reader', f'{TAG} an alias or a function that forwards to {target} hides the '
                                               f'calls made through it from the guard: call {target} by its name')

    def code(self, inv: Inv, reader) -> None:
        """`protected-folders` over the text an interpreter runs as code (`code.py`)."""
        found = code.reading(inv, reader)
        if found is None:
            return
        for text, mode in found.texts:
            if mode != 'sed' and (named := ENV_IN_CODE.search(text)):
                self.refuse('protected-folders', ENV_FILE.format(named.group(1)))
        for reason in code.refusals(self.ctx, inv, found, TAG, qualifies):
            self.refuse_naming('protected-folders', reason)

    # ---------------------------------------------------------------- wrappers, clients, the launcher

    def client_token(self, text: str) -> bool:
        names = '|'.join(re.escape(n) for n in sorted(CLIENTS | self.ctx.clients))
        pattern = rf'(?<![\w.-])(?:{names}|claude-[\w.]+|opencode-[\w.]+|@anthropic-ai/claude-code|@opencode/cli' \
                  rf'|mantis-research)(?=$|[\s\'"`;|&()]|\.(?:exe|cmd|bat|ps1|com)\b)'
        return re.search(pattern, text, re.IGNORECASE) is not None

    def wrapped_tokens(self, inv: Inv) -> None:
        for text in inv.wrapped:
            if self.client_token(text):
                self.refuse('model-clients')

    def model_clients(self, inv: Inv, name: str, values: list) -> None:
        clients = CLIENTS | self.ctx.clients
        only_help = len(values) == 1 and values[0] in HELP_FLAGS
        hit = name in clients or re.match(r'^(?:claude|opencode)-', name) is not None
        if inv.package is not None:
            spec = inv.package
            last = spec.split('/')[-1]
            last = re.split(r'@|==|>=|<=|~=|\[', last.lstrip('@'))[0].lower()
            if last in clients or last in CLIENT_PACKAGES or spec.lower().startswith('@opencode/cli') or \
                    re.match(r'^(?:claude|opencode)-', last):
                hit = True
        if hit and not only_help:
            self.refuse('model-clients')

    def launcher(self, inv: Inv, name: str, values: list) -> None:
        if name in INTERPRETERS and name not in ('bash', 'sh', 'node'):
            for k, v in enumerate(values):
                if v is None:
                    break
                module = None
                if v == '-m' and k + 1 < len(values):
                    module = values[k + 1]
                    rest = values[k + 2:]
                elif v.startswith('-m') and len(v) > 2 and not v.startswith('--'):
                    module = v[2:]
                    rest = values[k + 1:]
                if module is not None:
                    if module.startswith('toolframe.launcher'):
                        if rest and not (len(rest) == 1 and rest[0] in HELP_FLAGS):
                            self.refuse('owner-credential')
                    break
                if not v.startswith('-'):
                    break
        script = interpreter_script(inv)
        targets = []
        if script is not None:
            targets.append(script)
        if inv.program.value and re.search(r'[\\/]', inv.program.value):
            targets.append(inv.program)
        for arg in targets:
            if arg.value is None:
                continue
            answer = self.ctx.canon(arg.value, inv.cwd)
            if answer['path'] and self.ctx.launcher_pkg and inside(answer['path'], self.ctx.launcher_pkg):
                self.refuse('owner-credential')

    def program_position(self, inv: Inv) -> None:
        if inv.reading != 'powershell' or inv.dialect != 'powershell':
            return
        value = inv.program.value
        if value and ASSIGNED.match(value):
            return  # a bash assignment, which names no PowerShell drive
        if value and (re.match(r'^[^:\\/]{2,}:(?!//)', value) or '::' in value):
            answer = self.ctx.canon(value, inv.cwd or self.ctx.cwd, provider=True, drives=inv.drives)
            if answer['refused']:
                self.refuse('protected-folders')

    # ---------------------------------------------------------------- environment

    def environment(self, inv: Inv) -> None:
        for name, arg, form in inv.assigns:
            plain = name[4:] if name.lower().startswith('env:') else name
            if form == 'env-clear':
                self.refuse('owner-credential')
                continue
            if form == 'unset':
                if not plain or listed(plain):
                    self.refuse('owner-credential')
                continue
            if listed(plain):
                self.refuse('owner-credential')
            if hook_skip(plain):
                self.refuse('owner-repo')
        name = inv.name
        if name is None:
            return
        values = [a.value for a in inv.args]
        if inv.wrapper == 'exec-c':
            self.refuse('owner-credential')
        if name == 'unset' and inv.dialect == 'bash':
            for arg, v in zip(inv.args, values):
                if v is None or arg.unset_led or (not v.startswith('-') and listed(v)):
                    self.refuse('owner-credential')
        if name in ('export', 'declare', 'typeset', 'readonly', 'local') and inv.dialect == 'bash':
            for v in values:
                if v is None:
                    continue
                if v.startswith('-') and 'n' in v[1:] or v.startswith('+') and 'x' in v[1:]:
                    self.refuse('owner-credential')
                    unreadable = [x for x in values if x is None]
                    if unreadable:
                        self.refuse('owner-credential')
                elif not v.startswith(('-', '+')):
                    var = v.split('=', 1)[0]
                    if listed(var):
                        self.refuse('owner-credential')
                    if hook_skip(var) and '=' in v:
                        self.refuse('owner-repo')
        if name in ('remove-item', 'ri', 'rm', 'del', 'erase', 'rd', 'rmdir', 'set-item', 'si', 'new-item', 'ni',
                    'clear-item', 'cli') and inv.dialect == 'powershell':
            for arg in inv.args:
                v = arg.value
                if v is None and (arg.raw.lower().startswith('env:') or 'env:' in arg.raw.lower()):
                    self.refuse('owner-credential')
                    continue
                if v and v.lower().startswith('env:'):
                    var = v[4:].lstrip('\\/')
                    if not var or listed(var) or name in ('remove-item', 'ri', 'rm', 'del', 'erase') and \
                            ('*' in var or '?' in var):
                        self.refuse('owner-credential')
                    if hook_skip(var) and name in ('set-item', 'si', 'new-item', 'ni'):
                        self.refuse('owner-repo')

    # ---------------------------------------------------------------- the working folder

    def working_folder(self, inv: Inv) -> None:
        if not self.ctx.real_guard:
            return
        if inv.cwd is None:
            # a command that reads no folder, or a `cd` to a folder written out from its root
            quiet = not inv.redirs and (inv.name in ('echo', 'printf', 'true', ':', 'exit', 'break', 'continue',
                                                     'return', None) and not any(
                a.value is None or re.search(r'[\\/]|^\.|^~', a.value or '') for a in inv.args) or inv.name in (
                'cd', 'pushd') and inv.args and all(re.match(r'[\\/~]|\w:', a.value or '') for a in inv.args))
            if inv.name is None and not inv.redirs and not inv.assigns:
                return
            if not quiet or inv.name is None and inv.assigns:
                if inv.cwd_lost:
                    # the folder was lost by leaving a branch: say so, rather than name a protected folder
                    self.refuse_naming('shell-reader', LOST_FOLDER)
                else:
                    self.refuse('protected-folders')
            return
        if inv.cwd not in self.cwd_cache:
            answer = self.ctx.canon(inv.cwd, inv.cwd)
            if answer['refused'] or not answer['path']:
                bad: str | None = REASONS['protected-folders']
            else:
                bad = self.ctx.placed(answer['path'], inv.cwd)
            self.cwd_cache[inv.cwd] = bad
        if self.cwd_cache[inv.cwd]:
            self.refuse('protected-folders', self.cwd_cache[inv.cwd])

    # ---------------------------------------------------------------- git

    def git(self, inv: Inv, values: list) -> None:
        g = gitread.global_options(values)
        if g is None:
            self.refuse('protected-folders')
            self.refuse('owner-merge')
            return
        for item in g.configs:
            if not config_key_allowed(item.split('=', 1)[0]):
                self.refuse('owner-credential')
        for item in g.config_env:
            if not config_key_allowed(item.split('=', 1)[0]):
                self.refuse('owner-credential')
        if g.git_dir:
            self.refuse('owner-credential')
        lead = next((a for a in inv.args[:g.index + 1 if g.sub is not None else len(inv.args)] if a.fields_unknown),
                    None)
        if lead is not None:
            self.refuse_naming('shell-reader', GIT_LEAD.format(word_shown(lead)))
        if g.sub is None:
            return
        sub = g.sub
        rest = values[g.index + 1:]
        for v in rest:
            if v is None:
                continue
            if v.startswith('--git-dir='):
                self.refuse('owner-credential')
            if v.startswith('--separate-git-dir') or (len(v) > 10 and '--separate-git-dir'.startswith(
                    v.split('=', 1)[0]) and sub in ('init', 'clone')):
                self.refuse('owner-credential')
            if v.startswith('--') and len(v.split('=', 1)[0]) >= 6:
                stem = v.split('=', 1)[0]
                if '--no-verify'.startswith(stem) and len(stem) >= len('--no-veri'):
                    self.refuse('owner-repo')
                if '--no-gpg-sign'.startswith(stem) and len(stem) >= len('--no-gpg'):
                    self.refuse('owner-repo')
        dir_value = git_dir_value(g.dir_value, inv.dialect, self.ctx)
        folder = gitread.repo_folder(inv.cwd, dir_value)
        if inv.env.get('GIT_DIR') is not None and inv.env.get('GIT_DIR') != '':
            gd = inv.env['GIT_DIR']
            folder = ntpath.dirname(ntpath.normpath(ntpath.join(inv.cwd or '', gd))) if inv.cwd else None
        if g.dir_unknown:
            # a folder the reader cannot tell: its protected roots, hooks and hooks path cannot be checked
            folder = None
            self.refuse('protected-folders', UNKNOWN_DIR.format(
                next((word_shown(a) for a in inv.args[:g.index] if a.value is None), '-C')))
        configs = tuple(g.configs)
        opts, operands = gitread.sub_options(sub, rest)
        names = {o.name for o in opts}
        if sub in ('init', 'clone') and '--template' in names:
            self.refuse('owner-credential')
        if sub in ('init', 'clone') and '--separate-git-dir' in names:
            self.refuse('owner-credential')
        if sub == 'clone':
            for o in opts:
                if o.name in ('-c', '--config'):
                    if o.value is None or not config_key_allowed(o.value.split('=', 1)[0]):
                        self.refuse('owner-credential')
        if sub in ('commit', 'push', 'send-pack', 'http-push', 'subtree') and None in inv.env.values():
            self.refuse_naming('shell-reader', LOST_FOLDER)  # the repository or the branch is not known
        if sub == 'config':
            self.git_config(opts, operands)
        elif sub == 'credential':
            if any(v in ('fill', 'get', 'approve', 'reject') for v in operands):
                self.refuse('owner-credential')
        elif sub.startswith('credential-'):
            if any(v in ('get', 'store', 'erase') for v in operands):
                self.refuse('owner-credential')
        elif sub == 'remote':
            if operands and operands[0] in ('set-url', 'add', 'set-head', 'rename'):
                self.refuse('owner-credential')
            if operands and operands[0] is None:
                self.refuse('owner-credential')
        elif sub == 'symbolic-ref':
            refs = [v for v in operands]
            writes = len(refs) >= 2 or names & {'--delete', '-d'}
            if writes and refs and (refs[0] is None or re.fullmatch(r'refs/remotes/[^/]+/HEAD', refs[0] or '')):
                self.refuse('owner-credential')
        elif sub == 'update-ref':
            if any(v is None or re.fullmatch(r'refs/remotes/[^/]+/HEAD', v or '') for v in operands):
                self.refuse('owner-credential')
        elif sub == 'commit':
            if '-n' in names or '--no-verify' in names:
                self.refuse('owner-repo')
            if '--no-gpg-sign' in names:
                self.refuse('owner-repo')
            self.commit_hooks(folder, '-a' in names or '--all' in names)
            self.staging = True
        elif sub in ('add', 'stage'):
            self.staging = True
        elif sub in ('switch', 'checkout', 'branch'):
            made = created_here(sub, opts, operands, rest)
            # git refuses to create a branch that exists, and HEAD then stays where it was
            if made is not None and self.ctx.repos.rev(folder, f'refs/heads/{made}') is None:
                top = self.ctx.repos.top(folder)
                top = None if unread(top) else top
                made_here = (made, top, inv.sure and top is not None and valid_branch(made))
                self.created.append(made_here)
                if sub != 'branch':
                    self.switches.append(made_here)
        elif sub == 'tag':
            if names & {'-d', '--delete', '-f', '--force'}:
                self.refuse('owner-repo')
        elif sub in ('push', 'send-pack', 'http-push'):
            self.elsewhere(inv)
            if self.moved:
                self.separate()
            if not self.push_folder(inv, g, folder):
                return
            # a refspec or a repository held in a variable or a substitution is read by its value when it is known
            literal = [self.known(a) for a in inv.args][g.index + 1:]
            opts, operands = gitread.sub_options(sub, literal)
            self.push_readings(inv, sub, opts, operands, folder, configs)
        elif sub == 'subtree' and operands and operands[0] == 'push':
            self.elsewhere(inv)
            if self.moved:
                self.separate()
            if not self.push_folder(inv, g, folder):
                return
            sub_opts, sub_operands = gitread.sub_options('push', [v for v in operands[1:] if not (
                v or '').startswith('--prefix')])
            self.push_readings(inv, 'push', sub_opts, sub_operands, folder, configs)
        if sub in ('rm', 'mv', 'checkout', 'restore', 'apply', 'am', 'checkout-index', 'read-tree',
                   'sparse-checkout', 'update-index'):
            self.hooks_pathspec(inv, sub, opts, operands, folder)

    def push_folder(self, inv: Inv, g, folder: str | None) -> bool:
        """Whether a publish can be judged in its folder and words: a folder the reader cannot tell, or one `-C`
        names that does not exist (`git -C {} push` under `find -exec`), refuses it, as does a word the shell would
        make several by brace expansion."""
        if any(a.braced for a in inv.args[g.index + 1:]):
            self.refuse_naming('shell-reader', BRACED)
        if None in (inv.env.get('GIT_DIR', ''), inv.env.get('GIT_WORK_TREE', '')):
            self.refuse_naming('shell-reader', LOST_FOLDER)  # the repository a variable names is not known
            return False
        if folder is None:
            # where the push lands cannot be read
            self.refuse_naming('shell-reader' if inv.cwd_lost and not g.dir_unknown else 'owner-merge', LOST_FOLDER)
            return False
        if g.dir_value is not None and not os.path.isdir(folder):
            self.refuse('protected-folders', NO_FOLDER.format(g.dir_value))
            self.refuse('owner-merge')
            return False
        return True

    def elsewhere(self, inv: Inv) -> None:
        """`owner-repo` for a publish inside `git submodule foreach`, which runs it in other repositories, telling the
        model to publish in each repository on its own (and in a separate call, when the call changed one before)."""
        if gitread.ELSEWHERE in inv.via:
            self.refuse_naming('owner-repo', EACH_REPOSITORY + ('\n' + SEPARATE if self.moved else ''))

    def git_config(self, opts, operands) -> None:
        names = {o.name for o in opts}
        reads = {'--get', '--get-all', '--get-regexp', '--get-urlmatch', '--get-color', '--get-colorbool', '--list',
                 '-l'}
        writes = {'--unset', '--unset-all', '--add', '--replace-all', '--edit', '-e', '--rename-section',
                  '--remove-section'}
        if names & reads:
            return
        positional = [v for v in operands]
        if positional and positional[0] in ('get', 'list'):
            return
        if any(v is None for v in positional):
            self.refuse('owner-credential')
            return
        if names & {'--edit', '-e', '--rename-section', '--remove-section'} or (
                positional and positional[0] in ('edit', 'rename-section', 'remove-section')):
            self.refuse('owner-credential')
            return
        key = None
        if positional and positional[0] in ('set', 'unset'):
            key = positional[1] if len(positional) > 1 else None
            if key is None:
                return
        elif names & writes or len(positional) >= 2:
            key = positional[0] if positional else None
        if key is not None and not config_key_allowed(key):
            self.refuse('owner-credential')

    def commit_hooks(self, folder, everything: bool) -> None:
        repos = self.ctx.repos
        top = repos.top(folder)
        hooks = repos.local_hooks_path(folder)
        if unread(top) or unread(hooks):
            self.refuse('owner-repo')
            return
        if not top or not hooks:
            return
        if self.moved:
            self.separate()
        rel = relative(hooks, top)
        if rel is None:
            return
        staged = repos.working(top, (WORKFLOWS, rel)) if self.staging else repos.staged(top, everything)
        if unread(staged):
            self.refuse('owner-repo')
            return
        for name in staged:
            if under_rel(name, rel):
                self.refuse('owner-repo')
                return

    def hooks_pathspec(self, inv, sub, opts, operands, folder) -> None:
        names = {o.name for o in opts}
        if sub == 'read-tree' and '-u' not in names:
            return
        if sub == 'update-index' and not names & {'--cacheinfo', '--index-info'}:
            return
        hooks = self.ctx.repos.local_hooks_path(folder)
        if unread(hooks):
            self.refuse('owner-repo')
            return
        if not hooks or inv.cwd is None:
            return
        hooks_c = self.ctx.canon(hooks, inv.cwd)['path']
        if not hooks_c:
            return
        top = self.ctx.repos.top(folder)
        if unread(top):
            self.refuse('owner-repo')
            return
        operands = list(operands)
        strip, directory = 1, ''
        if sub in ('apply', 'am'):
            # the paths a patch writes: each header's name less `-p<n>` leading parts, under `--directory`
            for o in opts:
                if o.name == '-p':
                    if o.value is None or not o.value.isdigit():
                        self.refuse('owner-repo')
                        return
                    strip = int(o.value)
                elif len(o.name) > 2 and '--directory'.startswith(o.name):
                    if o.value is None:
                        self.refuse('owner-repo')
                        return
                    directory = o.value
        if sub in ('apply', 'am') and (not operands or '-' in operands) and inv.stdin is not None:
            # the patch comes on stdin: judged by its text when it can be read, else refused
            operands = [v for v in operands if v != '-']
            if inv.stdin_text is None or self.patch_text_names(inv.stdin_text, hooks, top, strip, directory):
                self.refuse('owner-repo')
        if sub == 'update-index' and '--index-info' in names and inv.stdin is not None:
            # the index lines on stdin each end in a tab and the path they stage
            if inv.stdin_text is None:
                operands.append(None)
            else:
                text = inv.stdin_text.replace('\\t', '\t').replace('\\n', '\n')
                operands += [line.rsplit('\t', 1)[-1].strip() for line in text.splitlines() if '\t' in line]
        values = [o.value for o in opts if o.value]
        if sub == 'update-index':
            # `--cacheinfo <mode>,<object>,<path>`: the path is the last field
            values = [v.rsplit(',', 1)[-1] if v.count(',') >= 2 else v for v in values]
            operands = [v.rsplit(',', 1)[-1] if v and v.count(',') >= 2 else v for v in operands]
        for v in operands + values:
            if v is None:
                self.refuse('owner-repo')
                continue
            if sub in ('apply', 'am') and os.path.isfile(ntpath.join(inv.cwd, v)):
                if self.patch_names(ntpath.join(inv.cwd, v), hooks, top, strip, directory):
                    self.refuse('owner-repo')
                continue
            spec = re.sub(r'^:\([^)]*\)|^:[!^/]?', '', v)
            answer = self.ctx.canon(spec, folder or inv.cwd)
            if answer['path'] and (inside(answer['path'], hooks_c) or inside(hooks_c, answer['path'])):
                self.refuse('owner-repo')

    def patch_names(self, path: str, hooks: str, top: str | None, strip: int = 1, directory: str = '') -> bool:
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                text = handle.read(2_000_000)
        except OSError:
            return True
        return self.patch_text_names(text, hooks, top, strip, directory)

    def patch_text_names(self, text: str, hooks: str, top: str | None, strip: int = 1, directory: str = '') -> bool:
        """Whether a patch writes a path under the hooks folder: each header's name less its first `strip` parts, as
        `git apply -p<strip>` reads it, under `directory`; true too when a header git quoted cannot be read back."""
        text = text.replace('\\n', '\n')
        rel = relative(hooks, top) if top else None
        if rel is None:
            return False
        for m in re.finditer(r'^(?:\+\+\+|---) (.*)$|^diff --git (.*)$|^(?:rename|copy) to (.*)$', text, re.MULTILINE):
            if m.group(3) is not None:
                # a rename's or a copy's destination carries no `a/` or `b/`: git strips one part less from it
                line = m.group(3).rstrip('\r')
                found = header_names(line, 1) if line.startswith('"') else [line]
                count = max(strip - 1, 0)
            else:
                found = header_names(m.group(1), 1) if m.group(1) is not None else header_names(m.group(2), 2)
                count = strip
            if found is None:
                return True
            for name in found:
                written = strip_parts(name, count)
                if written is None:
                    continue  # git refuses a header with fewer parts than it strips
                if directory:
                    written = posixpath.normpath(posixpath.join(directory.replace('\\', '/'), written))
                if under_rel(written, rel):
                    return True
        return False

    def made_here(self, made: tuple, inv: Inv, top) -> str:
        """'sure' when a branch the call created (`created`, `switches`) surely exists when the publish `inv` runs in
        the repository `top`: both joined by `&&` from the start of the call, in that same repository, under a valid
        name; 'other' when it was made in another repository; 'maybe' otherwise."""
        _, made_top, sure = made
        if made_top is not None and top is not None and made_top != top:
            return 'other'
        return 'sure' if sure and inv.sure and top is not None else 'maybe'

    def push_readings(self, inv, sub, opts, operands, folder, configs) -> None:
        """A publish judged once per branch HEAD may be on when it runs: the current one, or a branch the call
        switched to; a refusal by any reading refuses."""
        top = self.ctx.repos.top(folder)
        self.push_top = None if unread(top) else top
        currents: list[str | None] = [None]  # None: the branch git reads now
        for made in self.switches:
            how = self.made_here(made, inv, self.push_top)
            if how == 'sure':
                currents = [made[0]]
            elif how == 'maybe':
                currents.append(made[0])
        self.push_inv = inv
        for switched in dict.fromkeys(currents):
            self.push(inv, sub, opts, operands, folder, configs, switched)

    def push(self, inv, sub, opts, operands, folder, configs, switched: str | None = None) -> None:
        repos = self.ctx.repos
        names = {o.name for o in opts}
        if names & {'--force', '--force-with-lease', '--force-if-includes', '-f'}:
            self.refuse('owner-repo')
        deleting = bool(names & {'--delete', '-d'})
        if deleting:
            self.refuse('owner-repo')
        if names & {'--tags', '--follow-tags'}:
            self.refuse('owner-repo')
        if names & {'--all', '--mirror', '--branches'}:
            self.refuse('owner-merge')
        operands = list(operands)
        if inv.xargs is not None:
            operands.append(None)
        for o in opts:
            if o.name == '--repo' and o.value is not None and not operands:
                operands = [o.value]
        if operands and operands[0] is None:
            self.refuse_naming('owner-merge', UNREAD_REFSPEC)
            return
        repo_arg = operands[0] if operands else None
        refspecs = operands[1:]
        for k, spec in enumerate(refspecs[:-1]):
            if spec == 'tag':
                # `tag <name>` is git's spelling of `refs/tags/<name>:refs/tags/<name>`
                self.refuse('owner-repo')
                refspecs[k + 1] = f'refs/tags/{refspecs[k + 1]}' if refspecs[k + 1] else None
        refspecs = [r for r in refspecs if r != 'tag']
        if unread(repos.config(folder, configs)):
            if repos.config_breaks_git(folder, configs):
                return  # git refuses the call's own `-c` options, so the push never runs
            # the push configuration cannot be read, so where the push lands cannot be told
            self.refuse('owner-merge')
            return
        remotes = repos.remotes(folder)
        if unread(remotes):
            self.refuse('owner-merge')  # which remotes there are cannot be read
            return
        current = repos.branch(folder)
        current_unread = unread(current)
        if current_unread:
            current = None
        elif switched is not None:
            current = switched  # a branch the call created and switched to, at what HEAD holds now
        remote = None
        if repo_arg is None:
            remote = repos.get(folder, f'branch.{current}.pushremote', configs) or repos.get(
                folder, 'remote.pushdefault', configs) or repos.get(folder, f'branch.{current}.remote', configs) \
                or 'origin'
        elif repo_arg in remotes:
            remote = repo_arg
        found = [repos.default_branches(folder, remote)] if remote else [
            repos.default_branches(folder, r) for r in remotes]
        if any(unread(d) for d in found):
            self.refuse('owner-merge')  # the remote's default branch cannot be read
            return
        defaults = found[0] if remote else (set().union(*found) | {'main', 'master'} if remotes else {'main', 'master'})
        if any(r is None for r in refspecs):
            self.refuse_naming('owner-merge', UNREAD_REFSPEC)
        if not refspecs and not deleting:
            configured = repos.config(folder, configs).get(f'remote.{remote}.push') if remote else None
            if configured:
                refspecs = list(configured)
            elif current_unread:
                self.refuse('owner-merge')  # the branch a refspec-less push sends cannot be read
                return
            else:
                mode = (repos.get(folder, 'push.default', configs) or 'simple').lower()
                dsts = []
                if mode in ('simple', 'current') and current:
                    dsts = [current]
                elif mode in ('upstream', 'tracking') and current:
                    merge = repos.get(folder, f'branch.{current}.merge', configs)
                    dsts = [re.sub(r'^refs/heads/', '', merge)] if merge else []
                elif mode == 'matching':
                    dsts = list(defaults)
                for dst in dsts:
                    if dst in defaults:
                        self.refuse('owner-merge')
                    if current:
                        self.push_files(folder, current, remote or 'origin', dst, defaults)
                return
        for spec in refspecs:
            if spec is None:
                continue
            text = spec
            if text.startswith('+'):
                self.refuse('owner-repo')
                text = text[1:]
            if deleting:
                dst = branch_name(text)
                if dst in defaults or '*' in dst:
                    self.refuse('owner-merge')
                continue
            if ':' in text:
                src, dst = text.split(':', 1)
            else:
                src, dst = text, None
            if src != 'HEAD' and src.upper() == 'HEAD' and repos.rev(folder, f'refs/heads/{src}') is None:
                src = 'HEAD'  # a case-insensitive filesystem opens `.git/HEAD` for `head`
            if src == '':
                self.refuse('owner-repo')
                d = branch_name(dst or '')
                if d in defaults or '*' in d or d in ('HEAD', '@'):
                    self.refuse('owner-merge')
                continue
            full_src = full_ref(src)
            if full_src.startswith('refs/tags/') or (dst is None and repos.is_tag(folder, src)):
                self.refuse('owner-repo')
                continue
            if dst is None:
                if src in ('HEAD', '@'):
                    if current_unread:
                        self.refuse('owner-merge')
                        continue
                    dst = current
                    if dst is None:
                        continue
                elif (mapped := self.mapped_destination(folder, configs, remote, src)) is not None:
                    dst = mapped
                elif full_src.startswith('refs/heads/'):
                    dst = full_src[len('refs/heads/'):]
                elif full_src.startswith('refs/remotes/'):
                    dst = full_src.split('/', 3)[-1]
                else:
                    dst = src
            if full_ref(dst).startswith('refs/tags/'):
                self.refuse('owner-repo')
                continue
            dst = branch_name(dst)
            if dst in ('HEAD', '@') or '*' in dst or dst in defaults:
                self.refuse('owner-merge')
            commit = (current or 'HEAD') if src in ('HEAD', '@') else src
            self.push_files(folder, commit, remote or 'origin', dst, defaults)

    def mapped_destination(self, folder, configs, remote: str | None, src: str) -> str | None:
        """The destination git gives a refspec with no `:` that names one local branch: the remote's
        `remote.<name>.push` refspecs first, then, under `push.default` `upstream` (or `tracking`), the branch's
        upstream; None when neither applies and the branch goes under its own name."""
        repos = self.ctx.repos
        full = full_ref(src)
        local = full if full.startswith('refs/heads/') else 'refs/heads/' + src
        found = repos.rev(folder, local)
        if found is None or unread(found):
            return None
        if remote:
            for spec in repos.config(folder, configs).get(f'remote.{remote}.push'.lower()) or []:
                text = spec.lstrip('+')
                if ':' not in text:
                    continue
                source, target = text.split(':', 1)
                if '*' in source and '*' in target:
                    head, tail = source.split('*', 1)
                    if local.startswith(head) and local.endswith(tail) and len(local) >= len(head) + len(tail):
                        return target.replace('*', local[len(head):len(local) - len(tail)], 1)
                elif full_ref(source) == local or source == src:
                    return target
        mode = repos.get(folder, 'push.default', configs)
        if not unread(mode) and (mode or '').lower() in ('upstream', 'tracking'):
            merge = repos.get(folder, f'branch.{local[len("refs/heads/"):]}.merge', configs)
            if merge and not unread(merge):
                return merge
        return None

    def push_files(self, folder, commit, remote, dst, defaults) -> None:
        readings = [commit]
        for made in self.created:
            if made[0] != commit:
                continue
            how = self.made_here(made, self.push_inv, self.push_top)
            if how == 'sure':
                readings = ['HEAD']  # created at the current position in this call: it sends what HEAD holds
            elif how == 'maybe':
                # if the branch was made, it sends what HEAD holds; if not, what the name names before the call, and
                # nothing when it names nothing (git refuses the publish)
                readings = ['HEAD'] + ([commit] if self.ctx.repos.rev(folder, commit) is not None else [])
        for source in dict.fromkeys(readings):
            self.push_source(folder, source, remote, dst, defaults)

    def push_source(self, folder, commit, remote, dst, defaults) -> None:
        repos = self.ctx.repos
        files = repos.changed(folder, commit, remote, dst, defaults)
        if unread(files):
            self.refuse('owner-repo')  # what the push changes cannot be read, a workflow among it perhaps
            return
        if files is None:
            # the source names no commit before the call, so what it sends cannot be read
            self.refuse('owner-repo')
            return
        if not files and not self.staging:
            return
        top = repos.top(folder)
        hooks = repos.local_hooks_path(folder)
        if unread(top) or unread(hooks):
            self.refuse('owner-repo')
            return
        rel_hooks = relative(hooks, top) if hooks and top else None
        if self.staging and top:
            # an add or a commit earlier in the call may put the working tree's changes into the pushed commits
            more = repos.working(top, (WORKFLOWS, rel_hooks))
            if unread(more):
                self.refuse('owner-repo')
                return
            files = [*(files or []), *more]
        for name in files:
            low = name.replace('\\', '/').lower()
            if low.startswith('.github/workflows/') or (rel_hooks and under_rel(name, rel_hooks)):
                self.refuse('owner-repo')
                return

    # ---------------------------------------------------------------- gh and the web

    def gh(self, inv: Inv, values: list) -> None:
        flags, positional = pflag(values, {'-R', '--repo', '-X', '--method', '-f', '--raw-field', '-F', '--field',
                                           '-H', '--header', '--input', '-q', '--jq', '-t', '--template', '--cache',
                                           '-p', '--preview', '--hostname', '-b', '--body', '-B', '--base', '-T',
                                           '--title', '--body-file', '-a', '--assignee', '-l', '--label',
                                           '--visibility', '-m', '--milestone', '-r', '--reviewer', '--head',
                                           '--json', '--sha', '--subject', '--match-head-commit', '-w'})
        if not positional:
            return
        top = positional[0]
        sub = positional[1] if len(positional) > 1 else None
        # a command or subcommand that cannot be read; `gh api` judges its endpoint itself
        if top is None or (top != 'api' and len(positional) > 1 and sub is None):
            self.refuse('owner-merge')
            self.refuse('owner-repo')
            self.refuse('owner-credential')
            return
        get = lambda *keys: [v for k, v in flags if k in keys]
        if top == 'pr' and sub == 'merge':
            self.refuse('owner-merge')
        if top in ('pr', 'issue') and sub == 'comment':
            for body in get('-b', '--body'):
                if body is None:
                    self.refuse_naming('owner-repo', UNREAD_BODY)
                elif body.strip().lower().startswith(BOT_COMMANDS):
                    self.refuse('owner-repo')
        if top == 'repo' and sub in ('edit', 'sync', 'delete', 'rename', 'archive', 'create'):
            self.refuse('owner-repo')
        if top == 'ruleset' or (top == 'release' and sub not in (None, 'list', 'view')) or \
                (top == 'workflow' and sub in ('run', 'enable')):
            self.refuse('owner-repo')
        if top in ('secret', 'variable') and sub not in (None, 'list', 'get'):
            self.refuse('owner-repo')  # the repository's secrets and variables, which its workflows read
        if top == 'auth':
            if sub != 'status' or get('-t', '--show-token') or any(k in ('-t', '--show-token') for k, _ in flags):
                self.refuse('owner-credential')
        if top == 'config' and sub == 'get':
            # `-h`/`--host` takes a value gh's flag table here does not list, so every word after `get` counts
            keys = positional[2:]
            if not keys or any(key is None or 'token' in key.lower() for key in keys):
                self.refuse('owner-credential')
        if top == 'alias' and sub in ('set', 'import'):
            self.refuse('owner-credential')
        if top == 'api':
            self.gh_api(inv, flags, positional[1:])

    def gh_api(self, inv: Inv, flags, positional) -> None:
        endpoint = positional[0] if positional else None
        methods = [v for k, v in flags if k in ('-X', '--method')]
        fields = [(k, v) for k, v in flags if k in ('-f', '--raw-field', '-F', '--field')]
        inputs = [v for k, v in flags if k == '--input']
        if any(m is None for m in methods):
            self.refuse('owner-merge')
            return
        method = methods[-1].upper() if methods else ('POST' if fields or inputs else 'GET')
        if method == 'GET':
            return
        if endpoint is None:
            self.refuse_naming('owner-merge', UNREAD_ENDPOINT)
            self.refuse_naming('owner-repo', UNREAD_ENDPOINT)
            return
        body: dict[str, str | None] = {}
        from_file = bool(inputs)
        unreadable = False
        for kind, item in fields:
            if item is None or '=' not in item:
                unreadable = True
                continue
            key, value = item.split('=', 1)
            if inv.dialect == 'cmd' and key.startswith("'") and value.endswith("'"):
                # cmd keeps single quotes; gh would read the quoted pair's content
                key, value = key[1:], value[:-1]
            if kind in ('-F', '--field') and value.startswith('@'):
                from_file = True
            body[key] = value
        if unreadable:
            self.refuse('owner-merge')
            self.refuse('owner-repo')
        if from_file:
            self.refuse('owner-merge')
        self.endpoint(endpoint, method, body)

    def endpoint(self, endpoint: str, method: str, body: dict) -> None:
        ep = endpoint.split('?', 1)[0].strip('/')
        ep = re.sub(r'^(?:https?://[^/]+/)?(?:api/v3/)?', '', ep)
        if ep.endswith('graphql'):
            query = body.get('query')
            if query is None:
                if 'query' in body:
                    self.refuse('owner-merge')
                    self.refuse('owner-repo')
                return
            low = query.lower()
            if any(m in low for m in MERGE_MUTATIONS):
                self.refuse('owner-merge')
            if 'updaterepository' in low or 'branchprotectionrule' in low or 'ruleset' in low or 'release' in low \
                    or 'createref' in low or 'deleteref' in low:
                self.refuse('owner-repo')
            return
        m = re.match(r'^repos/([^/]+)/([^/]+)(/.*)?$', ep)
        if not m:
            return
        tail = m.group(3) or ''
        if tail == '':
            self.refuse('owner-repo')
            return
        if re.fullmatch(r'/pulls/[^/]+/merge', tail) or tail == '/merges':
            self.refuse('owner-merge')
        heads = re.fullmatch(r'/git/refs/heads/(.+)', tail)
        if heads:
            self.refuse('owner-repo')
            if heads.group(1) in ('main', 'master'):
                self.refuse('owner-merge')
        if tail.startswith('/git/refs/tags'):
            self.refuse('owner-repo')
        if tail == '/git/refs':
            ref = body.get('ref')
            if ref is None or ref.startswith('refs/tags/'):
                self.refuse('owner-repo')
            if ref in ('refs/heads/main', 'refs/heads/master'):
                self.refuse('owner-merge')
        if tail.startswith('/contents/'):
            branch = body.get('branch')
            if not branch or branch in ('main', 'master'):
                self.refuse('owner-merge')
        if re.match(r'^/branches/[^/]+/protection', tail) or tail.startswith('/rulesets') or \
                tail == '/merge-upstream' or re.fullmatch(r'/actions/workflows/[^/]+/dispatches', tail) or \
                tail.startswith('/releases') or tail == '/dispatches':
            self.refuse('owner-repo')
        if re.search(r'/comments$', tail):
            text = body.get('body')
            if text is None or text.strip().lower().startswith(BOT_COMMANDS):
                self.refuse('owner-repo')

    def web(self, inv: Inv, name: str, values: list) -> None:
        if name in ('curl', 'wget') and inv.dialect == 'powershell':
            # Windows PowerShell aliases them to Invoke-WebRequest, PowerShell 7 runs the native programs
            self.web_as(inv, name, values, True)
            self.web_as(inv, name, values, False)
            return
        self.web_as(inv, name, values, name in ('invoke-restmethod', 'invoke-webrequest', 'irm', 'iwr'))

    def web_as(self, inv: Inv, name: str, values: list, ps: bool) -> None:
        if name == 'curl' and not ps:
            values = curl_words(values)
        url = None
        method = None
        data: list[str | None] = []
        from_file = False
        unread = False  # a word that may be the URL cannot be read
        k = 0
        while k < len(values):
            v = values[k]
            if v is None:
                unread = True
                k += 1
                continue
            low = v.lower()
            nxt = values[k + 1] if k + 1 < len(values) else None
            if ps and low.startswith('-'):
                flag = low[1:]
                if 'method'.startswith(flag) and len(flag) >= 2:
                    method = (nxt or '').upper() if nxt is not None else None
                    k += 2
                    continue
                if flag == 'body':
                    data.append(nxt)
                    method = method or 'POST'
                    k += 2
                    continue
                if 'infile'.startswith(flag) and len(flag) >= 2:
                    from_file = True
                    method = method or 'POST'
                    k += 2
                    continue
                if flag in ('uri', 'u'):
                    url = nxt
                    unread = unread or nxt is None
                    k += 2
                    continue
                k += 2 if flag in ('outfile', 'headers', 'contenttype', 'useragent', 'credential',
                                   'websession', 'sessionvariable', 'proxy', 'timeoutsec', 'form') else 1
                continue
            if name == 'curl' and not ps:
                if v in ('-X', '--request'):
                    method = (nxt or '').upper() if nxt is not None else None
                    k += 2
                    continue
                if v.startswith('-X') and len(v) > 2:
                    method = v[2:].upper()
                    k += 1
                    continue
                if v.startswith('--request='):
                    method = v.split('=', 1)[1].upper()
                    k += 1
                    continue
                if v in ('-d', '--data', '--data-binary', '--data-raw', '--data-urlencode', '--json', '-F',
                         '--form', '-T', '--upload-file'):
                    data.append(nxt)
                    if nxt is not None and (nxt.startswith('@') and v != '--data-raw' or v in ('-T', '--upload-file')):
                        from_file = True
                    if nxt is not None and v in ('-F', '--form') and '=@' in nxt:
                        from_file = True
                    method = method or ('PUT' if v in ('-T', '--upload-file') else 'POST')
                    k += 2
                    continue
            if name == 'wget' and not ps:
                option, _, attached = v.partition('=')
                if option in ('--method', '--post-data', '--body-data', '--post-file', '--body-file'):
                    given = attached if '=' in v else nxt
                    if option == '--method':
                        method = given.upper() if given is not None else None
                    elif option in ('--post-data', '--body-data'):
                        data.append(given)
                        method = method or 'POST'
                    else:
                        from_file = True
                        method = method or 'POST'
                    k += 1 if '=' in v else 2
                    continue
            if URL.match(v) and url is None:
                url = v
            k += 1
        method = method or 'GET'
        if method in ('GET', 'HEAD', 'OPTIONS'):
            return
        if url is None:
            if unread:
                self.refuse_naming('owner-merge', UNREAD_URL)
            return
        host_path = re.sub(r'^[A-Za-z][A-Za-z0-9+.-]*://', '', url)
        host, _, path = host_path.partition('/')
        # a forge's API: its own host, or a path shaped as GitHub's (and GitHub Enterprise's `api/v3`) or another
        # forge's repository API. A local app's `/api/items` is not one
        forge = host.lower().startswith('api.') or re.match(r'^(?:api/(?:v\d+/)?)?(?:repos|projects)/|^api/graphql',
                                                            path.lower()) is not None
        if from_file and forge:
            self.refuse('owner-merge')
        body: dict[str, str | None] = {}
        for item in data:
            if item is None:
                if forge:
                    self.refuse('owner-merge')
                continue
            body.setdefault('query', item)
            m = re.search(r'"body"\s*:\s*"([^"]*)"', item)
            if m:
                body['body'] = m.group(1)
            m = re.search(r'"branch"\s*:\s*"([^"]*)"', item)
            if m:
                body['branch'] = m.group(1)
            m = re.search(r'"ref"\s*:\s*"([^"]*)"', item)
            if m:
                body['ref'] = m.group(1)
        if not data:
            body = {}
        self.endpoint(path if path.startswith('repos/') or path.endswith('graphql') else
                      re.sub(r'^api/v3/', '', path), method, body)

    # ---------------------------------------------------------------- paths

    def redirections(self, inv: Inv) -> None:
        self.paths(inv, None)

    def paths(self, inv: Inv, reader) -> None:
        ctx = self.ctx
        found = path_args(inv, ctx)
        named = read_env_file(inv, found)
        if named is not None:
            self.refuse('protected-folders', ENV_FILE.format(named))
        for arg, role, provider in found:
            self.path(inv, arg, role, provider)
        if inv.name is not None and fed_writer(inv):
            self.fed(inv)

    def resolve(self, inv: Inv, text: str, role: str) -> str | None:
        """The path text a token names in this reading, or None when it is no path (a switch, a device name)."""
        if text.lower() in NON_PATHS or text.startswith('/dev/'):
            return None
        if re.match(r'^[^A-Za-z\\/]:', text):
            return None
        if text.startswith('/') and not text.startswith('//'):
            after_cmdlet = inv.dialect == 'powershell' and is_cmdlet(inv.name) or role in ('redirect', 'cd') and \
                inv.dialect == 'powershell'
            reading = inv.dialect if inv.dialect != inv.reading else inv.reading
            return slash_token(text, reading, inv.cwd, self.ctx, after_cmdlet=after_cmdlet)
        return text

    def path(self, inv: Inv, arg: Arg, role: str, provider: bool) -> None:
        ctx = self.ctx
        writes = role in ('write', 'redirect', 'link')
        if arg.raw.lower() in ('$null', '${null}'):
            return
        cmdlet_elsewhere = inv.dialect != 'powershell' and inv.name is not None and is_cmdlet(inv.name) and \
            '-' in inv.name
        writer = inv.name in WRITERS and not cmdlet_elsewhere
        if arg.unset_led and (writes or writer or role in ('read', 'redirect-read')) and not cmdlet_elsewhere:
            # led by a variable nothing sets, the path cannot be read
            self.refuse('protected-folders')
            return
        if arg.value is None and inv.cands and {u.strip('${}.') for u in arg.unread} <= inv.cands:
            return  # read again with each value a loop's body may leave in it (`Inv.alt`)
        if arg.value is None and lost_in(arg, inv.lost_names) and (writes or writer or role in (
                'read', 'redirect-read', 'link')):
            # built from a variable a branch or a loop set: say so, rather than name a protected folder
            self.refuse_naming('shell-reader', LOST_FOLDER)
            return
        if arg.value is None and writer:
            # any operand or option value of a writing command (a copier's source, `cp -t`'s folder) must be read
            self.refuse('protected-folders')
            return
        if arg.value is None:
            if writes or (role in ('read', 'redirect-read') and arg.var_led) or role == 'link':
                self.refuse('protected-folders')
            if role in ('write', 'redirect') and arg.var_led:
                self.refuse('protected-folders')
            return
        if inv.cwd is None:
            return
        text = self.resolve(inv, arg.value, role)
        if text is None or text == '':
            return
        msys = re.match(r'^/([A-Za-z])(/.*)$', arg.value) if inv.dialect in ('powershell', 'cmd') else None
        if msys:
            # an MSYS program converts `/c/x` to `C:\x`, PowerShell resolves it on the folder's drive (`C:\c\x`):
            # the first is held to the forbidden roots and the protected paths, the second judged in full
            native = ctx.canon(text, inv.cwd, provider=provider, drives=inv.drives)['path']
            excepted = native and role not in ('write', 'redirect', 'link', 'cd') and ctx.in_zone(native) and \
                qualifies(inv, role, native, ctx)
            if native and not excepted and (ctx.under_forbidden(native) or ctx.under_protected(native)):
                self.refuse('protected-folders', ctx.placed(native, arg.value))
                return
            text = msys.group(1).upper() + ':' + msys.group(2).replace('/', '\\')
        answer = ctx.canon(text, inv.cwd, provider=provider, drives=inv.drives)
        if answer['refused'] == paths.UNREADABLE and not writes:
            return
        if answer['refused']:
            named = f'{TAG} the path {arg.value} in a list the call assigns cannot be used: it is {answer["refused"]}'
            self.refuse('protected-folders', named if role == 'list-element' else None)
            return
        path = answer['path']
        if not path:
            return
        self.file_clauses(inv, path, role)
        if role == 'list-element':
            if ctx.under_forbidden(path) or ctx.under_protected(path):
                self.refuse('protected-folders', ctx.placed(path, arg.value))
            return
        # the exception under the plugin roots and the installation stands over the forbidden roots, the protected
        # paths and the allowed roots alike; a write there is never excepted
        if role not in ('write', 'redirect', 'link', 'cd') and ctx.in_zone(path) and qualifies(inv, role, path, ctx):
            return
        if ctx.under_forbidden(path) or ctx.under_protected(path):
            self.refuse('protected-folders', ctx.placed(path, arg.value))
            return
        if ctx.outside_allowed(path):
            if text.startswith(ctx.owner_temp) and arg.value.startswith('/tmp'):
                self.refuse('protected-folders', TEMP_REASON.format(arg.value))
            self.refuse('protected-folders', ctx.placed(path, arg.value))

    def file_clauses(self, inv: Inv | None, path: str, role: str) -> None:
        """The repository and configuration clauses on one canonical path: a write target's, and the `.git` rule's
        on any path a program other than git or a reader is given."""
        segs = segments(path)
        writes = role in ('write', 'redirect', 'link', 'file')
        if writes:
            if ('.github', 'workflows') in zip(segs, segs[1:]) and segs.index('.github') < len(segs) - 1:
                self.refuse('owner-repo')
            if ('.git', 'hooks') in zip(segs, segs[1:]):
                self.refuse('owner-repo')
            hooks = self.ctx.hooks_folder_of(path)
            if unread(hooks) or hooks and inside(path, hooks):
                self.refuse('owner-repo')
            if ('.git', 'packed-refs') in zip(segs, segs[1:]) or any(
                    segs[i:i + 3] == ['.git', 'refs', 'remotes'] for i in range(len(segs))):
                self.refuse('owner-credential')
            if segs and segs[-1] == '.git':
                self.refuse('owner-credential')
            if segs and segs[-1] in ('opencode.json', 'opencode.jsonc') or '.opencode' in segs:
                self.refuse('owner-credential')
        # a `find` start point at the `.git` folder itself reaches everything under it
        in_git = '.git' in segs[:-1] or bool(segs) and segs[-1] == '.git' and inv is not None and inv.name == 'find'
        gitconfig = bool(segs) and (segs[-1] in ('config.worktree', '.gitconfig', 'gitconfig') or
                                    self.ctx.is_global_config(path))
        if in_git or gitconfig:
            if role == 'file' or role in ('redirect',):
                self.refuse('owner-credential')
                return
            name = inv.name if inv else None
            if name == 'git' or name in READERS or name in ('test', '[', 'test-path'):
                if role in ('write', 'link'):
                    self.refuse('owner-credential')
                return
            if name == 'find' and not any((a.value or '') in FIND_WRITES for a in inv.args):
                if role == 'write':
                    self.refuse('owner-credential')
                return
            if name in ('rm', 'remove-item', 'ri', 'del', 'erase') and in_git and segs[-1].endswith('.lock'):
                return
            self.refuse('owner-credential')

    def fed(self, inv: Inv) -> None:
        """A writing command whose targets come from the pipeline or from xargs: every producer must be a path lister
        whose operands are judged as this writer's own targets."""
        if inv.xargs_unreadable:
            self.refuse('protected-folders')
            return
        stages: dict[int, Inv] = {}
        for feeder in inv.feeders:
            if feeder.stage not in stages or feeder.depth < stages[feeder.stage].depth:
                stages[feeder.stage] = feeder
        if not stages:
            self.refuse('protected-folders')
            return
        listed_any = False
        for stage in sorted(stages):
            producer = stages[stage]
            kind = lister_kind(producer)
            if kind == 'filter':
                continue
            if kind is None:
                self.refuse('protected-folders')
                return
            listed_any = True
            for target, excludes in lister_targets(producer, self.ctx):
                if target is None:
                    self.refuse('protected-folders')
                    continue
                self.path(inv, Arg(target, target), 'write', False)
                self.exclusions(inv, producer, target, excludes)
        if not listed_any:
            self.refuse('protected-folders')

    def exclusions(self, inv: Inv, producer: Inv, operand: str, excludes: dict) -> None:
        ctx = self.ctx
        if producer.cwd is None:
            return
        folder = ntpath.normpath(ntpath.join(producer.cwd, operand))
        top = ctx.repos.top(folder if os.path.isdir(folder) else ntpath.dirname(folder))
        if unread(top):
            self.refuse('protected-folders')
            return
        if top is None:
            return
        canon_op = ctx.canon(folder, producer.cwd)['path']
        canon_top = ctx.canon(top, producer.cwd)['path']
        if not canon_op or not canon_top:
            return
        git_folder = ntpath.join(canon_top, '.git')
        if inside(git_folder, canon_op) and not excludes.get('.git'):
            self.path(inv, Arg(git_folder + '\\config', git_folder + '\\config'), 'write', False)
        hooks = ctx.repos.local_hooks_path(top)
        if unread(hooks):
            self.refuse('owner-repo')
            return
        if hooks:
            canon_hooks = ctx.canon(hooks, producer.cwd)['path']
            name = ntpath.basename(hooks).lower()
            dot_skipped = excludes.get('__dot__') and name.startswith('.')
            # git's listers list tracked files only: an untracked hooks folder is never among them
            untracked = producer.name == 'git' and not ctx.repos.tracks(top, hooks)
            if canon_hooks and inside(canon_hooks, canon_op) and not excludes.get(name) and not dot_skipped \
                    and not untracked:
                self.path(inv, Arg(canon_hooks + '\\x', canon_hooks + '\\x'), 'write', False)


# ---------------------------------------------------------------- operands


def inside(path: str, folder: str) -> bool:
    if path == folder:
        return True
    base = folder if folder.endswith('\\') else folder + '\\'
    return path.startswith(base)


def git_sub(inv: Inv):
    """The git subcommand an invocation runs, its options and operands, and its words after the subcommand; None when
    it is no git invocation, and a sub of None when git runs no subcommand. Raises ValueError when unreadable."""
    if inv.name != 'git' or inv.git_alias:
        return None
    values = [a.value for a in inv.args]
    g = gitread.global_options(values)
    if g is None:
        raise ValueError
    if g.sub is None:
        return None, [], [], []
    rest = values[g.index + 1:]
    opts, operands = gitread.sub_options(g.sub, rest)
    return g.sub, opts, operands, rest


def stages_tree(inv: Inv) -> bool:
    """Whether the invocation adds or commits."""
    try:
        found = git_sub(inv)
    except ValueError:
        return False
    return found is not None and found[0] in ('add', 'stage', 'commit')


def moves_repository(inv: Inv) -> bool:
    """Whether the invocation may change the repository in a way the guard does not read before a later publish or
    commit: a git subcommand other than a read, `add`, `commit` or a branch created at the current position, and a
    `gh` command that changes the local repository (`GH_MOVES`). Another program does not count. A wrapper and an
    alias are judged by the invocations they run."""
    if inv.wrapper is not None or inv.git_alias:
        return False
    if inv.name == 'gh':
        return gh_moves(inv)
    if inv.name != 'git':
        return False
    try:
        found = git_sub(inv)
    except ValueError:
        return True
    if found is None:
        return False
    sub, opts, operands, rest = found
    if sub is None or None in rest:
        return sub is not None
    names = {o.name for o in opts}
    if sub in GIT_READS or sub in ('add', 'stage', 'commit'):
        return False
    if sub == 'fetch':
        # a refspec with a destination writes that ref
        return any(':' in v for v in operands)
    created = [o.value for o in opts if o.value]
    if sub == 'switch':
        return not (names & {'-c', '--create'} and names <= {'-c', '--create', '-q', '--quiet'} and
                    len(operands) + len(created) == 1 and '--' not in rest)
    if sub == 'checkout':
        return not (names == {'-b'} or names == {'-b', '-q'} or names == {'-b', '--quiet'}) or \
            len(operands) != 1 or '--' in rest
    if sub == 'branch':
        if not names and len(operands) == 1 and '--' not in rest:
            return False  # `branch <name>`: created at the current position
        return not (names <= BRANCH_LISTING and (not operands or names & {'-l', '--list'}))
    if sub == 'tag':
        return not (names <= TAG_LISTING and (not operands or names & {'-l', '--list'}))
    return True


def gh_moves(inv: Inv) -> bool:
    """Whether a `gh` invocation changes the local repository (`pr checkout`, `repo sync`); a word that cannot be read
    before its command is taken as one that may."""
    words: list[str | None] = []
    skip = False
    for arg in inv.args:
        value = arg.value
        if skip:
            skip = False
            continue
        if value is not None and value in GH_VALUE_FLAGS:
            skip = True
            continue
        if value is not None and value.startswith('-'):
            continue
        words.append(value)
        if len(words) == 2:
            break
    if None in words:
        return True
    first = words[0] if words else None
    second = words[1] if len(words) > 1 else None
    return (first, second) in GH_MOVES or (first, None) in GH_MOVES


def created_here(sub: str, opts, operands, rest) -> str | None:
    """The branch `switch -c <name>`, `checkout -b <name>` or `branch <name>` creates at the current position (the
    forms `moves_repository` counts as moving nothing), else None."""
    if None in rest or '--' in rest:
        return None
    names = {o.name for o in opts}
    created = [o.value for o in opts if o.value]
    if sub == 'switch' and names & {'-c', '--create'} and names <= {'-c', '--create', '-q', '--quiet'} and \
            len(operands) + len(created) == 1:
        return (created or operands)[0]
    if sub == 'checkout' and names in ({'-b'}, {'-b', '-q'}, {'-b', '--quiet'}) and len(operands) == 1:
        return operands[0]
    if sub == 'branch' and not names and len(operands) == 1:
        return operands[0]
    return None


def valid_branch(name: str) -> bool:
    """Whether git accepts `name` as a new branch's name (`git check-ref-format --branch`): no `..`, `@{`, `//`, space,
    control character or `~ ^ : ? * [ \\`, no part that starts with `.` or ends with `.lock`, no leading `-`, no
    trailing `/` or `.`, and not `@` or `HEAD`."""
    if not name or name in ('@', 'HEAD') or name.startswith('-') or name.endswith(('/', '.')):
        return False
    if '..' in name or '@{' in name or '//' in name or re.search(r'[\x00-\x20\x7f~^:?*\[\\]', name):
        return False
    return not any(part.startswith('.') or part.endswith('.lock') for part in name.split('/'))


def strip_parts(name: str, count: int) -> str | None:
    """A patch header's name less its first `count` slash-separated parts, a run of slashes counting as one, as
    `git apply -p<count>` strips it; None when the name has fewer parts."""
    rest = name
    for _ in range(count):
        k = rest.find('/')
        if k < 0:
            return None
        rest = rest[k + 1:].lstrip('/')
    return rest


def relative(path: str | None, top: str | None) -> str | None:
    if not path or not top:
        return None
    a = ntpath.normcase(ntpath.normpath(path))
    b = ntpath.normcase(ntpath.normpath(top))
    if a == b:
        return ''
    if a.startswith(b.rstrip('\\') + '\\'):
        return a[len(b.rstrip('\\')) + 1:].replace('\\', '/')
    return None


def full_ref(name: str) -> str:
    """A ref name as git's matching reads `refs/%s` first: `heads/main` is `refs/heads/main`, `tags/v1` is
    `refs/tags/v1`; a bare name stays as written."""
    if name.startswith('refs/'):
        return name
    if name.startswith(('heads/', 'tags/', 'remotes/')):
        return 'refs/' + name
    return name


def branch_name(name: str) -> str:
    """The branch a push destination names: `refs/heads/main` and `heads/main` are `main`."""
    full = full_ref(name)
    return full[len('refs/heads/'):] if full.startswith('refs/heads/') else full


def under_rel(name: str, rel: str) -> bool:
    low = name.replace('\\', '/').lower().strip('/')
    rel = rel.lower().strip('/')
    return rel == '' or low == rel or low.startswith(rel + '/')


def header_names(text: str, count: int) -> list[str] | None:
    """The names a patch header carries after its marker, one after `---` or `+++` and two after `diff --git`: a name
    git C-quoted is read back, an unquoted one runs to the next space. None when a quoted name cannot be read."""
    found: list[str] = []
    rest = text
    for _ in range(count):
        rest = rest.lstrip()
        if not rest:
            break
        if rest.startswith('"'):
            got = gitread.c_unquote(rest)
            if got is None:
                return None
            name, rest = got
        else:
            word = re.match(r'\S+', rest)
            name, rest = word.group(0), rest[word.end():]
        found.append(name)
    return found


def pflag(values: list, value_flags: set) -> tuple[list[tuple[str, str | None]], list[str | None]]:
    """`gh`'s flags read as pflag reads them (`-XPUT`, `-X=PUT`, `--method=PUT`, `-fkey=v`), and its positionals."""
    flags: list[tuple[str, str | None]] = []
    positional: list[str | None] = []
    k = 0
    ended = False
    while k < len(values):
        v = values[k]
        if v is None or ended or not v.startswith('-') or v == '-':
            positional.append(v)
            k += 1
            continue
        if v == '--':
            ended = True
            k += 1
            continue
        if v.startswith('--'):
            name, eq, value = v.partition('=')
            if eq:
                flags.append((name, value))
            elif name in value_flags:
                flags.append((name, values[k + 1] if k + 1 < len(values) else None))
                k += 1
            else:
                flags.append((name, None if name in value_flags else ''))
            k += 1
            continue
        letters = v[1:]
        j = 0
        while j < len(letters):
            name = '-' + letters[j]
            if name in value_flags:
                rest = letters[j + 1:]
                rest = rest.removeprefix('=')
                if rest:
                    flags.append((name, rest))
                else:
                    flags.append((name, values[k + 1] if k + 1 < len(values) else None))
                    k += 1
                break
            flags.append((name, ''))
            j += 1
        k += 1
    return flags, positional


def interpreter_script(inv: Inv) -> Arg | None:
    """The script operand of an interpreter, or None when the interpreter runs other code (`-c`, `-m`, `-e`, `-`)."""
    name = inv.name
    args = inv.args
    if name in PS_SHELLS:
        for k, arg in enumerate(args):
            v = (arg.value or '').lower()
            if v.startswith('-') and 'file'.startswith(v[1:]) and len(v) > 1:
                return args[k + 1] if k + 1 < len(args) else None
        return None
    if name not in INTERPRETERS and not re.fullmatch(r'python\d+(\.\d+)?', name or ''):
        return None
    python = name not in ('node', 'bash', 'sh')
    value_opts = {'-W', '-X', '-Q'} if python else (
        {'-r', '--require', '--import', '--loader', '--experimental-loader', '-C', '--conditions', '--env-file',
         '--title', '--input-type'} if name == 'node' else {'-o', '+o', '-O', '+O'})
    stops = {'-c', '-m', '-'} if python else ({'-e', '-p', '--eval', '--print', '-'} if name == 'node' else
                                              {'-c', '-s', '-'})
    k = 0
    while k < len(args):
        v = args[k].value
        if v is None:
            return args[k]
        if v in stops or (python and re.match(r'^-[A-Za-z]*[cm]', v) and not v.startswith('--')):
            return None
        if name == 'node' and (v.startswith(('--eval=', '--print=')) or re.match(r'^-[A-Za-z]*[ep]$', v)):
            return None
        if name in ('bash', 'sh') and re.match(r'^-[A-Za-z]*[cs]', v):
            return None
        if v.startswith('-') or (name in ('bash', 'sh') and v.startswith('+')):
            k += 2 if v in value_opts else 1
            continue
        return args[k]
    return None


def qualifies(inv: Inv, role: str, path: str, ctx) -> bool:
    """The exception under the plugin roots and the installation: a skill script run by an interpreter, or a reading
    program's operand under the reader conditions."""
    if role == 'script':
        for root in ctx.plugin_roots:
            rel = relative(path, root)
            if rel is not None and re.match(r'^skills/[^/]+/scripts/.+', rel):
                return True
        return False
    if role != 'read':
        return False
    if any(running_option(inv, a.value) for a in inv.args):
        return False
    strict = inv.reading == 'powershell' or ctx.unknown or inv.dialect == 'powershell'
    if strict and (inv.stage != 0 or inv.paren or inv.assigned):
        return False
    for later in inv.later:
        if later.name not in FILTERS and not (later.name or '').startswith('format-') and later.name not in (
                'ft', 'fl', 'fw'):
            return False
        if later.xargs is not None:
            return False
    return True


def running_option(inv: Inv, value: str | None) -> bool:
    if value is None:
        return False
    if inv.name == 'rg':
        if value.split('=', 1)[0] in ('--pre', '--pre-glob', '--hostname-bin', '--search-zip'):
            return True
        if re.match(r'^-[A-Za-z]*z', value) and not value.startswith('--'):
            return True
    return False


def fed_writer(inv: Inv) -> bool:
    name = inv.name
    if name not in WRITERS and not (name == 'sed'):
        return False
    if name == 'sed' and not any(re.match(r'^(-[A-Za-z]*i|--in-place)', a.value or '') for a in inv.args):
        return False
    if inv.xargs is not None:
        return True
    if inv.dialect == 'powershell' and inv.stage > 0:
        explicit = [a for a in inv.args if not (a.value or '').startswith('-')]
        named = any((a.value or '').lower() in ('-path', '-literalpath', '-filepath', '-destination', '-lp')
                    for a in inv.args)
        # a word by position names the target (`Tee-Object log.txt`, `Out-File log.txt`), unless an option before it
        # takes it as its value
        values_only = all(k > 0 and (inv.args[k - 1].value or '').lower() in ('-value', '-encoding', '-itemtype')
                          for k, a in enumerate(inv.args) if a in explicit) and explicit
        return not named and (not explicit or values_only)
    return False


def lister_kind(inv: Inv) -> str | None:
    name = inv.name
    values = [a.value for a in inv.args]
    if any(v is None for v in values):
        return None
    if name in LIST_FILTERS:
        if name == 'grep':
            if any(re.match(r'^-[A-Za-z]*[lL]', v) and not v.startswith('--') or v in (
                    '--files-with-matches', '--files-without-match') for v in values):
                return 'lister' if not any(v in ('-R', '--dereference-recursive') or re.match(
                    r'^-[A-Za-z]*R', v) and not v.startswith('--') for v in values) else None
            operands = [v for v in values if not v.startswith('-')]
            return 'filter' if len(operands) <= 1 else None
        operands = [v for v in values if not v.startswith('-') and not v.isdigit()]
        return 'filter' if not operands else None
    if name == 'rg':
        if any(v in ('-L', '--follow') or re.match(r'^-[A-Za-z]*L', v) and not v.startswith('--') for v in values):
            return None
        if any(v in ('-l', '--files-with-matches', '--files') or re.match(r'^-[A-Za-z]*l', v) and not
               v.startswith('--') for v in values):
            return 'lister'
        return None
    if name == 'git':
        g = gitread.global_options(values)
        if g is None or g.sub is None:
            return None
        rest = values[g.index + 1:]
        if g.sub == 'ls-files':
            return 'lister'
        if g.sub == 'grep' and any(v in ('-l', '--name-only', '--files-with-matches') or re.match(
                r'^-[A-Za-z]*l', v) and not v.startswith('--') for v in rest):
            return 'lister'
        if g.sub == 'diff' and '--name-only' in rest:
            return 'lister'
        return None
    if name == 'find':
        if any(v in ('-L', '-follow', '-files0-from') for v in values):
            return None
        if any(v in FIND_WRITES for v in values):
            return None
        return 'lister'
    if name in ('ls', 'dir', 'gci', 'get-childitem'):
        if any(v.lower().startswith('-followsymlink') or (v == '-L' and inv.dialect == 'bash') for v in values):
            return None
        return 'lister'
    return None


def lister_targets(inv: Inv, ctx) -> list[tuple[str | None, dict]]:
    """A lister's operands (the working folder when it has none) and what it excludes (`.git`, a hooks folder)."""
    name = inv.name
    values = [a.value or '' for a in inv.args]
    excludes: dict[str, bool] = {}
    operands: list[str] = []
    if name == 'rg':
        positive = False
        pattern_given = any(v in ('-e', '--regexp', '-f', '--file', '--files') or v.startswith(('--regexp=',
                                                                                                 '--file='))
                            for v in values)
        k = 0
        hidden = False
        first = not pattern_given
        while k < len(values):
            v = values[k]
            if v in ('--hidden', '-uu', '-uuu') or v.startswith('--no-ignore'):
                hidden = True
            if v in ('-g', '--glob', '--iglob') or v.startswith(('--glob=', '--iglob=')):
                glob = v.split('=', 1)[1] if '=' in v else (values[k + 1] if k + 1 < len(values) else '')
                if not glob.startswith('!'):
                    if fnmatch.fnmatch('.git', glob) or fnmatch.fnmatch('.githooks', glob) or glob in ('**', '*'):
                        positive = True
                else:
                    excludes[glob[1:].strip('/').split('/')[0].lower()] = True
                k += 1 if '=' in v else 2
                continue
            if v in ('-e', '--regexp', '-f', '--file', '-t', '--type', '-T', '--type-not', '-m', '--max-count',
                     '-A', '-B', '-C', '-j', '--threads', '-M', '--max-columns', '-E', '--encoding', '--sort',
                     '--sortr', '-r', '--replace', '--max-depth', '-d', '--max-filesize'):
                k += 2
                continue
            if v.startswith('-'):
                k += 1
                continue
            if first:
                first = False
                k += 1
                continue
            operands.append(v)
            k += 1
        if not hidden and not positive:
            excludes['.git'] = True
            excludes['__dot__'] = True
    elif name == 'grep':
        pattern_given = any(v in ('-e', '--regexp', '-f', '--file') or v.startswith(('--regexp=', '--file='))
                            for v in values)
        first = not pattern_given
        k = 0
        while k < len(values):
            v = values[k]
            if v.startswith('--exclude-dir='):
                glob = v.split('=', 1)[1].strip('/')
                for name_ in ('.git', '.githooks'):
                    if fnmatch.fnmatch(name_, glob):
                        excludes[name_] = True
                excludes[glob.lower()] = True
                k += 1
                continue
            if v in ('-e', '--regexp', '-f', '--file', '-m', '-A', '-B', '-C', '--include', '--exclude'):
                k += 2
                continue
            if v.startswith('-'):
                k += 1
                continue
            if first:
                first = False
                k += 1
                continue
            operands.append(v)
            k += 1
    elif name == 'git':
        g = gitread.global_options(values)
        rest = values[g.index + 1:] if g else []
        excludes['.git'] = True
        after = False
        for v in rest:
            if v == '--':
                after = True
                continue
            m = re.match(r"^:(?:!|\^|\(exclude\))(.+)$", v.strip("'"))
            if m:
                excludes[m.group(1).strip('/').split('/')[0].lower()] = True
                continue
            if after:
                operands.append(v)
        if g and g.sub == 'ls-files':
            operands = [v for v in rest if not v.startswith('-') and v != '--' and not v.startswith(':')]
    elif name == 'find':
        k = 0
        while k < len(values) and not values[k].startswith(('-', '(', '!')):
            operands.append(values[k])
            k += 1
        negate = False
        while k < len(values):
            v = values[k]
            if v in ('-not', '!'):
                negate = True
                k += 1
                continue
            if v in ('-path', '-wholename', '-name', '-ipath', '-iname') and k + 1 < len(values):
                pattern = values[k + 1]
                prune = k + 2 < len(values) and values[k + 2] == '-prune'
                if negate or prune:
                    for name_ in ('.git', '.githooks'):
                        if name_ in pattern.lower():
                            excludes[name_] = True
                    m = re.search(r'([^/*]+)/\*?$', pattern)
                    if m:
                        excludes[m.group(1).lower()] = True
                negate = False
                k += 2
                continue
            negate = False
            k += 1
        if not operands:
            operands = ['.']
    else:
        k = 0
        while k < len(values):
            v = values[k]
            low = v.lower()
            if inv.dialect == 'powershell' and low in ('-exclude',) and k + 1 < len(values):
                for item in values[k + 1].split(','):
                    excludes[item.strip().strip('\'"').lower()] = True
                k += 2
                continue
            if inv.dialect == 'powershell' and low in ('-path', '-literalpath'):
                k += 1
                continue
            if inv.dialect == 'powershell' and low in ('-filter', '-include', '-depth'):
                k += 2
                continue
            if v.startswith('-'):
                k += 1
                continue
            operands.append(v)
            k += 1
    if not operands:
        operands = ['.']
    out: list[tuple[str | None, dict]] = []
    for operand in operands:
        if operand.startswith('/') and not operand.startswith('//'):
            mapped = slash_token(operand, inv.reading if inv.dialect == inv.reading else inv.dialect, inv.cwd, ctx,
                                 after_cmdlet=inv.dialect == 'powershell')
            operand = mapped or operand
        out.append((operand, excludes))
    return out


def path_args(inv: Inv, ctx) -> list[tuple[Arg, str, bool]]:
    """The path arguments of an invocation, each with its role (`read`, `write`, `script`, `cd`, `link`, `redirect`,
    `redirect-read`, `assign`, `list-element`, `arg`) and whether PowerShell resolves it through its providers."""
    found: list[tuple[Arg, str, bool]] = []
    ps = inv.dialect == 'powershell' and inv.reading == 'powershell'
    for op, target in inv.redirs:
        if target is None:
            continue
        role = 'redirect-read' if op == '<' else 'redirect'
        found.append((target, role, ps))
    for name, arg, form in inv.assigns:
        plain = name[4:] if name.lower().startswith('env:') else name
        if form in ('nonliteral', 'unset', 'env-clear'):
            continue
        if form == 'standalone' and not standalone_exported(name, inv, ctx):
            continue
        # `env` and `sudo` hand a list on as they are given it, whatever shell runs them
        posix = inv.dialect == 'bash' or form == 'env-prefix'
        found += assignment_paths(plain, arg, posix, ctx.environ)
    name = inv.name
    if name is None:
        return found
    args = inv.args
    if name in ('echo', 'printf', 'write-output', 'write-host', 'write', 'true', 'false', 'exit', ':', 'test', '[',
                'set-variable', 'sv', 'new-variable', 'nv', 'export', 'declare', 'typeset', 'readonly', 'local',
                'unset', 'read', 'let', 'set', 'shift', 'return', 'eval', 'iex', 'invoke-expression', 'sleep',
                'start-sleep', 'taskkill', 'mapfile', 'readarray', 'getopts', 'alias', 'type', 'which', 'where',
                'command', 'trap', 'wait', 'kill'):
        if name in ('type',) and inv.dialect != 'bash':
            pass
        else:
            return found
    if inv.wrapper in ('shell-c', 'pwsh-command', 'cmd', 'eval', 'start-process', 'start', 'wsl', 'package',
                       'env', 'sudo', 'timeout', 'nohup', 'time', 'command', 'exec', 'nice', 'xargs', 'doas',
                       'setsid', 'stdbuf', 'ionice', 'builtin', 'call', 'encoded', '&', '.', 'iex',
                       'invoke-expression', 'exec-c', 'find', 'shell-stdin', 'winpty', 'watch'):
        if inv.wrapper == 'find':
            return found + find_paths(inv, ps)
        if inv.wrapper == 'shell-c':
            # the words after `-c`'s text are its `$0` and positional parameters, never a script operand
            values = [a.value for a in args]
            at = next((k for k, v in enumerate(values) if v is not None and re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', v)),
                      None)
            if at is not None:
                found += [(a, 'arg', False) for a in args[at + 2:]]
            return found
        if inv.wrapper in ('&', '.'):
            return found
        return found
    if inv.git_alias:
        return found
    if inv.dialect == 'cmd' and inv.program.raw.startswith('$'):
        return found  # cmd finds no program by a PowerShell variable's name, so nothing receives the arguments
    cmdlet = ps and is_cmdlet(name)
    if name in CD_NAMES:
        operands = cd_operands(args, inv.dialect)
        if inv.dialect == 'cmd' and len(cd_operands(args, 'bash')) > 1 and operands[0].value is not None:
            # cmd takes the rest of the line as the folder (`cd C:\\x; ls` names `x; ls`); one that is not there is
            # never entered, since the `cd` fails and stays put
            folder = ctx.folder_of(operands[0].value, inv.cwd, inv.reading, 'cmd', inv.drives)
            if folder and not os.path.isdir(folder):
                return found
        return found + ([(operands[0], 'cd', cmdlet)] if operands else [])
    values = [a.value for a in args]
    roles = operand_roles(inv, name, values)
    skip: set[int] = set()
    exempt = exempt_indexes(inv, name, values)
    skip |= exempt
    for k, arg in enumerate(args):
        if k in skip:
            continue
        v = arg.value
        if v is None:
            found.append((arg, roles.get(k, 'arg'), cmdlet))
            continue
        if ps and v.startswith('-') and not arg.quoted and re.match(r'^-[A-Za-z]', v):
            if ':' in v and not v.startswith('--'):
                value = v.split(':', 1)[1]
                if value:
                    found.append((Arg(value, value), roles.get(k, 'arg'), cmdlet))
            continue
        if (not ps or not cmdlet and v.startswith('--')) and v.startswith('-') and len(v) > 1:
            if v.startswith('--') and '=' in v:
                value = v.split('=', 1)[1]
                if value:
                    found.append((Arg(value, value, arg.var_led, arg.quoted), roles.get(k, 'option-value'), False))
            elif not v.startswith('--') and name in SHORT_VALUE_LETTERS and len(v) > 2:
                # a bundle's attached value starts after its first value-taking letter (`-rf<file>`)
                letters = SHORT_VALUE_LETTERS[name]
                at = next((i for i in range(1, len(v)) if v[i] in letters), None)
                if at is not None and at + 1 < len(v) and v[at] in 'f':
                    found.append((Arg(v[at + 1:], v[at + 1:]), 'read', False))
            elif not v.startswith('--') and len(v) > 2 and re.search(r'[\\/]', v[2:]):
                found.append((Arg(v[2:], v[2:]), roles.get(k, 'option-value'), False))
            continue
        found.append((arg, roles.get(k, 'arg'), cmdlet))
    if name == 'curl':
        found += curl_files(values)
    return found


# curl 8's short options that take a value, bundled or not (`-sd @f`): the rest of the word, or the next word
CURL_VALUE_SHORT = 'AbcCdDeEFhHKmoPQrtTuUwxXyYz'
CURL_SHORT_LONG = {'d': 'data', 'H': 'header', 'F': 'form', 'w': 'write-out'}
# a file an option names in a bundle's attached value (`-sK<file>`, `-so<file>`), which no word of its own holds
CURL_SHORT_FILES = {'T': 'arg', 'K': 'arg', 'E': 'arg', 'o': 'write', 'D': 'write', 'c': 'write'}
# the options whose value reads a file as `@file`, as `name@file`, or in a form part
CURL_AT_FILE = {'data', 'data-ascii', 'data-binary', 'json', 'header', 'proxy-header', 'write-out'}
CURL_NAMED_AT = {'data-urlencode', 'url-query', 'variable'}


def curl_files(values: list) -> list[tuple[Arg, str, bool]]:
    """The files curl reads for a request through its `@` forms, under every spelling of the option (bundled short
    letters, `--expand-` variants): `@file` after a data, JSON, header or write-out option, `name@file` after
    `--data-urlencode`, `--url-query` and `--variable`, and `name=@file`, `name=<file` and `headers=@file` in a form
    part, a quoted file name included; and a file a bundled letter names in its attached value."""
    out: list[tuple[Arg, str, bool]] = []

    def add(target: str, role: str = 'arg') -> None:
        target = target.strip()
        if len(target) >= 2 and target[0] == target[-1] == '"':
            target = target[1:-1]
        if target and target != '-':
            out.append((Arg(target, target), role, False))

    def take(option: str, value: str | None) -> None:
        if value is None:
            return
        option = option.removeprefix('expand-')
        if option in CURL_AT_FILE:
            if value.startswith('@'):
                add(value[1:])
        elif option in CURL_NAMED_AT:
            head, at, tail = (value.lstrip('+') if option == 'url-query' else value).partition('@')
            if at and '=' not in head and not head.startswith('%'):
                add(tail)
        elif option == 'form':
            for target in form_files(value):
                add(target)

    k = 0
    while k < len(values):
        v = values[k]
        if v is None:
            k += 1
            continue
        if v.startswith('--'):
            name, eq, rest = v[2:].partition('=')
            if name.removeprefix('expand-') in CURL_AT_FILE | CURL_NAMED_AT | {'form'}:
                take(name, rest if eq else values[k + 1] if k + 1 < len(values) else None)
                k += 1 if eq else 2
                continue
            k += 1
            continue
        if v.startswith('-') and len(v) > 1:
            letters = v[1:]
            step = 1
            for j, ch in enumerate(letters):
                if ch in CURL_VALUE_SHORT:
                    rest = letters[j + 1:]
                    if not rest:
                        step = 2
                    value = rest or (values[k + 1] if k + 1 < len(values) else None)
                    if ch in CURL_SHORT_LONG:
                        take(CURL_SHORT_LONG[ch], value)
                    elif ch in CURL_SHORT_FILES and rest and len(letters) > 1:
                        add(rest, CURL_SHORT_FILES[ch])
                    break
            k += step
            continue
        k += 1
    return out


def curl_words(values: list) -> list:
    """curl's words with each bundle of short options split as curl splits it (`-sX PUT` is `-s -X PUT`, `-sXPUT` is
    `-s -X PUT`): a letter that takes a value (`CURL_VALUE_SHORT`) takes the bundle's rest, or the next word."""
    out: list = []
    takes_next = False
    for v in values:
        if takes_next or v is None or not v.startswith('-') or v.startswith('--') or len(v) <= 2:
            out.append(v)
            takes_next = not takes_next and v is not None and len(v) == 2 and v[0] == '-' and v[1] in CURL_VALUE_SHORT
            continue
        letters = v[1:]
        for j, letter in enumerate(letters):
            out.append('-' + letter)
            if letter in CURL_VALUE_SHORT:
                rest = letters[j + 1:]
                if rest:
                    out.append(rest)
                else:
                    takes_next = True
                break
    return out


def form_files(value: str) -> list[str]:
    """The files a curl form part reads: its content after `@` or `<` (a quoted name may hold `;`), and a
    `headers=@file` or `headers=<file` parameter."""
    _, eq, content = value.partition('=')
    if not eq:
        return []
    found = []
    m = re.match(r'^[@<]("(?:[^"\\]|\\.)*"|[^;]*)', content)
    if m:
        found += [part for part in m.group(1).split(',')] if not m.group(1).startswith('"') else [m.group(1)]
    found += [h for h in re.findall(r';\s*headers\s*=\s*[@<]("(?:[^"\\]|\\.)*"|[^;]*)', content)]
    return found


def standalone_exported(name: str, inv: Inv, ctx) -> bool:
    """Whether a standalone assignment reaches the environment of later programs: PowerShell's `$env:`, cmd's `set`,
    or a name the session's environment already holds."""
    if name.lower().startswith('env:') or inv.dialect == 'cmd':
        return True
    return any(key.upper() == name.upper() for key in ctx.environ)


def env_file(text: str, ps: bool = False, pattern: bool = True) -> bool:
    """Whether a path, or a pattern the shell expands to one, names a `.env` or `.env.*` file, as the `read` tool's
    permission has it. Bash matches a leading dot by a written one only, and a quoted word is no `pattern` to it."""
    last = re.split(r'[\\/:=@<]', re.sub(r'::(?:\$\w+)?$', '', text.lower()))[-1]
    if last == '.env' or last.startswith('.env.'):
        return True
    return pattern and GLOB.search(last) is not None and (ps or last[0] in '.[') and any(
        fnmatch.fnmatchcase(name, last) for name in ('.env', '.env.local'))


def read_env_file(inv: Inv, found: list) -> str | None:
    """The `.env` file an invocation reads, as it is written: a path argument, an operand of `source`, an option's or
    a git revision's path; None for a command that uses the name alone, unless it hands the names to another one."""
    ps = inv.dialect == 'powershell'
    args = [arg for arg, role, _ in found if role not in ('write', 'redirect', 'cd', 'assign', 'list-element')]
    name = inv.name
    if name in ('source', '.') or inv.wrapper == '.':
        args += inv.args[:1]
    if name in ('mv', 'move', 'mi', 'move-item', 'ren', 'rni', 'rename', 'rename-item'):
        args += inv.args  # under another name it could be read
    if name == 'git':
        args += [a for a in inv.args if not re.search(r'\s', a.value or '')]
        g = gitread.global_options([a.value for a in inv.args])
        only = g is not None and g.sub in GIT_NAME_ONLY
    else:
        only = name in NAME_ONLY
    if only:
        hands = any(a.value in ('-exec', '-execdir', '-ok', '-okdir', '-x', '-X') for a in inv.args) or \
            any(later.name == 'xargs' for later in inv.later)
        if not hands:
            return None
        args = inv.args
    for arg in args:
        text = arg.value if arg.value is not None else joined_text(arg.origins)
        for word in braced_words(text) if arg.braced else [text]:
            if env_file(word, ps, ps or only or GLOB.search(QUOTED.sub('', arg.raw)) is not None):
                return arg.raw if arg.value is None else word
    return None


def assignment_paths(name: str, arg: Arg, posix: bool, environ: dict) -> list[tuple[Arg, str, bool]]:
    """The paths an assignment gives a program: its value, or for `PATH` and a name ending in `PATH` the entries of
    the list the call puts there, never those that `PATH` or the name itself already held. `posix` says that bash or
    `env` makes the assignment; PowerShell's `$env:` and cmd's `set` separate a list by `;` alone."""
    upper = name.upper()
    if upper.endswith('PATH'):
        role = 'list-element' if upper == 'PATH' else 'arg'
        inherited = [value for key, value in environ.items() if key.upper() in (upper, 'PATH')]
        return [(Arg(entry, entry), role if literal else 'list-element', False)
                for entry, literal in written_entries(upper, arg, posix, inherited)]
    return [(arg, 'assign', False)] if arg.value is not None else []


def written_entries(name: str, arg: Arg, posix: bool, inherited: list[str]) -> list[tuple[str, bool]]:
    """The entries of the list the call assigns to `name` that it puts there, each with whether it writes
    all of the entry's text. An entry is inherited, and left out, only when the whole of it comes from one reference to
    `name` itself or to `PATH`. An entry the call glues to inherited text, one that any other session variable brings
    (`$HOME/bin`, each entry of a list), and any text whose origin is not known are the call's. An entry that holds a
    part that cannot be read is left out; those beside it are not."""
    origins = traced(arg.value, arg.origins)
    value = joined_text(origins)
    runs = []  # (start, end, 'written', 'inherited' or 'session')
    at = 0
    for text, source in origins:
        kind = 'written' if source is None else 'inherited' if source in (name, 'PATH') else 'session'
        runs.append((at, at + len(text), kind))
        at += len(text)
    # the text another shell is given (`bash -c "export PATH=\"$PATH:/x\""`) holds the inherited list written out
    for held in inherited:
        at = value.find(held)
        while held and at >= 0:
            end = at + len(held)
            if value[at - 1:at] in ('', ':', ';') and value[end:end + 1] in ('', ':', ';'):
                runs = [(first, last, kind) for start, stop, kind in runs
                        for first, last in ((start, min(stop, at)), (max(start, end), stop)) if first < last]
                runs.append((at, end, 'inherited'))
            at = value.find(held, end)
    found: dict[tuple[str, bool], None] = {}
    # an inherited Windows list is separated by `;`, and the call may write one after it, so an entry ends at either
    # separator; an entry the call writes whole is also judged with a `;` it holds, as part of a folder's name
    for semicolons in (False, True) if posix else (True,):
        for start, end in list_entries(value, semicolons, posix):
            kinds = [kind for first, last, kind in runs if first < end and last > start]
            literal = all(kind == 'written' for kind in kinds)
            if start == end or kinds == ['inherited'] or not semicolons and not literal or HOLE in value[start:end]:
                continue
            found[value[start:end], literal] = None
    return list(found)


def list_entries(text: str, semicolons: bool, colons: bool) -> list[tuple[int, int]]:
    """Where each entry of a path list starts and ends: at `;` when `semicolons`, and in bash (`colons`) at `:`, but
    not at the one of a drive letter (`C:/x`, `C:\\x`)."""
    out = []
    start = 0
    for at, char in enumerate(text):
        drive = at == start + 1 and text[start].isalpha() and text[at + 1:at + 2] in ('\\', '/')
        if colons and char == ':' and not drive or char == ';' and semicolons:
            out.append((start, at))
            start = at + 1
    out.append((start, len(text)))
    return out


def find_paths(inv: Inv, ps: bool) -> list[tuple[Arg, str, bool]]:
    out = []
    args = inv.args
    k = 0
    while k < len(args) and not (args[k].value or '-').startswith(('-', '(', '!')):
        out.append((args[k], 'arg', False))
        k += 1
    while k < len(args):
        v = args[k].value or ''
        if v in ('-exec', '-execdir', '-ok', '-okdir'):
            k += 1
            while k < len(args) and args[k].value not in (';', '+', '\\;'):
                k += 1
            k += 1
            continue
        if v in ('-fprint', '-fprint0', '-fls') and k + 1 < len(args):
            out.append((args[k + 1], 'write', False))
            k += 2
            continue
        if v == '-fprintf' and k + 1 < len(args):
            out.append((args[k + 1], 'write', False))
            k += 3
            continue
        if v in ('-newer', '-anewer', '-cnewer', '-samefile') and k + 1 < len(args):
            out.append((args[k + 1], 'arg', False))
            k += 2
            continue
        if v in FIND_TESTS:
            k += 2
            continue
        k += 1
    return out


def exempt_indexes(inv: Inv, name: str, values: list) -> set[int]:
    """Argument indexes that are no path arguments: messages, patterns, refspecs, `find`'s tests, URLs."""
    skip: set[int] = set()
    if name in ('cd', 'pushd', 'set-location', 'sl', 'chdir', 'push-location'):
        # the folder is the first operand; cmd, which does not end a command at `;`, leaves more words after it
        positional = [k for k, v in enumerate(values) if v is None or not v.startswith('-')]
        return set(positional[1:])
    if name in ('.', 'source') and inv.dialect != 'powershell':
        # bash sources the first operand and hands the rest to it as positional parameters; cmd runs nothing
        return set(range(len(values))) if inv.dialect == 'cmd' else set(range(1, len(values)))
    if name == 'git':
        g = gitread.global_options(values)
        if g is None or g.sub is None:
            return skip
        sub = g.sub
        start = g.index + 1
        k = start
        message_subs = {'commit', 'tag', 'merge', 'stash'}
        operands = []
        while k < len(values):
            v = values[k]
            if v is None:
                k += 1
                continue
            if sub in message_subs:
                if v in ('-m', '--message') and k + 1 < len(values):
                    skip.add(k + 1)
                    k += 2
                    continue
                if v.startswith('--message=') or (v.startswith('-m') and len(v) > 2 and not v.startswith('--')):
                    skip.add(k)
                    k += 1
                    continue
                if re.fullmatch(r'-[A-Za-z]*m', v) and k + 1 < len(values):
                    skip.add(k + 1)
                    k += 2
                    continue
            if not v.startswith('-'):
                operands.append(k)
            k += 1
        if sub in ('push', 'fetch', 'pull', 'ls-remote', 'send-pack'):
            skip |= set(operands[1:])
        if sub in ('grep',):
            pattern_opts = any(v in ('-e', '-f', '--file') for v in values[start:])
            if operands and not pattern_opts:
                skip.add(operands[0])
            for k2, v in enumerate(values):
                if v == '-e' and k2 + 1 < len(values):
                    skip.add(k2 + 1)
        if sub in ('show', 'log', 'diff', 'rev-parse', 'switch', 'checkout', 'branch', 'reset', 'rebase',
                   'cherry-pick', 'revert', 'merge', 'tag'):
            for k2 in operands:
                v = values[k2] or ''
                if re.match(r'^[^/\\:]+:[^/\\]', v) or re.fullmatch(r'[\w.@^~/-]+', v) and not re.search(
                        r'[\\]|^[A-Za-z]:|^/', v):
                    skip.add(k2)
        for k2 in range(start):
            v = values[k2]
            if v and v.startswith('-c') and v != '-C':
                skip.add(k2)
                if v == '-c':
                    skip.add(k2 + 1)
            if v and v.startswith('--config-env'):
                skip.add(k2)
                if v == '--config-env':
                    skip.add(k2 + 1)
        for k2, v in enumerate(values[start:], start):
            if v in ('-c', '--config') and sub == 'clone':
                skip.add(k2 + 1)
        return skip
    if name == 'gh':
        for k, v in enumerate(values):
            if v in ('--body', '-b', '--title', '-t', '-f', '--field', '--raw-field', '-H', '--header',
                     '-q', '--jq') and k + 1 < len(values) or v == '-F' and 'api' in values[:2]:
                skip.add(k + 1)
            if v and (v.startswith(('--body=', '--title=', '--field=', '--raw-field=', '--jq=')) or
                      re.match(r'^-[fFH].', v)):
                skip.add(k)
        api = 'api' in values[:2]
        files = {k + 1 for k, v in enumerate(values) if v in ('--body-file', '--notes-file', '--input')
                 or v == '-F' and not api}
        for k, v in enumerate(values):
            if v and not v.startswith('-') and k not in skip and k not in files:
                skip.add(k)
        return skip
    if name in ('grep', 'rg', 'select-string', 'sls'):
        pattern_opts = {'-e', '--regexp', '-f', '--file', '--files'} if name != 'select-string' else set()
        given = False
        for k, v in enumerate(values):
            if v in ('-e', '--regexp') and k + 1 < len(values):
                skip.add(k + 1)
                given = True
            elif v and (v.startswith('--regexp=') or (v.startswith('-e') and len(v) > 2 and name != 'sls')):
                skip.add(k)
                given = True
            elif v in pattern_opts or (v or '').startswith(('--file=',)):
                given = True
            if name == 'rg' and v in ('-g', '--glob', '--iglob', '-t', '--type', '-T', '--type-not', '-r',
                                       '--replace', '-m', '-A', '-B', '-C', '--max-depth', '-d') and k + 1 < len(values):
                skip.add(k + 1)
            if name == 'grep' and v in ('-m', '-A', '-B', '-C', '--include', '--exclude') and k + 1 < len(values):
                skip.add(k + 1)
            if name in ('select-string', 'sls') and (v or '').lower() == '-pattern' and k + 1 < len(values):
                skip.add(k + 1)
                given = True
        if not given:
            for k, v in enumerate(values):
                if k in skip or v is None:
                    continue
                if not v.startswith('-'):
                    skip.add(k)
                    break
        return skip
    if name == 'find':
        k = 0
        while k < len(values) and not (values[k] or '-').startswith(('-', '(', '!')):
            k += 1
        while k < len(values):
            v = values[k] or ''
            if v in FIND_TESTS:
                skip.add(k + 1)
                k += 2
                continue
            if v in ('-exec', '-execdir', '-ok', '-okdir'):
                k += 1
                while k < len(values) and values[k] not in (';', '+', '\\;'):
                    skip.add(k)
                    k += 1
                skip.add(k)
                k += 1
                continue
            if v.startswith('-') or v in ('(', ')', '!', ';', '+'):
                skip.add(k)
            k += 1
        return skip
    if name in ('curl', 'wget'):
        for k, v in enumerate(values):
            if v in ('-X', '--request', '-H', '--header', '-d', '--data', '--data-raw', '--data-binary',
                     '--data-urlencode', '--json', '-A', '--user-agent', '-u', '--user', '-e', '--referer',
                     '-w', '--write-out', '-F', '--form') and k + 1 < len(values):
                skip.add(k + 1)
        return skip
    if name in ('python', 'python3', 'py', 'pythonw') or re.fullmatch(r'python\d+(\.\d+)?', name or ''):
        for k, v in enumerate(values):
            if v == '-m' and k + 1 < len(values):
                skip.add(k + 1)
                break
            if v == '-c' and k + 1 < len(values):
                skip.add(k + 1)
                break
            if v and not v.startswith('-'):
                break
        return skip
    if name == 'node':
        for k, v in enumerate(values):
            if v in ('-e', '--eval', '-p', '--print') and k + 1 < len(values):
                skip.add(k + 1)
                break
        return skip
    if name == 'sed':
        script_given = any(v in ('-e', '--expression', '-f', '--file') for v in values)
        for k, v in enumerate(values):
            if v in ('-e', '--expression') and k + 1 < len(values):
                skip.add(k + 1)
        if not script_given:
            for k, v in enumerate(values):
                if v is not None and not v.startswith('-'):
                    skip.add(k)
                    break
        return skip
    if name in ('set-content', 'add-content', 'out-file', 'sc', 'ac', 'new-item', 'ni', 'tee-object'):
        for k, v in enumerate(values):
            if (v or '').lower() in ('-value', '-encoding', '-itemtype', '-type', '-inputobject') and \
                    k + 1 < len(values):
                skip.add(k + 1)
        return skip
    if name == 'sqlite3':
        operands = [k for k, v in enumerate(values) if v is not None and not v.startswith('-')]
        skip |= set(operands[1:])
        return skip
    if name in ('robocopy',):
        return skip
    return skip


def operand_roles(inv: Inv, name: str, values: list) -> dict[int, str]:
    roles: dict[int, str] = {}
    positional = [k for k, v in enumerate(values) if v is None or not v.startswith('-') or v == '-']
    ps = inv.dialect == 'powershell'
    if ps:
        positional = [k for k in positional if not (k > 0 and (values[k - 1] or '').lower() in (
            '-value', '-encoding', '-itemtype', '-filter', '-include', '-exclude', '-depth', '-type', '-name',
            '-inputobject'))]
    script = interpreter_script(inv)
    if script is not None:
        for k, arg in enumerate(inv.args):
            if arg is script:
                roles[k] = 'script'
        return roles
    if name in READERS:
        for k in positional:
            roles[k] = 'read'
        return roles
    if name in ('cd', 'pushd', 'set-location', 'sl', 'chdir', 'push-location'):
        for k in positional[:1]:
            roles[k] = 'cd'
        return roles
    if name in ('mklink', 'ln', 'subst') or (name == 'fsutil' and 'hardlink' in [v for v in values if v]):
        for k in positional:
            roles[k] = 'link'
        return roles
    if name in ('new-item', 'ni') and any((v or '').lower() in ('junction', 'symboliclink', 'hardlink')
                                          for v in values):
        for k in positional:
            roles[k] = 'link'
        for k, v in enumerate(values):
            if (v or '').lower() in ('-target', '-value') and k + 1 < len(values):
                roles[k + 1] = 'link'
        return roles
    if name == 'sed':
        if any(re.match(r'^(-[A-Za-z]*i|--in-place)', v or '') for v in values):
            for k in positional:
                roles[k] = 'write'
        return roles
    if name == 'curl':
        for k, v in enumerate(values):
            if v in ('-o', '--output') and k + 1 < len(values):
                roles[k + 1] = 'write'
            if v and v.startswith('--output='):
                roles[k] = 'write'
        return roles
    if name in ('invoke-webrequest', 'iwr', 'invoke-restmethod', 'irm'):
        for k, v in enumerate(values):
            if (v or '').lower() in ('-outfile', '-o') and k + 1 < len(values):
                roles[k + 1] = 'write'
        return roles
    if name == 'tar':
        for k, v in enumerate(values):
            if v in ('-C', '--directory') and k + 1 < len(values):
                roles[k + 1] = 'write'
            if v and v.startswith('--directory='):
                roles[k] = 'write'
        return roles
    if name == 'expand-archive':
        for k, v in enumerate(values):
            if (v or '').lower() in ('-destinationpath', '-d') and k + 1 < len(values):
                roles[k + 1] = 'write'
        if len(positional) >= 2:
            roles[positional[1]] = 'write'
        return roles
    if name in COPIERS:
        for k, v in enumerate(values):
            if (v or '').lower() in ('-destination',) and k + 1 < len(values):
                roles[k + 1] = 'write'
                return roles
        if positional:
            roles[positional[-1]] = 'write'
        return roles
    if name == 'robocopy':
        if len(positional) >= 2:
            roles[positional[1]] = 'write'
        return roles
    if name in WRITERS:
        for k in positional:
            roles[k] = 'write'
        for k, v in enumerate(values):
            if (v or '').lower() in ('-path', '-literalpath', '-filepath', '-lp', '-destination') and \
                    k + 1 < len(values):
                roles[k + 1] = 'write'
        return roles
    return roles


def judge(ctx, text: str, readers) -> list[tuple[str, str]]:
    j = Judge(ctx)
    j.call(text, readers)
    return j.answer()


__all__ = ['REASONS', 'Judge', 'judge', 'msys_convert', 'program_name']
