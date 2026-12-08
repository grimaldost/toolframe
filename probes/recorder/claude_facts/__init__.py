"""The Claude Code fact of the typed bridge: the `cwd` of a Bash call's PreToolUse payload after an earlier Bash call
ran `cd` into a subfolder of the session's working folder.

The session's working folder is the folder Claude Code starts in, `<session>/work`, so the `cd` enters a fixture
subfolder of it, `<session>/work/sub`, which the driver makes before the session: never the working folder itself
(which proves nothing) and never a folder outside it (which Claude Code resets, saying "Shell cwd was reset to ..." in
the tool result). Two sub-cases, each its own session: the `cd` alone, and the `cd` followed by
`&& echo toolframe-probe`; each then runs `echo toolframe-probe`, whose PreToolUse payload's `cwd` is read.
`hook.py` records every payload and lets only these commands run.
"""

from __future__ import annotations

from pathlib import Path

from probes.recorder.opencode_facts import PROBE_COMMAND, same_folder

SUBFOLDER = 'sub'
SUBCASES = (
    ('cd-alone', f'cd {SUBFOLDER}'),
    ('cd-then-echo', f'cd {SUBFOLDER} && {PROBE_COMMAND}'),
)
RESET_TEXT = 'Shell cwd was reset'
# The readings of `cwd_after_cd` that count, which a record expects one of; `reset` does not count.
COUNTING_READINGS = ('moved', 'start-folder')
START_FOLDER_STOP = ("the later call's cwd stayed at the start folder after the cd, so a shell call's payload cwd as "
                     'the folder the command runs in has no Claude Code reading to match: the choice of cwd is to be '
                     'reviewed before the adapter is built')


def cwd_after_cd(cwd: str | None, workdir: Path, subfolder: str, cd_result: str | None) -> str | None:
    """`reset` when the `cd`'s tool result says Claude Code reset the shell's folder, `moved` when the later call's
    `cwd` is the subfolder, `start-folder` when it is the working folder; None for any other folder."""
    if cd_result and RESET_TEXT in cd_result:
        return 'reset'
    if same_folder(cwd, str(Path(workdir) / subfolder)):
        return 'moved'
    if same_folder(cwd, str(workdir)):
        return 'start-folder'
    return None
