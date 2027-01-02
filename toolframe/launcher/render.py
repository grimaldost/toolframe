"""The rendered home: its folders, opencode's configuration with the adapter's plugin entry and the permissions, the
git configuration of the credential mode, and the session's environment.

Layout under `<dir>`: `xdg/config/opencode/opencode.json` (the configuration) and `AGENTS.md` (the global rules
file), `xdg/data`, `xdg/state`, `xdg/cache`; `db/opencode.db` (`OPENCODE_DB`, a folder that holds only the database,
its `-wal` and `-shm`); `data/` (the adapter's data folder); `profile/` (HOME, USERPROFILE), `roaming/` and `local/`;
`git/` (the rendered git configuration); `gh/` (`GH_CONFIG_DIR`); `tmp/<run>/` (the session's own temporary
folder, fresh per start); `canary/<run>/` (the canary's folders); `runs/<run>/` (the launcher's evidence).

opencode 2.2.5 reads its `permissions` in order and the last matching rule wins; `wildcard_match` reads a pattern as
it does (back slashes as forward ones, `*` any text, `?` one character, a trailing ` *` optional, case ignored).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from toolframe.launcher import homewrite, programs
from toolframe.launcher.policy import INSTALLATION, SECRET_NAME, Policy, Refused

BRIDGE = INSTALLATION / 'toolframe' / 'bridge'
PACKAGE = BRIDGE / 'opencode'
PROVIDER_PACKAGE = '@opencode/ai/providers/openai-compatible'
FAKE_KEY = 'stub-not-a-key'
STUB_KEY_ENV = 'STUB_API_KEY'
CAPABILITY_ENV = 'TOOLFRAME_RELAY_CAPABILITY'
NONE_MARKER = 'toolframe-none'
# Tools that run code or move the session outside the typed tools; every home switches them off.
SWITCHED_OFF = ('execute', 'opencode_worktree_create', 'opencode_session_move', 'experimental_image_generate')
# opencode's own tools that read any allowed MCP server's resources whatever its tool list; every home denies them
# (names read in opencode 2.2.5's binary, not measured)
MCP_RESOURCE_TOOLS = ('opencode_list_mcp_resources', 'opencode_read_mcp_resource')
# How long an MCP server has to start, in place of opencode 2.2.5's 30 s.
MCP_STARTUP_MS = 120_000
WATCHER_OFF = ('OPENCODE_DISABLE_FILEWATCHER', 'OPENCODE_FILEWATCHER_DISABLE')
LAYERS_OFF = ('OPENCODE_DISABLE_PROJECT_CONFIG', 'OPENCODE_CONFIG_PROJECT_DISABLE', 'OPENCODE_DISABLE_CLAUDE_CODE',
              'OPENCODE_DISABLE_CLAUDE_CODE_SKILLS')
OPENCODE_SWITCHES = ('OPENCODE_DISABLE_AUTOUPDATE', 'OPENCODE_DISABLE_MODELS_FETCH', 'OPENCODE_DISABLE_FREE_MODELS')
READ_TOOLS = ('read', 'grep', 'glob', 'list')
WRITE_ACTION = 'edit'
# The tools of an agent's tool list the adapter maps to opencode's write tools, both ruled by `WRITE_ACTION`.
AGENT_WRITE_TOOLS = ('Write', 'Edit')
CLAUDE_FILES = ('feedback-targets.toml', 'model-mirrors.toml')
# Names opencode's environment never carries: an opencode configuration the launcher did not render, the bytecode
# prefix, and the credential channels `none` closes.
DROPPED = ('OPENCODE_CONFIG', 'OPENCODE_CONFIG_DIR', 'OPENCODE_CONFIG_CONTENT', 'OPENCODE_PERMISSION',
           'PYTHONPYCACHEPREFIX', 'TOOLFRAME_CANARY_NONCE', 'SESSION_WORKFLOW_GOVERNED_HOME')
REAL_ALLOW = ('SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'OS', 'NUMBER_OF_PROCESSORS',
              'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER', 'PROCESSOR_LEVEL', 'PROCESSOR_REVISION', 'PROGRAMDATA',
              'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432', 'COMMONPROGRAMFILES', 'COMMONPROGRAMFILES(X86)',
              'COMMONPROGRAMW6432', 'ALLUSERSPROFILE', 'PUBLIC', 'COMPUTERNAME', 'USERDOMAIN', 'USERNAME', 'APPDATA',
              'LOCALAPPDATA', 'PATH', 'LANG', 'LC_ALL', 'TERM', 'COLORTERM', 'TZ')


def statement(action: str, resource: str, effect: str) -> dict:
    return {'action': action, 'resource': resource, 'effect': effect}


def _regex(pattern: str) -> re.Pattern[str]:
    text = pattern.replace('\\', '/')
    optional_tail = text.endswith(' *')
    if optional_tail:
        text = text[:-2]
    out = []
    for ch in text:
        if ch == '*':
            out.append('.*')
        elif ch == '?':
            out.append('.')
        else:
            out.append(re.escape(ch))
    if optional_tail:
        out.append('(?: .*)?')
    return re.compile(''.join(out), re.DOTALL | re.IGNORECASE)


def wildcard_match(text: str, pattern: str) -> bool:
    return _regex(pattern).fullmatch(text.replace('\\', '/')) is not None


def decide(permissions: list[dict], action: str, resource: str) -> str | None:
    """The effect of the last rule matching `action` and `resource`, or None."""
    found = None
    for rule in permissions:
        if wildcard_match(action, rule['action']) and wildcard_match(resource, rule['resource']):
            found = rule['effect']
    return found


def posix(path: Path | str) -> str:
    """A path with forward slashes; off Windows a backslash is a letter of a name, and stays."""
    return os.path.abspath(str(path)).replace(os.sep, '/')


def under(path: Path | str) -> list[str]:
    """The patterns of a folder and everything under it."""
    p = posix(path).rstrip('/')
    return [p, p + '/*']


@dataclass
class Home:
    dir: Path
    run_id: str

    @property
    def config_dir(self) -> Path:
        return self.dir / 'xdg' / 'config' / 'opencode'

    @property
    def config(self) -> Path:
        return self.config_dir / 'opencode.json'

    @property
    def rules(self) -> Path:
        return self.config_dir / 'AGENTS.md'

    @property
    def registries(self) -> Path:
        """The copies of the owner's Claude Code registries the plugins read, made at every start."""
        return self.dir / 'registries'

    @property
    def service_registration(self) -> Path:
        return self.dir / 'xdg' / 'state' / 'opencode' / 'service.json'

    @property
    def service(self) -> Path:
        return self.config_dir / 'service.json'

    @property
    def options(self) -> Path:
        """The adapter's options file, which the adapter writes at its setup."""
        return self.data / OPTIONS_FILE

    @property
    def db(self) -> Path:
        return self.dir / 'db' / 'opencode.db'

    @property
    def data(self) -> Path:
        return self.dir / 'data'

    @property
    def profile(self) -> Path:
        return self.dir / 'profile'

    @property
    def tmp(self) -> Path:
        return self.dir / 'tmp' / self.run_id

    @property
    def git(self) -> Path:
        return self.dir / 'git'

    @property
    def gh(self) -> Path:
        return self.dir / 'gh'

    @property
    def run(self) -> Path:
        return self.dir / 'runs' / self.run_id

    @property
    def canary(self) -> Path:
        return self.dir / 'canary' / self.run_id

    def folders(self) -> list[Path]:
        """The folders the home renders into, each made at every start."""
        return [self.config_dir, self.dir / 'xdg' / 'data', self.service_registration.parent,
                self.dir / 'xdg' / 'cache', self.db.parent, self.data, self.profile, self.dir / 'roaming',
                self.dir / 'local', self.git, self.gh, self.run, self.canary]

    def create(self) -> Home:
        """Make the home's folders. Refused when the home or any folder on the way to one it renders into is a link
        or a junction, so no rendered file lands in the folder a link names, and when opencode's configuration
        folder holds an entry the launcher does not render."""
        self.check_links()
        for folder in self.folders():
            homewrite.mkdir(self.dir, folder)
        self.check_links()
        self.check_config_dir()
        homewrite.mkdir(self.dir, self.tmp, exist_ok=False)
        return self

    def check_config_dir(self) -> None:
        """Refused when opencode's configuration folder of a reused home holds a file or folder other than the three
        the launcher renders: opencode would read it, and the watch would take it into its baseline. The entry is
        named and kept, never removed."""
        rendered = {self.config.name.lower(), self.rules.name.lower(), self.service.name.lower()}
        for entry in sorted(self.config_dir.iterdir()):
            if entry.name.lower() not in rendered:
                raise Refused(f'{entry} in the home\'s opencode configuration folder was not rendered by the '
                              'launcher; remove it to start')

    def check_links(self) -> None:
        for folder in [*self.folders(), self.tmp, self.registries]:
            homewrite.check(self.dir, folder)


