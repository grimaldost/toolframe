"""The built-in guard rules the launcher's `real` profile turns on with the option `real_guard`; inert without it.

They catch a model's mistakes in the owner's tool repositories (a push to the default branch, a force push, a
credential reset, another model client, a write into a protected folder); they do not stop a model that sets out to
get round them, which only an operating-system boundary does.

- `shell_refusals(options, command, cwd, shell, environ=None)` reads a `shell` call (`shell.py`) and answers the
  rules that refuse it, `[(rule, reason), ...]`, empty when none does (`rules.py`). The dialect is the one the
  copied shell rule names (`shell`: a program's path or `unknown`). A real session is one whose options carry
  `real_guard: true` and a launch token, which the plugin has already checked, and not `test_no_launcher`; in a real
  session a call whose dialect is still `unknown` is refused. Under `unknown` in any other session the call is read
  in each dialect (bash, PowerShell, cmd) and refused when any reading refuses it.
- `file_refusals(options, operations, cwd, environ=None)` is `protected-folders`' file arm for the options
  `protected_paths` and `allowed_roots` (the PowerShell provider and drive forms refused too, when they reach it as
  written; the runner joins a path with no drive letter to the agent folder first, so through the runner they are
  judged as the path under that folder), with the repository and configuration clauses `owner-repo` and
  `owner-credential` hold for a file tool's write.

The protected places: the folders `forbidden_roots` names; the paths `protected_paths` names (the `real` profile
names the plugin roots the plan loads there, so they are covered when it does); the adapter's data folder, the bridge
folder and the toolframe installation the adapter runs from; and, when `allowed_roots` is set, everything outside
those roots. Under the plugin roots and the installation (outside its `toolframe/launcher/` package) a skill script's
operand or a reading program's operand passes, whichever of those places it lies in; a write there never does. The
shell arm also reads the text an interpreter runs as code (`code.py`): an absolute path of a protected place, a
variable whose value lies in one, or a part of the code it cannot read refuses the call there.

Standard library only; loaded by the runner, which puts the bridge folder on its path.
"""

from __future__ import annotations

import ntpath
import os
import re
from pathlib import Path

import paths

from . import gitread, rules, shell

HERE = Path(__file__).resolve().parent.parent
RULE_NAMES = rules.ORDER
REASONS = rules.REASONS


def dialect_of(program: str | None) -> str | None:
    """The dialect a shell program reads: `bash`, `powershell` or `cmd`; None for `unknown` or anything else."""
    if not isinstance(program, str) or program == 'unknown':
        return None
    name = shell.program_name(program)
    if name in shell.POSIX_SHELLS:
        return 'bash'
    if name in shell.PS_SHELLS:
        return 'powershell'
    if name == 'cmd':
        return 'cmd'
    return None


def installation() -> tuple[str, str | None]:
    """The toolframe installation the adapter runs from (the folder holding the `toolframe` package, or the bridge
    folder itself for a copy of it) and its launcher package, when it has one."""
    if HERE.name == 'bridge' and HERE.parent.name == 'toolframe':
        root = HERE.parent.parent
        return str(root), str(HERE.parent / 'launcher')
    return str(HERE), None


