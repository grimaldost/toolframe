"""The parity replay: each listed hook entry's calls, run as Claude Code runs the script and as opencode reaches it
through the bridge's plugin, compared by the entry's parity class.

    python -m toolframe.bridge.parity --craft <craft-collection root> --adapter <a bridge folder> --out <folder>
        [--write] [--entry <entry id> ...] [--part uv-K/N | rest] [--no-cache] [--accept-count-change]

The entries and their classes (`classes.py`): the thirteen hook entries of craft-collection's four plugins that are
not written losses, each with its parity classes (`decision`, `output`, `state`), its named acceptance check when it
has one, whether it marks the session, and the wave whose adapter carries it. feedback_nudge's two entries and the
report panels' SessionStart entry are written losses and have no record. With no `--entry`, the replay selects every
entry the adapter carries: an adapter whose plan, given a list of every entry, runs no SessionStart, Stop or
PostToolBatch entry is a first-wave adapter, and its selection is the first wave's five entries; a tool entry whose
types the adapter's type table does not type is left out too. Each left-out entry is named in the output.

The same calls run two ways:

- directly, with the payload Claude Code sends, as the script's own tests run it, from a copy of the
  clone given in `--craft`, which the run makes for itself: what other programs leave in the clone meanwhile does not
  reach it;
- as opencode events driven through the plugin `<adapter>/opencode/index.js` under Node, with a stand-in of the plugin
  context opencode hands a plugin (`node.py`), so that the typing by the type table, the envelope, the root lookup,
  every hook the contract uses and the routes that deliver context are all on the path, with the adapter's runner and
  the entries' processes below them. The conversion of each Claude Code event is `convert.py`'s. The copied shell rule
  reads no shell key (opencode 2.2.5 lets a plugin read none, and the Node process has no `SHELL`), so the payload's
  `toolframe.shell` is `unknown` and the gates read the command in both dialects.

The calls come from the drivers (`drivers.py`), one per craft-collection test module, each replacing the module's seam
by a recorder; `drivers.SEAMS` is the table of those seams, which craft-collection's `scripts/test_parity_seams.py`
lists too. engineering-discipline's uv rule is replayed as phase 1 replays it: every command its own tests pass to
`verdict`, in a folder holding `uv.lock`, in a folder whose `pyproject.toml` names `[tool.uv]` and in a plain folder,
with `CLAUDE_ALLOW_PIP` unset and set to `1`; the same commands with the session's folder plain and `workdir` naming a
uv folder inside it, given absolute and relative, and the reverse; and the probe round's recorded `execute.before`
events of opencode, replayed in a uv folder as they were recorded there. For the other modules each fixture instance
(or each state folder, for a module whose helper runs the script) gets its own plugin instance and fresh data folder;
a SessionStart of `startup` or `resume` starts a new plugin instance on the same data folder, as a new opencode
process. Each call runs, on both sides, under the environment the module gives it, the direct side keeping the
module's own `CLAUDE_PLUGIN_DATA` and state folders and the opencode side getting a twin of each state folder. Every
second PreToolUse and PostToolUse call of each fixture session, by its order in that session and starting with the
second, comes on the opencode side from a child session of it, so the plugin's root lookup is on the compared path.

A fixture root (a folder holding `parity_cases.json` and `plugins/`) is replayed from its cases instead: each case
session's Claude Code payloads, each run directly by every matching entry's command and once through the plugin.

Every listed entry for the call's event and type runs on each opencode call. A deciding entry's opencode decision is its
own ending in the runner's log line for the call, matched by the call's id; decisions compare as deny or no opinion
(`ask` reads as deny), and two denies compare by their channel too (exit 0 with a JSON deny, or exit 2). An `output`
entry compares the context text: the direct side read by the event's rule, the opencode side from what the stand-in
context captured (`reading.py`); the same text, or none on both sides, is equal, and a text that differs by one
character is not. A `state` entry's own ending must be exit 0 with empty stdout on both sides (on the opencode side,
exit 0 with no opinion, no reason and no context), and it is judged through the deciding and output entries of its
fixture (the corpus that drives it) judged in the run: its record passes only when every such record passes, and, for an
entry whose fixture has none, only when its named acceptance check cites a live record. A failure on either side, a call
with no log line, or a line that lacks an entry the plan lists for the call's event and type, fails the entry's record.
Every difference must be one of `LISTED_ROWS`, matched by its command, or one of `LOSS_ROWS`, a written loss of
opencode matched by its entry, both decisions and a sentence of the opencode reason (the reason of the entry's ending
in the runner's log); a difference neither lists fails, and so does a listed row that no longer differs or a loss row
that matches no call. A call a loss row matches counts as listed, and the record's listed rows name it, one per call,
with the row's reason. A record of an entry with a named acceptance check cites it as `acceptance_check`:
`{"name", "record"}`, the record being the file name of the check's live guard-cell record under
`TOOLFRAME_RECORDS`, or null when none was found.

The adapter's enforcing layer is compared too, on every replayed call: for a PreToolUse call the runner's log line must
decide deny exactly when one of its endings is a deny, an ask or a failure, or its refusals are not empty; the plugin's
`execute.before` must throw exactly when that decision is deny, and its message must hold each denying entry's reason.
Any other hook must not throw. A mismatch fails every record of the call's plugin and event. The plan the plugin built
must report the opencode version the replay drives, and the records take their opencode version from it.

Skipped calls are counted by class in every record of the test module that made them (`convert.SKIPS`); a file-tool
call is skipped only while the adapter's type table does not type its tool. A call that reaches the patched seam and is
neither replayed nor skipped fails the run. A call a test makes around the patched seam is not seen, so it is neither
replayed nor counted: a test that runs a gate's in-process helper or its `main` directly (some owner gate tests do, to
swap the gate's readers or clock), a `main` a test calls with its own
file reader in the process, a rig run of a script other than the corpus's, a subprocess call to the script made
outside the wrapped helper, and a `main` call without the corpus's flag. The uv driver replays each distinct string
command its tests pass to `verdict` once; a command that is not a string is dropped and not counted. The clone's plugin
folders must show no change before the run, and no new path after it, ignored files included. The first passing run
fixes each record's counts: a run whose counts differ from those of the record under `<adapter>/allowed/parity/` for
the same plugin version and hooks digest fails. At a new plugin version or hooks digest the committed record is the
previous release's: fewer replayed calls than it, a larger skip class, or more listed calls, fails unless
`--accept-count-change` is given, and the record then names the previous counts as `accepted_count_change`.

`--part` divides a whole run among machines: `uv-K/N` runs slice K of N of the uv rule's calls, most of the time a whole
run takes, and `rest` runs every other entry. The list is the whole one in every part, so a call meets the entries it
meets in a whole run. The record of a slice says so (`slice`) and its counts are compared with no earlier record: that
the slices hold every call once is the tests' to check (`tests/parity/test_replay_parts.py`).

The cache (`cache.py`): a passing record is reused only when its key is equal; a hit writes a fresh record with
`cached_from` and the current `craft_collection_sha`. `--no-cache` reuses nothing.

Each run writes one record per entry to `--out`, named `<plugin>--<script stem>-<event>.json`, holding the
craft-collection commit, the plugin's version and hooks digest, the opencode version and its type table row (by its
version label), the adapter digest, the counts, the listed rows, the seconds the entry's calls took, its parity
classes, its acceptance check, the run's id, and the verdict; a failing record also holds its problems. It exits 0
only when every record passes. `--write`, on a passing run of the default selection, also writes the records to
`<adapter>/allowed/parity/` and their rows to `<adapter>/allowed/opencode.toml`. `--entry` writes records for the named
entries only; every other entry their corpora drive runs beside them, listed and judged in the run with no record of
its own, so an entry replayed alone meets the list and plugin state of a whole run. It writes nothing to the
adapter. Each run reuses a cached record unless `--no-cache` is given.
"""