@dataclass
class Facts:
    """What the render reads from the owner's environment before the home moves it."""

    owner_profile: Path
    claude_home: Path
    gh_folder: Path
    git_bash: Path
    false_program: Path
    program_data: Path
    extra_forbidden: list[Path] = field(default_factory=list)


def owner_facts(environ: dict, git_bash: Path) -> Facts:
    profile = Path(environ.get('USERPROFILE') or environ.get('HOME') or Path.home())
    appdata = Path(environ.get('APPDATA') or profile / 'AppData' / 'Roaming')
    claude = Path(environ['CLAUDE_CONFIG_DIR']) if environ.get('CLAUDE_CONFIG_DIR') else profile / '.claude'
    program_data = Path(next((v for k, v in environ.items() if k.upper() == 'PROGRAMDATA'), r'C:\ProgramData'))
    false = git_bash.parent.parent / 'usr' / 'bin' / 'false.exe'
    return Facts(owner_profile=profile, claude_home=claude, gh_folder=appdata / 'GitHub CLI', git_bash=git_bash,
                 false_program=false, program_data=program_data)


# The variable each copied registry is named in, for the plugins that read it.
REGISTRY_VARIABLES = {'feedback-targets.toml': 'FEEDBACK_TARGETS_FILE', 'model-mirrors.toml': 'MODEL_MIRRORS_FILE'}


