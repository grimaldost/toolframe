"""The copied shell rule: which program runs the command of an opencode `shell` call.

opencode chooses the program from its resolved config key `shell` and from the environment variable `SHELL`. This
module copies that choice only where it was measured, per opencode version, and answers `unknown` everywhere else.

Inputs, as the plugin reads them from opencode and passes them in the envelope's `shell_inputs`:

- the resolved config key `shell` (`config_shell`), and
- `SHELL` in opencode's environment (`env_shell`),

each a string read from opencode, the empty string meaning read and not set, or None when it could not be read. On
opencode 2.2.5 a plugin cannot read the resolved key (its context has no config domain), so the plugin passes None
and the answer is `unknown`.

The answer is a program's path, as opencode was given it, only for a configuration measured on that version in which
a `shell` call and a `bash` call ran the same program; it is `unknown` for any other configuration, whenever an input
could not be read, and for every version with no measured row. In particular, opencode 2.2.5 with no key and `SHELL`
not set ran pwsh for a `shell` call and Git Bash for a `bash` call, so that configuration is `unknown`; so is any
configuration that sets both the key and `SHELL`, whose precedence was not measured.

Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

UNKNOWN = 'unknown'
UNSET = ''
PWSH = r'C:\Program Files\PowerShell\7\pwsh.exe'
GIT_BASH = r'C:\Program Files\Git\bin\bash.exe'

# Per opencode version: (resolved config key `shell`, SHELL) for each measured configuration whose `shell` call and
# `bash` call ran the same program, the program being the one value that is set. The key was measured set in the
# global config and in a project's `.opencode/opencode.jsonc`, with the same result.
MEASURED: dict[str, tuple[tuple[str, str], ...]] = {
    '2.2.5': (
        (PWSH, UNSET),
        (GIT_BASH, UNSET),
        (UNSET, GIT_BASH),
    ),
}


def _same(read: str, measured: str) -> bool:
    return read.replace('\\', '/').casefold() == measured.replace('\\', '/').casefold()


def program(version: str | None, config_shell: object, env_shell: object) -> str:
    """The program the copied rule names for a `shell` call, or `unknown`."""
    rows = MEASURED.get(version) if isinstance(version, str) else None
    if not rows or not isinstance(config_shell, str) or not isinstance(env_shell, str):
        return UNKNOWN
    for config, env in rows:
        if _same(config_shell, config) and _same(env_shell, env):
            return config_shell or env_shell
    return UNKNOWN
