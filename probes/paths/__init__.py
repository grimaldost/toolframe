"""The interface between the refusal runner (and the latency harness) and the path under test.

Each module of this package that does not start with an underscore and does not end in `_setup` is one path's
adapter: it defines `ADAPTER`, an object holding every member of `PathAdapter`, and the runner finds it by the
`--path` value alone. The runner owns what every path shares: the stub, the pip shim, the case folder (a uv
project), the allow-list environment of the session, the script, the records and their classification. The adapter
owns what is its own: how its test homes are laid out and loaded, how a session starts, its case-1 reason string,
the columns of the expected-outcomes table (`probes/expected_outcomes.toml`) it reads, and how it makes each
breakage of that table's rows in its test home.

`ShippedArm` is a separate Protocol, of the arm that ships a path as craft-collection does today; only one adapter
holds it, and `PathAdapter` leaves its members out.

The README's section "Writing an adapter" gives the conventions a new adapter follows.
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

# The rows of the expected-outcomes table, in its order: what each breakage breaks.
BREAKAGES = {
    1: "the entry's executable absent",
    2: '`uv` absent from PATH',
    3: "uv's interpreter absent",
    4: 'the script absent',
    5: 'an import failing at start',
    6: "the handler's import failing inside the frame dispatcher",
    7: 'past its timeout',
    8: 'invalid output',
}


@dataclass
class Session:
    """One harness session the runner prepares; the adapter lays out its home and starts it.

    `env` is the allow-list environment every harness process gets, for the session's test home (`test_home`);
    `argv_tail` is the run command after the binary (the prompt and the permission setting in it). The adapter may
    add to `env` what its path needs and must keep the rest.
    """

    harness: str
    cell: str
    folder: Path
    test_home: Path
    workdir: Path
    shim: Path
    stub_url: str
    binary: Path
    env: dict[str, str]
    argv_tail: list[str]
    evidence: Path


@dataclass
class Breakage:
    """What `make_breakage` did: `made` is false when the form cannot have the breakage (the table's "n/a").

    `reasons` maps an outcome word of the table (`setting`, `own deny`) to the breakage's own text by which that
    block shows in the tool result; a block shows as `setting` or `own deny` only when that text is found.
    `runs_uv` says whether the path's entry runs `uv`, for the cells that depend on it.
    """

    row: int
    control: bool
    made: bool
    description: str
    reasons: dict[str, str] = field(default_factory=dict)
    runs_uv: bool | None = None


@dataclass
class Launch:
    """How a session went: its invocation, the exit code (None on a timeout), and its own evidence files.

    `breakage_exit` is the exit code of the broken rule's own process when the adapter knows it; `facts` holds
    anything else the adapter observed that a record should carry (as extra keys). An adapter reports its entry's
    hook timeout, in seconds, as `facts['hook_timeout_s']`; the runner stores it in each session record and refuses
    a launch, in a home that loads a hook, that leaves it out.
    """

    invocation: str
    exit_code: int | None
    seconds: float
    evidence: dict[str, Path] = field(default_factory=dict)
    breakage_exit: int | None = None
    facts: dict = field(default_factory=dict)


class PathAdapter(Protocol):
    """One path under test, as the refusal runner and the latency harness drive it."""

    reason: str
    """The case-1 reason string, fixed in advance, that must reach the stub in the denied call's tool result."""

    def install(self, harness: str, root: Path) -> None:
        """Install the path for `harness` under `root` once per run, before any session."""
        ...

    def launch(self, session: Session, home: Path) -> Launch:
        """Start one session in `home`, one of this path's test homes, and wait for its end."""
        ...

    def rule_alone_home(self, session: Session) -> Path:
        """Lay out the rule-alone cell's test home for `session`: the arm's uv-rule entry and nothing else."""
        ...

    def all_plugins_home(self, session: Session) -> Path | None:
        """Lay out the all-plugins cell's test home, or None where the path loads no other plugin. The refusal
        runner runs every case in this home when it is not None."""
        ...

    def rule_alone_reference_home(self, session: Session) -> Path:
        """The no-hook reference of the rule-alone cell."""
        ...

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        """The no-hook reference of the all-plugins cell, or None where that cell is n/a."""
        ...

    def columns(self, harness: str) -> tuple[str, ...]:
        """The expected-outcomes column ids this path reads in `harness`, under the execution form it ships."""
        ...

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        """Make the breakage of row `row` of the expected-outcomes table in `home`, or, with `control`, its paired
        control."""
        ...


class ShippedArm(Protocol):
    """The arm that ships a path as craft-collection ships it today, Claude Code only."""

    def install_shipped(self, harness: str, root: Path) -> None:
        """Install the shipped arm under `root`."""
        ...

    def launch_shipped(self, session: Session, home: Path) -> Launch:
        """Start one session of the shipped arm in `home`."""
        ...

    def shipped_home(self, session: Session) -> Path:
        """Lay out the shipped arm's test home."""
        ...

    def shipped_reference_home(self, session: Session) -> Path:
        """The shipped arm's no-hook reference."""
        ...


def names() -> list[str]:
    """The adapters of this package: its modules but the private ones and the `_setup` helpers."""
    found = []
    for info in pkgutil.iter_modules(__path__):
        if not info.name.startswith('_') and not info.name.endswith('_setup'):
            found.append(info.name)
    return sorted(found)


def load(name: str) -> PathAdapter:
    """The adapter named `name`, the `ADAPTER` of its module."""
    if name not in names():
        raise KeyError(f'no adapter {name!r}; known: {", ".join(names())}')
    module = importlib.import_module(f'{__name__}.{name}')
    return module.ADAPTER