def copy_registries(home: Home, facts: Facts) -> dict[str, Path]:
    """Copy the Claude Code registries the plugins read from the session's Claude home (else `~/.claude`) into the
    home, fresh at every start; the variable each copy is named in. A registry the owner lacks is not copied.

    Refused when `registries/`, or anything under it, is a link, a junction or another reparse point, so the copies
    never land in the folder it names and the clearing never removes what a link names; RegistriesError when the
    earlier copies cannot be cleared."""
    try:
        homewrite.rmtree(home.dir, home.registries)
    except OSError as exc:
        raise RegistriesError(f'{home.registries} could not be cleared: {exc}') from exc
    homewrite.mkdir(home.dir, home.registries)
    found: dict[str, Path] = {}
    for name, variable in REGISTRY_VARIABLES.items():
        source = next((folder / name for folder in [facts.claude_home, facts.owner_profile / '.claude']
                       if (folder / name).is_file()), None)
        if source is not None:
            copy = home.registries / name
            homewrite.write(home.dir, copy, source.read_bytes())
            found[variable] = copy
    return found


class RegistriesError(Exception):
    """The home's `registries/` folder cannot be made fresh."""


def claude_homes(facts: Facts) -> list[Path]:
    """The owner's `~/.claude` and, when the session's `CLAUDE_CONFIG_DIR` names another folder, that one too."""
    found = [facts.owner_profile / '.claude']
    if tree_norm(facts.claude_home) != tree_norm(found[0]):
        found.append(facts.claude_home)
    return found


def tree_norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def default_owner_secrets(facts: Facts) -> list[Path]:
    """The owner secrets every real policy carries, `~/` read from the owner's profile."""
    home = facts.owner_profile
    return [home / '.claude', home / '.claude.json', home / '.ssh', home / '.git-credentials', home / '.docker',
            facts.gh_folder]


def closed_owner_paths(facts: Facts) -> list[Path]:
    """The default owner secrets and a second Claude home: paths no root may contain or lie under, since inside a
    root grep and glob are keyed by the search, not by the folder."""
    return [*default_owner_secrets(facts), *claude_homes(facts)[1:]]


def owner_secrets(policy: Policy, facts: Facts) -> list[Path]:
    """The paths the read tools are denied: the policy's and the defaults, `~/` read from the owner's profile."""
    found = [*default_owner_secrets(facts), *policy.owner_secrets]
    if policy.token_file:
        found.append(policy.token_file)
    if policy.relay.key_file:
        found.append(policy.relay.key_file)
    return found


def model_forbidden(home: Home, facts: Facts) -> list[Path]:
    """The forbidden roots of the model in every `real` start: the session's database folder and the owner's real
    opencode data folder, which keep provider and login secrets in plain text."""
    return [home.db.parent, facts.owner_profile / '.local' / 'share' / 'opencode']


