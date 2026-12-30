"""Judging one entry's record from its replayed calls, and the adapter's enforcing layer on one call.

Every difference of a deciding entry must be one of the listed rows (the two-dialect reading of a command whose shell
is not known), matched by its command, the tool Claude Code read it in, and its direction, or one of the loss rows (a
written loss of opencode), matched by its entry, Claude Code's decision, opencode's decision and a sentence the
opencode reason holds; a difference neither lists fails, and so does a listed row that no longer differs or a loss row
that matches no call. An entry with no decision passes a call when both sides give
the same output (`none` or the same `context:<text>`) for an `output` entry, or both end clean for a `state` entry;
and a `state` entry is judged through the deciding and output entries of its fixture (its corpus) judged in the run,
since a state shows only in those later decisions and outputs, or, when its fixture has none, through its named
acceptance check.
"""

from __future__ import annotations

from .convert import SKIPS

COUNTS = ('calls', 'equal', 'listed', *SKIPS)
DIRECTIONS = ('opencode allows', 'opencode denies')
DENYING = ('deny', 'ask', 'failure')
# Between a loss row's reason and the opencode refusal a call it matched got, in the record's listed rows.
REFUSAL_GIVEN = ' The refusal opencode gave: '
HOOK_NAMES = {'PreToolUse': 'execute.before', 'PostToolUse': 'execute.after', 'UserPromptSubmit': 'session.prompt',
              'SessionStart': 'session start', 'Stop': 'experimental.idle', 'PostToolBatch': 'step batch'}


def _short(text: object) -> str:
    text = str(text)
    return repr(text if len(text) <= 200 else text[:197] + '...')


def label(call: dict) -> str:
    text = str(call.get('command'))
    return repr(text if len(text) <= 120 else text[:117] + '...')


def enforcement_problems(event_name: str, line: dict | None, outcome: dict) -> list[str]:
    """What the adapter's enforcing layer did wrong on one replayed call, or nothing.

    For a `PreToolUse` call, `line` is the runner's log line for it and `outcome` the plugin hook's
    (`{thrown, message}`): the line's decision must be `deny` exactly when one of its endings is a deny, an ask or a
    failure or its refusals are not empty; the plugin must have thrown exactly when that decision is `deny`; and a
    thrown message must hold each denying entry's reason. For any other event the plugin's hooks must not have
    thrown."""
    thrown = not isinstance(outcome, dict) or bool(outcome.get('thrown'))
    message = str(outcome.get('message') or '') if isinstance(outcome, dict) else ''
    if event_name != 'PreToolUse':
        hook = HOOK_NAMES.get(event_name, event_name)
        return [f'the plugin\'s {hook} hook threw ({_short(message)}), where it must not throw'] if thrown else []
    if not isinstance(line, dict):
        return ['the runner wrote no log line for the call, so its decision and the plugin\'s throw cannot be compared']
    endings = [ending for ending in line.get('entries') or [] if isinstance(ending, dict)]
    denying = [ending for ending in endings if ending.get('ending') in DENYING]
    expected = 'deny' if denying or line.get('refusals') else 'none'
    decision = line.get('decision')
    problems = []
    if decision != expected:
        problems.append(f'the runner\'s decision is {decision!r}, where its endings and refusals make it {expected!r}')
    if decision == 'deny' and not thrown:
        problems.append('the runner\'s decision is deny, and the plugin\'s execute.before did not throw')
    elif decision != 'deny' and thrown:
        problems.append(f'the plugin\'s execute.before threw ({_short(message)}), and the runner\'s decision is '
                        f'{decision!r}, not deny')
    if thrown:
        for ending in denying:
            reason = str(ending.get('reason') or '')
            if reason not in message:
                problems.append(f'the plugin threw without the reason of {ending.get("entry")}: {_short(reason)}')
    return problems


def _equal_value(value: str) -> bool:
    return value in ('clean', 'none') or value.startswith('context:')


