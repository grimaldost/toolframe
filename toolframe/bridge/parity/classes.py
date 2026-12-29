"""The parity class of each hook entry of the four plugins, and the entries that are written losses.

Classes, compared between Claude Code's direct run of a script and the opencode side:

- `decision`: the PreToolUse decision, deny or no opinion;
- `output`: the context text the entry delivers (or the Stop decision), read on the direct side by the event's
  reading rule and on the opencode side from what the stand-in plugin context captured;
- `state`: an entry with no output; both sides end exit 0 with empty stdout, and the entry is judged through the later
  decisions or outputs of the same plugin in the same fixture (its corpus), or, when the fixture has none, through
  its named acceptance check;
- a named acceptance check: an emulated event boundary with no one-to-one Claude Code counterpart, proved by a live
  check whose name and record the parity record cite.

A list row records `parity_classes` (a non-empty list drawn from `decision`, `output` and `state`, in that order),
`acceptance_check` (the check's name, or absent) and `marks_session` (true only for a prompt entry whose recorded
state a listed PreToolUse entry reads). `wave` is the wave whose adapter carries the entry: an adapter whose plan runs
no SessionStart, Stop or PostToolBatch entry is a first-wave adapter, and the replay's default selection on it is the
first wave's entries.
"""

from __future__ import annotations

from dataclasses import dataclass

CLASS_ORDER = ('decision', 'output', 'state')
# The events of the second wave: an adapter whose plan runs an entry of one of them carries the second wave.
SECOND_WAVE_EVENTS = ('SessionStart', 'Stop', 'PostToolBatch')


@dataclass(frozen=True)
class Spec:
    event: str
    types: tuple[str, ...]
    classes: tuple[str, ...]
    wave: int
    acceptance_check: str | None = None
    marks_session: bool = False


ENTRIES: dict[str, Spec] = {
    'engineering-discipline/uv_enforce-pre': Spec('PreToolUse', ('shell',), ('decision',), 1),
    'engineering-discipline/ruff_format-post-tool-batch': Spec('PostToolBatch', (), ('state',), 2,
                                                               acceptance_check='ruff-after-write'),
    'session-workflow/anchor_inject-session-start': Spec('SessionStart', (), ('output',), 2,
                                                         acceptance_check='anchor-reinjection'),
    'session-workflow/governance_notice-session-start': Spec('SessionStart', (), ('state',), 2),
    'session-workflow/series_guard-pre': Spec('PreToolUse', ('shell',), ('decision',), 1),
    'session-workflow/owner_acts_gate-pre': Spec('PreToolUse', ('shell', 'file.modify'), ('decision',), 1),
    'session-workflow/anchor_inject-post': Spec('PostToolUse', ('file.modify',), ('output', 'state'), 2),
    'session-workflow/series_guard-post': Spec('PostToolUse', ('shell',), ('state',), 1),
    'session-workflow/final_block_gate-stop': Spec('Stop', (), ('output',), 2, acceptance_check='final-block-advice'),
    'session-workflow/final_block_gate-prompt': Spec('UserPromptSubmit', (), ('state',), 2),
    'session-workflow/owner_acts_gate-prompt': Spec('UserPromptSubmit', (), ('state',), 1, marks_session=True),
    'session-workflow/governance_notice-prompt': Spec('UserPromptSubmit', (), ('output',), 2),
    'humblepowers/inject_dispatch-prompt': Spec('UserPromptSubmit', (), ('output',), 2,
                                                acceptance_check='dispatch-hint'),
}

LOSSES: dict[str, str] = {
    'session-workflow/feedback_nudge-session-start': 'it reads Claude Code\'s plugin cache and the transcript\'s skill '
                                                     'loads, which opencode does not keep',
    'session-workflow/feedback_nudge-prompt': 'it reads Claude Code\'s plugin cache and the transcript\'s skill loads, '
                                              'which opencode does not keep',
    'session-workflow/panel-session-start': 'it tells a starting session which report panels cover its folder and what '
                                            'is wrong in the report settings; no adapter carries it yet, so a session '
                                            'on opencode is not told',
}


def deciding(spec: Spec) -> bool:
    return 'decision' in spec.classes