def protected_paths(policy: Policy) -> list[Path]:
    """The paths a `real` session may not write: the policy and its record files, the binaries and the folder of the
    policy's `python` (first on the session's PATH, so a file there would shadow git, uv or bash), the folder of the
    policy's ripgrep (next on that PATH), the installation and the plugin roots, the token, key and global git files."""
    found = [policy.path, Path(str(policy.path) + '.sha256'), Path(str(policy.path) + '.recorded'),
             policy.opencode_bin, policy.python.parent, INSTALLATION, *policy.plugin_roots]
    if policy.ripgrep is not None:
        found.append(policy.ripgrep.parent)
    for extra in (policy.token_file, policy.relay.key_file, policy.git_global_config):
        if extra is not None:
            found.append(extra)
    return found


def relative_forms(path: Path | str, session_folders: list[Path]) -> list[str]:
    """The patterns of a folder inside a session folder in the relative form opencode matches such a path by
    (measured: an absolute pattern never matched a `read` inside the session folder)."""
    found = []
    for folder in session_folders:
        base, target = posix(folder).rstrip('/') + '/', posix(path).rstrip('/')
        if os.path.normcase(target).startswith(os.path.normcase(base)):
            relative = target[len(base):]
            found += [relative, relative + '/*']
    return found


def permissions(policy: Policy, home: Home, facts: Facts, session_folders: list[Path] = ()) -> list[dict]:
    """opencode's `permissions` for this home, in order (the last match wins). `session_folders` are the folders a
    path inside of which opencode matches by its relative form (the working folder and its work tree's top)."""
    rules: list[dict] = []
    folders = list(session_folders)

    def forms(folder):
        return under(folder) + relative_forms(folder, folders)
    roots = list(policy.start_roots)
    rules.append(statement('external_directory', '*', 'deny'))
    for folder in [*roots, *policy.plugin_roots, home.tmp]:
        rules += [statement('external_directory', p, 'allow') for p in under(folder)]
    if policy.real:
        # The Claude Code homes are closed: their registries reach the session as copies in the home.
        rules += [statement('external_directory', p, 'allow') for p in under(home.registries)]
        for folder in claude_homes(facts):
            rules += [statement('external_directory', p, 'deny') for p in under(folder)]
    for folder in policy.plugin_roots:
        rules += [statement('read', p, 'allow') for p in under(folder)]
    denied_writes = [home.dir, home.data, BRIDGE, *policy.plugin_roots]
    if policy.real:
        denied_writes += [*policy.forbidden_roots, *model_forbidden(home, facts), *protected_paths(policy),
                          *owner_secrets(policy, facts), *claude_homes(facts)[1:]]
    for folder in denied_writes:
        rules += [statement(WRITE_ACTION, p, 'deny') for p in forms(folder)]
    if policy.real:
        # The session's CLAUDE_CONFIG_DIR, when it is not ~/.claude, is closed as ~/.claude is.
        for folder in [*policy.forbidden_roots, *model_forbidden(home, facts), *owner_secrets(policy, facts),
                       *claude_homes(facts)[1:]]:
            for tool in READ_TOOLS:
                rules += [statement(tool, p, 'deny') for p in forms(folder)]
        for tool in READ_TOOLS:
            rules += [statement(tool, pattern, 'deny') for pattern in ('.env', '.env.*', '*/.env', '*/.env.*')]
        rules += [statement('read', p, 'allow') for p in under(home.registries)]
        for branch in ('main', 'master'):
            rules += [statement('shell', f'git push *{branch}', 'deny'),
                      statement('shell', f'git push *{branch} *', 'deny'),
                      statement('shell', f'git push *:{branch}', 'deny'),
                      statement('shell', f'git push *:refs/heads/{branch}*', 'deny')]
        rules.append(statement('shell', 'gh pr merge*', 'deny'))
    # The session's own temporary folder, inside the home, stays readable and writable.
    for tool in ('read', WRITE_ACTION):
        rules += [statement(tool, p, 'allow') for p in under(home.tmp)]
    # An allowed MCP server's tools outside its list are kept out of the model's tool list (measured on 2.2.5).
    rules += [statement(action, '*', effect) for action, effect in mcp_tool_rules(policy.mcp_servers)]
    rules += [statement(tool, '*', 'deny') for tool in MCP_RESOURCE_TOOLS]
    rules += [statement(tool, '*', 'deny') for tool in SWITCHED_OFF]
    return rules