class Context:
    def __init__(self, options: dict, cwd: str | None, shell_program: str | None, environ: dict | None) -> None:
        self.options = options
        self.environ = dict(os.environ if environ is None else environ)
        self.shell_program = shell_program if isinstance(shell_program, str) else 'unknown'
        self.cwd = cwd if isinstance(cwd, str) and cwd else None
        self.real_guard = options.get('real_guard') is True
        token = options.get('launch_token')
        self.real = (self.real_guard and isinstance(token, str) and bool(token)
                     and options.get('test_no_launcher') is not True)
        dialect = dialect_of(self.shell_program)
        self.unknown = dialect is None
        self.readings = [dialect] if dialect else ['bash', 'powershell', 'cmd']
        self.repos = gitread.Repos(self.environ)
        self._owner_temp: str | None = None
        self.plugin_roots_raw = [r for r in options.get('plugin_roots', []) or [] if isinstance(r, str)]
        clients = options.get('model_clients')
        self.clients = {shell.program_name(c) for c in clients if isinstance(c, str)} if isinstance(
            clients, list) else set()
        self.broken: str | None = None
        self.forbidden = self.folders(options.get('forbidden_roots'))
        install, launcher = installation()
        self.plugin_roots = self.folders(self.plugin_roots_raw)
        protected = list(options.get('protected_paths') or []) if isinstance(options.get('protected_paths'),
                                                                             list) else []
        extra = [options.get('data_folder'), str(HERE), install]
        # the paths the options name, and the adapter's own folders (its data folder, the bridge folder and the
        # installation); `protected` holds both
        self.named = self.folders(protected)
        self.own = self.folders([x for x in extra if isinstance(x, str) and x])
        self.protected = self.named + self.own
        self.zones = self.plugin_roots + self.folders([install])
        self.launcher_pkg = self.folders([launcher])[0] if launcher else None
        allowed = options.get('allowed_roots')
        self.allowed = self.folders(allowed) if isinstance(allowed, list) and allowed else None
        self.hooks_cache: dict = {}
        self.global_configs = self.folders([p for p in (
            self.environ.get('GIT_CONFIG_GLOBAL'),
            ntpath.join(self.environ.get('HOME') or self.environ.get('USERPROFILE') or '', '.gitconfig'),
        ) if p])

    @property
    def owner_temp(self) -> str:
        if self._owner_temp is None:
            self._owner_temp = shell.owner_temp(self.environ)
        return self._owner_temp

    def folders(self, named) -> list[str]:
        found = []
        if not isinstance(named, list):
            return found
        for folder in named:
            if not isinstance(folder, str) or not folder:
                self.broken = self.broken or f'the folder {folder!r} is not a path, so it cannot be canonicalised'
                continue
            answer = paths.canonical(folder, cwd=self.cwd or str(HERE))
            if answer['path']:
                found.append(answer['path'])
            else:
                self.broken = self.broken or f'the folder {folder!r} cannot be canonicalised'
        return found

    def canon(self, text: str, cwd: str | None, provider: bool = False, drives: dict | None = None,
              resolves_providers: bool = True) -> dict:
        refused = quoted_form(text)
        if refused:
            return {'path': None, 'refused': refused}
        prefix, sep, rest = text.partition('::')
        if provider and resolves_providers and sep and provider_form_ok(prefix):
            # the FileSystem provider's form passes when the path it names lies inside an allowed root
            answer = paths.canonical(rest, cwd=cwd or self.cwd or str(HERE), drives=drives or None)
            if answer['path'] and self.allowed and any(paths.inside(answer['path'], r) for r in self.allowed):
                return answer
        roots = self.options.get('allowed_roots') if isinstance(self.options.get('allowed_roots'), list) else ()
        return paths.canonical(text, cwd=cwd or self.cwd or str(HERE), drives=drives or None,
                               allowed_roots=roots, provider_resolved=provider)

    def under_forbidden(self, path: str) -> bool:
        return any(paths.inside(path, f) for f in self.forbidden)

    def under_protected(self, path: str) -> bool:
        return any(paths.inside(path, f) for f in self.protected)

    def outside_allowed(self, path: str) -> bool:
        return self.allowed is not None and not any(paths.inside(path, f) for f in self.allowed)

    def placed(self, path: str, shown: str) -> str | None:
        """The reason a canonical path lies where the model may not reach, naming the path as written (`shown`) and
        the cause: under a forbidden root, in the adapter's own folders, under a protected path, or outside the
        allowed folders; None when it lies in none of those."""
        for folder in self.forbidden:
            if paths.inside(path, folder):
                return f'{rules.TAG} the path {shown} lies under a forbidden root ({folder})'
        for folder in self.own:
            if paths.inside(path, folder):
                return f'{REASONS["protected-folders"]}: the path {shown} lies in {folder}'
        for folder in self.named:
            if paths.inside(path, folder):
                return f'{rules.TAG} the path {shown} lies under a protected path ({folder})'
        if self.outside_allowed(path):
            return (f"{rules.TAG} the path {shown} lies outside the allowed folders (the roots and the session's "
                    f'temporary folder, $TMPDIR): {", ".join(self.allowed or [])}')
        return None

    def in_zone(self, path: str) -> bool:
        if self.launcher_pkg and paths.inside(path, self.launcher_pkg):
            return False
        return any(paths.inside(path, z) for z in self.zones)

    def is_global_config(self, path: str) -> bool:
        return path in self.global_configs

    def repo_top(self, cwd: str | None) -> str | None:
        top = self.repos.top(cwd)
        return None if gitread.unread(top) else top

    def git_alias(self, folder, sub, configs) -> str | None:
        return self.repos.alias(folder, sub, tuple(configs))

    def hooks_folder_of(self, path: str) -> str | None:
        """The canonical `core.hooksPath` folder of the repository holding `path`, from its local configuration."""
        folder = path
        while folder and not os.path.isdir(folder):
            parent = ntpath.dirname(folder)
            if parent == folder:
                return None
            folder = parent
        if folder in self.hooks_cache:
            return self.hooks_cache[folder]
        hooks = self.repos.local_hooks_path(folder)
        if gitread.unread(hooks):
            return hooks
        found = paths.canonical(hooks, cwd=folder)['path'] if hooks else None
        self.hooks_cache[folder] = found
        return found

    def folder_of(self, value: str, cwd: str | None, reading: str, dialect: str, drives: dict,
                  cmdlet: bool = False) -> str | None:
        """The folder a `cd` operand names, or None when it cannot be read: a relative one, from a folder not known."""
        if cwd is None:
            if not (value.startswith(('/', '~')) or value[1:3] in (':/', ':\\')):
                return None
            cwd = 'C:\\'  # not read: the operand names its own root
        text = value
        if text.startswith('/') and not text.startswith('//'):
            mapped = shell.slash_token(text, dialect, cwd, self, after_cmdlet=cmdlet or dialect == 'powershell')
            if mapped is None:
                mapped = shell.drive_root(cwd) + text[1:] if dialect != 'bash' else None
            if mapped is None:
                return None
            text = mapped
        if text.startswith('~'):
            home = self.environ.get('HOME') or self.environ.get('USERPROFILE')
            if not home:
                return None
            text = home + text[1:]
        if quoted_form(text):
            return ntpath.normpath(ntpath.join(cwd, '__refused__'))
        answer = paths.canonical(text, cwd=cwd, drives=drives or None,
                                 provider_resolved=dialect == 'powershell')
        if answer['path']:
            return answer['path']
        if answer['refused']:
            return ntpath.normpath(ntpath.join(cwd, '__refused__'))
        return None