from __future__ import annotations

from .cache import Cache, hit_record, package_digest
from .classes import ENTRIES, LOSSES, Spec
from .convert import SKIPS, classify, to_actions, to_event
from .drivers import CORPORA, SEAMS
from .judging import COUNTS, DIRECTIONS, REFUSAL_GIVEN, enforcement_problems, judge
from .node import DRIVER, Instance, Node, RunError, node_env
from .reading import direct_clean, direct_decision, direct_output, ending_clean, ending_decision
from .engine import (
    LISTED_ROWS, LOSS_ROWS, PLUGIN_ORIGIN_REFUSAL, ROW_KEYS, VERSION, Run, candidate_rows, list_text, main, record_name,
    replay, write_adapter, write_record,
)

TARGETS = {entry: list(spec.types) for entry, spec in ENTRIES.items()}

__all__ = [
    'CORPORA', 'COUNTS', 'DIRECTIONS', 'DRIVER', 'ENTRIES', 'LISTED_ROWS', 'LOSS_ROWS', 'LOSSES',
    'PLUGIN_ORIGIN_REFUSAL', 'REFUSAL_GIVEN', 'ROW_KEYS', 'SEAMS', 'SKIPS', 'TARGETS', 'VERSION', 'Cache', 'Instance',
    'Node', 'Run', 'RunError', 'Spec', 'candidate_rows', 'classify',
    'direct_clean', 'direct_decision', 'direct_output', 'ending_clean', 'ending_decision', 'enforcement_problems',
    'hit_record', 'judge', 'list_text', 'main', 'node_env', 'package_digest', 'record_name', 'replay', 'to_actions',
    'to_event', 'write_adapter', 'write_record',
]