def mcp_tool_rules(mcp_servers: dict) -> list[tuple[str, str]]:
    """(tool id, effect) for the tools of each allowed MCP server: opencode names a server's tool
    `<server>_<tool>`, so every tool of a server whose list is not `["*"]` is denied, then each listed tool allowed
    (the last match wins). A server allowed whole adds no rule, so it never re-allows another server's tools."""
    rules = []
    for server, tools in mcp_servers.items():
        if tuple(tools) == ('*',):
            continue
        rules.append((f'{server}_*', 'deny'))
        rules += [(f'{server}_{tool}', 'allow') for tool in tools]
    return rules


def policies(provider: str, permission_rules: list[dict], mcp_servers: dict | None = None) -> list[dict]:
    """opencode's `policies`: only the adapter's plugin; no MCP server but those `mcp_servers` names (each allowed
    after the deny, the last match winning), and of each only the tools its list names (any other is refused at the
    call, measured on 2.2.5); only the provider."""
    mcp_servers = mcp_servers or {}
    out = [
        statement('plugin.use', '*', 'deny'),
        statement('plugin.use', posix(PACKAGE), 'allow'),
        statement('mcp.use', '*', 'deny'),
        *(statement('mcp.use', name, 'allow') for name in mcp_servers),
        statement('provider.use', '*', 'deny'),
        statement('provider.use', provider, 'allow'),
        statement('integration.connect', '*', 'deny'),
        statement('integration.use', '*', 'deny'),
        statement('integration.use', provider, 'allow'),
    ]
    out += [statement('tool.use', f'{tool}:*', effect) for tool, effect in mcp_tool_rules(mcp_servers)]
    out += [statement('tool.use', f'{tool}:*', 'deny') for tool in MCP_RESOURCE_TOOLS]
    # Only whole tools are switched off here: a policy statement is not carved out by a later permission allow
    # (measured: a mirrored path deny refused the session's temporary folder), so path rules stay in `permissions`.
    out += [statement('tool.use', f'{tool}:*', 'deny') for tool in SWITCHED_OFF]
    return out


def plugin_options(policy: Policy, home: Home, facts: Facts, digest: str, *, allowed_extra: list[Path] = ()) -> dict:
    options = {
        'plugin_roots': [posix(r) for r in policy.plugin_roots],
        'data_folder': posix(home.data),
        'python': posix(policy.python),
        'allowed_list': posix(policy.allowed_list),
        'launch_token': digest,
        # The adapter registers only these MCP servers and writes a loss for each other server a plugin declares.
        'mcp_servers': list(policy.mcp_servers),
        # On each server the adapter registers: `mcp.timeout` of the configuration does not reach those.
        'mcp_startup_ms': MCP_STARTUP_MS,
        'config_shell': '',
        'env_shell': str(facts.git_bash),
    }
    if policy.real:
        options.update(
            real_guard=True,
            forbidden_roots=[posix(p) for p in [*policy.forbidden_roots, *model_forbidden(home, facts)]],
            allowed_roots=[posix(p) for p in [*policy.roots, home.tmp, *allowed_extra]],
            protected_paths=[posix(p) for p in protected_paths(policy)],
            model_clients=list(policy.model_clients),
        )
    return options


def provider(policy: Policy, url: str) -> tuple[str, dict]:
    """The provider opencode reaches: the relay (its capability as the key) or, with no relay, the endpoint. opencode gives
    up on a silent answer by itself (300 s for the headers, 900 s between pieces) and sends the same request again while
    the first still runs, so both are paid: measured on 2.2.5 through the relay. Its limits are off; the relay keeps one."""
    name = 'stub' if policy.relay.upstream is None else 'relay'
    env = STUB_KEY_ENV if policy.relay.upstream is None else CAPABILITY_ENV
    return name, {
        'name': name.capitalize(),
        'env': [env],
        'package': PROVIDER_PACKAGE,
        'settings': {'baseURL': url.rstrip('/') + '/v1', 'headerTimeout': False, 'chunkTimeout': False},
        'models': {policy.relay.model: {'name': policy.relay.model}},
    }


def read_only_agents(plugins: list[dict]) -> list[str]:
    """The agents, of the plugins' content as the adapter reads it, whose tool list holds no write tool."""
    return sorted({agent['name'] for plugin in plugins for agent in plugin['agents']
                   if agent['tools'] is not None and not set(agent['tools']) & set(AGENT_WRITE_TOOLS)})