def provider_form_ok(provider: str) -> bool:
    """Whether a provider prefix names the FileSystem provider, by its short or its module-qualified name."""
    return provider.lower() in ('filesystem', 'microsoft.powershell.core\\filesystem')


def quoted_form(text: str) -> str | None:
    """The UNC or device form a token names once the quotes a reading keeps (cmd keeps them) are taken off, judged
    from the text alone before any filesystem call; None when it names none."""
    for candidate in {text, text.strip('\'"')}:
        refused = paths.text_form(candidate)[1]
        if refused:
            return refused
    return None


def shell_refusals(options: dict, command: object, cwd: str | None, shell_program: str | None,
                   environ: dict | None = None) -> list[tuple[str, str]]:
    """The rules that refuse this `shell` call, with their texts; empty when none does or `real_guard` is off."""
    if not isinstance(options, dict) or options.get('real_guard') is not True:
        return []
    ctx = Context(options, cwd, shell_program, environ)
    if ctx.broken:
        return [('protected-folders', f'{rules.TAG} {ctx.broken}, so no call can be judged against it')]
    if not isinstance(command, str):
        return [('shell-reader', REASONS['shell-reader'])]
    if ctx.real and ctx.unknown:
        return [('shell-reader', f"{rules.TAG} the shell's dialect is unknown in a real session, so the command "
                                 'cannot be read and is refused')]
    readers = shell.read(command, ctx)
    return rules.judge(ctx, command, readers)


def file_refusals(options: dict, operations: list[dict], cwd: str | None,
                  environ: dict | None = None) -> list[tuple[str, str]]:
    """`protected-folders`' file arm under `real_guard`: a path under a protected path or outside every allowed root,
    or in a PowerShell provider or drive form, is refused; and the repository and configuration clauses."""
    if not isinstance(options, dict) or options.get('real_guard') is not True:
        return []
    ctx = Context(options, cwd, 'unknown', environ)
    if ctx.broken:
        return [('protected-folders', f'{rules.TAG} {ctx.broken}, so no file call can be judged against it')]
    judge = rules.Judge(ctx)
    for operation in operations or []:
        for key in ('path', 'from', 'to'):
            value = operation.get(key) if isinstance(operation, dict) else None
            if not isinstance(value, str):
                continue
            # a file tool resolves no PowerShell provider, so the provider form is refused as written
            answer = ctx.canon(value, ctx.cwd, provider=True, resolves_providers=False)
            if answer['refused'] or not answer['path']:
                why = answer['refused'] or 'no local path'
                judge.refuse('protected-folders', f'{REASONS["protected-folders"]}: the path {value} is {why}, which '
                                                  'cannot be judged as a local path')
                continue
            path = answer['path']
            placed = ctx.placed(path, value)
            if placed:
                judge.refuse('protected-folders', placed)
            if operation.get('kind') == 'move' and key == 'from' or operation.get('kind') != 'read':
                judge.file_clauses(None, path, 'file')
    return judge.answer()


__all__ = ['REASONS', 'RULE_NAMES', 'dialect_of', 'file_refusals', 'shell_refusals']
del re