def shrunk(counts: dict, previous: dict) -> list[str]:
    """How the counts shrank beside the previous release's record: fewer replayed calls, a larger skip class, or more
    listed calls (a loss row matches by a sentence every governed write on opencode ends in, so a new difference
    could fall into it unseen)."""
    found = []
    before = previous.get('calls')
    if isinstance(before, int) and counts['calls'] < before:
        found.append(f'the replayed calls dropped from {before} in the previous record to {counts["calls"]}; '
                     'accept the change only after reading why, with --accept-count-change')
    was = previous.get('listed')
    if isinstance(was, int) and counts['listed'] > was:
        found.append(f'the listed calls rose from {was} in the previous record to {counts["listed"]}; accept the '
                     'change only after reading why, with --accept-count-change')
    for name in SKIPS:
        was = previous.get(name, 0)
        if isinstance(was, int) and counts.get(name, 0) > was:
            found.append(f'the skip class {name} grew from {was} in the previous record to {counts[name]}; accept '
                         'the change only after reading why, with --accept-count-change')
    return found


def judge(entry: str, calls: list[dict], skips: dict, *, listed_rows: list[dict], pinned: dict | None,
          pre_passed: bool | None, classes: tuple[str, ...] | None = None,
          acceptance: tuple[str, str | None] | None = None, previous: dict | None = None,
          accept_change: bool = False, loss_rows: list[dict] | tuple = ()) -> dict:
    """The counts, listed rows, verdict and problems of one entry's record.

    `calls` holds one `{command, tool, direct, opencode, direct_exit, opencode_exit, opencode_reason}` per replayed
    call, `opencode_reason` being the reason of the entry's opencode ending (None when it has none). For a deciding
    entry each side is `deny`, `no-opinion` or `failure`; for a `state` entry `clean` or `unclean`; for an `output`
    entry `none`, `context:<text>` or `failure`. The opencode side is `missing` when its log line is absent or lacks a
    listed entry (with the details in `note`). `tool` is the tool Claude Code read the call in, and the exits are each
    side's exit code, which tell a deny's channel (exit 0 with a JSON deny, or exit 2). `pre_passed` is whether the
    deciding and output entries of the entry's fixture (its corpus) judged in the run all passed, and None when none
    was judged. A `state` entry is judged through them; one whose fixture has none is judged through its named
    acceptance check, `acceptance` (the check's name and its live record's file name, or None for the record), and
    fails without one. `classes` defaults to `decision` for an entry whose id ends in `-pre` and `state` otherwise.

    `previous` is the counts of the entry's committed record when that record is for another plugin version or hooks
    digest (a new release, which `pinned` does not cover): fewer replayed calls than it, a skip class larger than in
    it, or more listed calls than in it, fails, so the replay's coverage never shrinks unseen, unless `accept_change`
    says the change was read and accepted.

    A difference no listed row matches may match a loss row of the entry (`loss_rows`, each `{entry, direct,
    opencode, reason_contains, reason}`): Claude Code's decision is one of the row's `direct`, opencode's is its
    `opencode`, and the opencode reason holds `reason_contains`. It counts as listed, and the record's listed rows
    carry it as `{command, direction, reason}`, one per call, after the listed rows, its reason being the loss row's
    followed by `REFUSAL_GIVEN` and the opencode reason itself, so the record shows the refusal each call got. A loss
    row that matches no call fails, so a stale row cannot hide a difference."""
    if classes is None:
        classes = ('decision',) if entry.endswith('-pre') else ('state',)
    deciding = 'decision' in classes
    rows = [row for row in listed_rows if row['entry'] == entry]
    seen = [0] * len(rows)
    losses = [row for row in loss_rows if row['entry'] == entry]
    lost = [0] * len(losses)
    loss_listed: list[dict] = []
    problems: list[str] = []
    counts = dict.fromkeys(COUNTS, 0)
    counts.update({name: int(skips.get(name, 0)) for name in SKIPS})
    for call in calls:
        counts['calls'] += 1
        direct, opencode = call['direct'], call['opencode']
        if opencode == 'missing':
            problems.append(f'{label(call)}: the opencode side has no log line for the call, or its line lacks an '
                            f'entry the plan lists ({call.get("note", "")})')
            continue
        if not deciding:
            if direct == opencode and _equal_value(direct):
                counts['equal'] += 1
            elif 'output' in classes:
                problems.append(f'{label(call)}: Claude Code gives {_short(direct)}, opencode delivered '
                                f'{_short(opencode)}; the delivered context must be the same text on both sides')
            else:
                problems.append(f'{label(call)}: Claude Code {direct}, opencode {opencode}; this entry must end '
                                'with exit 0 and empty stdout on both sides')
            continue
        if 'failure' in (direct, opencode):
            problems.append(f'{label(call)}: Claude Code {direct}, opencode {opencode}; a failure decides nothing')
            continue
        if direct == opencode:
            if direct == 'deny' and call.get('direct_exit') != call.get('opencode_exit'):
                problems.append(f'{label(call)}: both sides deny, on another channel (Claude Code exit '
                                f'{call.get("direct_exit")}, opencode exit {call.get("opencode_exit")}), a difference '
                                'not listed')
                continue
            counts['equal'] += 1
            continue
        direction = DIRECTIONS[1] if opencode == 'deny' else DIRECTIONS[0]
        match = next((i for i, row in enumerate(rows)
                      if row['command'] == call['command'] and row['tool'] == call.get('tool')
                      and row['direction'] == direction), None)
        if match is not None:
            seen[match] += 1
            counts['listed'] += 1
            continue
        reason = call.get('opencode_reason')
        loss = next((i for i, row in enumerate(losses)
                     if direct in row['direct'] and opencode == row['opencode'] and isinstance(reason, str)
                     and row['reason_contains'] in reason), None)
        if loss is None:
            problems.append(f'{label(call)}: Claude Code {direct}, opencode {opencode} ({direction}), a difference '
                            'not listed')
            continue
        lost[loss] += 1
        counts['listed'] += 1
        loss_listed.append({'command': call['command'], 'direction': direction,
                            'reason': f'{losses[loss]["reason"]}{REFUSAL_GIVEN}{reason}'})
    for row, hits in zip(rows, seen):
        if not hits:
            problems.append(f'listed row {label(row)} ({row["direction"]}) no longer differs')
    for row, hits in zip(losses, lost):
        if not hits:
            problems.append(f'loss row of {row["entry"]} (Claude Code {" or ".join(row["direct"])}, opencode '
                            f'{row["opencode"]}, a reason holding {_short(row["reason_contains"])}) matched no call')
    if counts['calls'] == 0:
        problems.append('no call was replayed for this entry')
    elif 'output' in classes and all(call['direct'] == 'none' for call in calls):
        problems.append('no replayed call makes this entry hand on a text, so the run shows nothing of it')
    if 'state' in classes and pre_passed is None:
        if acceptance is None:
            problems.append('no PreToolUse record of the plugin judged this entry\'s state in this run, nor an output '
                            'record of its fixture, and the entry names no acceptance check to judge it through')
        elif not acceptance[1]:
            problems.append(f'no deciding or output entry of its fixture judged this entry\'s state in the run, and '
                            f'its acceptance check {acceptance[0]} cites no live record')
    elif 'state' in classes and not pre_passed:
        problems.append('a PreToolUse record of its fixture did not pass, or an output record of it, and this entry\'s '
                        'state shows only in those decisions and outputs')
    if pinned is not None and dict(pinned) != counts:
        problems.append(f'the counts {counts} differ from the first passing run\'s {dict(pinned)}')
    if pinned is None and previous is not None and not accept_change:
        problems += shrunk(counts, previous)
    listed = [{k: row[k] for k in ('command', 'direction', 'reason')} for row in rows] + loss_listed
    return {'counts': counts, 'listed_rows': listed, 'verdict': 'fail' if problems else 'pass', 'problems': problems}