def opencode_config(policy: Policy, home: Home, facts: Facts, url: str, options: dict,
                    session_folders: list[Path] = (), read_only: list[str] = (),
                    instructions: list[str] = ()) -> dict:
    """The session's `opencode.json`. `read_only` names the agents offered no write tool: opencode adds an agent's
    own `permissions` entry after `permissions`, whose allow of the session's temporary folder would otherwise give
    such an agent `edit` and `write` back. The entry gives the mode the adapter gives, since opencode creates an
    agent its configuration names when no plugin registered it, as a primary one unless the entry says otherwise.
    `instructions` are the repository's rules files (`rules.find`), which opencode reads by absolute path with its
    project layer off (measured on 2.2.5)."""
    name, entry = provider(policy, url)
    rules = permissions(policy, home, facts, session_folders)
    return {
        'update': 'disable',
        'model': f'{name}/{policy.relay.model}',
        'small_model': f'{name}/{policy.relay.model}',
        'providers': {name: entry},
        'plugins': [{'package': posix(PACKAGE), 'options': options}],
        'policies': policies(name, rules, policy.mcp_servers),
        'permissions': rules,
        'mcp': {'timeout': {'startup': MCP_STARTUP_MS}},
        'agents': {agent: {'mode': 'subagent', 'permissions': [statement(WRITE_ACTION, '*', 'deny')]}
                   for agent in read_only},
        'experimental': {'image_generate': False},
        **({'instructions': list(instructions)} if instructions else {}),
    }


# opencode 2.2.5's background-service settings. Without them `run` starts a background `serve --service` that
# outlives the session on a fixed port and writes a fresh password into this file mid-session (measured); with the
# service off it runs in the session's own process and writes nothing there, so the config watch stays total.
SERVICE_SETTINGS = '{\n  "disabled": true\n}\n'
# The adapter's options file in its data folder; the adapter writes it, and the launcher removes an earlier one.
OPTIONS_FILE = 'bridge-options.json'


def write_service_settings(home: Home) -> Path:
    """opencode's service settings with the background service off, and no registration left in the state folder
    by an earlier session in the same home."""
    write_fresh(home.service, SERVICE_SETTINGS, home=home.dir)
    homewrite.unlink(home.dir, home.service_registration)
    return home.service


def write_fresh(path: Path, text: str, *, home: Path | None = None) -> None:
    """Write `text` to a new file at `path` (`homewrite.write`): whatever was there is unlinked first, so a hard
    link left in the home by an earlier session is replaced, never written through, and a link, junction or other
    reparse point on the way from `home` (by default the file's own folder) to the file refuses the start. Refused
    too when a file appears between the unlink and the write."""
    homewrite.write(path.parent if home is None else home, path, text, newline='\n')


def write_config(path: Path, config: dict, *, home: Path | None = None) -> None:
    write_fresh(path, json.dumps(config, indent=2) + '\n', home=home)


# ---- git


def _quote(path: Path | str) -> str:
    return '"' + posix(path).replace('"', '\\"') + '"'


def rendered_global(source: Path, owner_profile: Path) -> str:
    """The included global file's text with every `~/` path made absolute under the owner's profile, since git
    reads `~` from the HOME the rendered home moves."""
    text = Path(source).read_text(encoding='utf-8', errors='replace')
    base = posix(owner_profile).rstrip('/')
    return re.sub(r'(?<![\w/])~/', base + '/', text)


def write_git(policy: Policy, home: Home, facts: Facts) -> Path:
    """The global git configuration of the session; its path (`GIT_CONFIG_GLOBAL`)."""
    lines: list[str] = []
    owner = policy.real and policy.credential == 'owner'
    if owner:
        # Clear every helper read before this file (the system file's) before the owner's own global file.
        lines += ['[credential]', '\thelper =']
    if policy.git_global_config is not None:
        copy = home.git / 'global'
        homewrite.write(home.dir, copy, rendered_global(policy.git_global_config, facts.owner_profile))
        lines += ['[include]', f'\tpath = {_quote(copy)}']
    if not owner:
        lines += ['[credential]', '\thelper =']
    if policy.real:
        if policy.credential == 'token':
            lines.append(f'\thelper = {_config_value(token_helper(home, policy.token_file))}')
        if policy.credential == 'none':
            lines += ['[core]', f'\tsshCommand = {_quote(facts.false_program)}']
    # Last, so no included file turns it back on: git asks for no credential itself (GIT_ASKPASS is never called).
    lines += ['[credential]', '\tinteractive = false']
    path = home.git / 'config'
    homewrite.write(home.dir, path, '\n'.join(lines) + '\n')
    return path


def token_helper(home: Home, token_file: Path) -> str:
    """A credential helper that answers `get` with the token the file holds: a script in the home's git folder, and
    the raw helper value that runs it."""
    script = home.git / 'token-helper.sh'
    quoted = posix(token_file).replace("'", "'\\''")
    homewrite.write(home.dir, script, '#!/bin/sh\ntest "$1" = get || exit 0\necho username=x-access-token\n'
                    f"printf 'password=%s\\n' \"$(cat '{quoted}')\"\n", newline='\n')
    return f'!sh "{posix(script)}"'


def _config_value(raw: str) -> str:
    return '"' + raw.replace('\\', '\\\\').replace('"', '\\"') + '"'


# ---- the environment


def check_secret_names(env: dict, exempt: set[str]) -> None:
    from toolframe.launcher.policy import Refused

    for name, value in env.items():
        if name.upper() in exempt or value == FAKE_KEY:
            continue
        if SECRET_NAME.search(name):
            raise Refused(f'the session environment would carry {name}')


def session_env(policy: Policy, home: Home, facts: Facts, environ: dict, *, proxy: str, provider_key: tuple[str, str],
                git_global: Path) -> tuple[dict, set[str]]:
    """opencode's environment before the launch token; the names exempt from the secret-name check."""
    if policy.real:
        env = {k: v for k, v in environ.items() if k.upper() in REAL_ALLOW}
    else:
        env = test_base(home, environ, proxy)
    for name in list(env):
        if (name.upper() in DROPPED or name.upper().startswith('OPENCODE_CONFIG')
                or name.upper() == programs.VARIABLE.upper()):
            del env[name]
    xdg = home.dir / 'xdg'
    env.update({
        'XDG_CONFIG_HOME': str(xdg / 'config'),
        'XDG_DATA_HOME': str(xdg / 'data'),
        'XDG_STATE_HOME': str(xdg / 'state'),
        'XDG_CACHE_HOME': str(xdg / 'cache'),
        'OPENCODE_DB': str(home.db),
        'OPENCODE_TEST_HOME': str(home.profile),
        'HOME': str(home.profile),
        'USERPROFILE': str(home.profile),
        'HOMEDRIVE': home.profile.drive,
        'HOMEPATH': str(home.profile)[len(home.profile.drive):],
        'TEMP': str(home.tmp),
        'TMP': str(home.tmp),
        'TMPDIR': str(home.tmp),
        'SHELL': str(facts.git_bash),
        'PYTHONDONTWRITEBYTECODE': '1',
        # Windows never looks for a program in the session's current folder, a root the model writes.
        programs.VARIABLE: '1',
        'HTTP_PROXY': proxy,
        'HTTPS_PROXY': proxy,
        'ALL_PROXY': proxy,
        'NO_PROXY': ','.join(['127.0.0.1', 'localhost', '::1', *policy.hosts]),
        provider_key[0]: provider_key[1],
        **dict.fromkeys(LAYERS_OFF + WATCHER_OFF + OPENCODE_SWITCHES, '1'),
    })
    exempt: set[str] = set()
    if policy.real:
        env['APPDATA'] = str(home.dir / 'roaming')
        env['LOCALAPPDATA'] = str(home.dir / 'local')
        env['CLAUDE_CONFIG_DIR'] = str(facts.claude_home)
        env.update({name: str(copy) for name, copy in copy_registries(home, facts).items()})
        if policy.feedback_targets_file is not None:
            env['FEEDBACK_TARGETS_FILE'] = str(policy.feedback_targets_file)
        env.update({
            'GIT_CONFIG_GLOBAL': str(git_global),
            'GIT_TERMINAL_PROMPT': '0',
            'GCM_INTERACTIVE': 'never',
            'GIT_ASKPASS': str(facts.false_program),
            'SSH_ASKPASS': str(facts.false_program),
            'GH_CONFIG_DIR': str(home.gh),
        })
        if policy.credential in ('none', 'token'):
            env['GIT_CONFIG_NOSYSTEM'] = '1'
            env.update({'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'credential.helper', 'GIT_CONFIG_VALUE_0': ''})
        if policy.credential == 'none':
            env.update({'GH_TOKEN': NONE_MARKER, 'GH_ENTERPRISE_TOKEN': NONE_MARKER,
                        'GIT_SSH_COMMAND': _quote(facts.false_program)})
            exempt |= {'GH_TOKEN', 'GH_ENTERPRISE_TOKEN'}
        elif policy.credential == 'token':
            value = Path(policy.token_file).read_text(encoding='utf-8').strip()
            env.update({'GH_TOKEN': value, 'GH_ENTERPRISE_TOKEN': value, 'GIT_CONFIG_COUNT': '2',
                        'GIT_CONFIG_KEY_1': 'credential.helper',
                        'GIT_CONFIG_VALUE_1': token_helper(home, policy.token_file)})
            exempt |= {'GH_TOKEN', 'GH_ENTERPRISE_TOKEN'}
        else:
            if policy.git_system_config is not None:
                env['GIT_CONFIG_SYSTEM'] = str(policy.git_system_config)
        for name in ('GITHUB_TOKEN', 'SSH_AUTH_SOCK', 'GIT_SSH'):
            env.pop(name, None)
    # In `real` the policy's interpreter first, so the session's uv, which reads the home's folders and none of the
    # owner's interpreters, finds it before any other python on PATH; then, in both profiles, the folder of the
    # policy's ripgrep, so opencode's grep and glob find that copy before any other and never fall back on the
    # session's cache.
    front = [str(policy.python.parent)] if policy.real else []
    if policy.ripgrep is not None:
        front.append(str(policy.ripgrep.parent))
    if front:
        path_name = next((name for name in env if name.upper() == 'PATH'), 'PATH')
        rest = env.get(path_name, '')
        env[path_name] = os.pathsep.join([*front, *([rest] if rest else [])])
    copy_session_env(policy, env, environ)
    return env, exempt


def session_env_names(policy: Policy) -> list[str]:
    """The names `session_env` may list, a closed list: `<NAME>_HOME` for each plugin of `plugin_roots`, NAME its whole
    name or its first part, upper case with `-` as `_` (`mantis-research`: `MANTIS_RESEARCH_HOME`, `MANTIS_HOME`)."""
    from toolframe.launcher import pyenv

    found = []
    for root in policy.plugin_roots:
        name = pyenv.plugin_name(Path(root)).upper().replace('-', '_')
        for stem in (name, name.split('_')[0]):
            if stem and f'{stem}_HOME' not in found:
                found.append(f'{stem}_HOME')
    return found


def copy_session_env(policy: Policy, env: dict, environ: dict) -> None:
    """Copy each name the policy's `session_env` lists from the launcher's environment into the session's. Only the
    closed list of `session_env_names` is copied: any other name refuses the start, and so does a listed name the
    session's environment already carries. A name the launcher's environment lacks is not set."""
    carried = {name.upper() for name in env}
    given = {name.upper(): value for name, value in environ.items()}
    allowed = session_env_names(policy)
    for name in policy.session_env:
        upper = name.upper()
        if SECRET_NAME.search(name):
            raise Refused(f'the policy field session_env names {name}, which looks like a secret')
        if upper not in allowed:
            raise Refused(f'the policy field session_env names {name}, which is not the home variable of a plugin '
                          f'of plugin_roots (allowed: {", ".join(allowed) or "none"})')
        if upper in carried:
            raise Refused(f'the policy field session_env names {name}, which the launcher sets itself')
        if upper in given:
            env[name] = given[upper]


def test_base(home: Home, environ: dict, proxy: str) -> dict:
    """The test profile's base: phase 1's allow-list environment of a test home, for this rendered home."""
    try:
        from probes import homes as test_homes
        from probes import shims
    except ImportError:
        raise Refused('the test profile needs a checkout of the toolframe repository (its probes package); an '
                      'installed toolframe starts the real profile only') from None

    # The folders the probes package writes into, checked first: they lie in the home.
    shim = shims.install(homewrite.check_tree(home.dir, home.run / 'shim'))
    uv = test_homes.copy_uv(homewrite.check_tree(home.dir, home.dir / 'uv-bin'), environ)
    path = test_homes.harness_path(shim, powershell=False, uv=uv, node=True, environ=environ)
    stand_in = test_homes.TestHome(homewrite.check_tree(home.dir, home.dir / 'test-home'))
    homewrite.unlink(home.dir, stand_in.gitconfig)
    stand_in.create()
    env = test_homes.harness_env(stand_in, harness='opencode', stub_url=proxy, path=path, environ=environ)
    env['APPDATA'] = str(home.dir / 'roaming')
    env['LOCALAPPDATA'] = str(home.dir / 'local')
    env['GIT_CONFIG_GLOBAL'] = str(home.git / 'config')
    env['GCM_INTERACTIVE'] = 'never'
    return env
