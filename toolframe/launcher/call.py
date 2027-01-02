"""A start another program asks for, with no person in front: `toolframe run --task FILE`, and with it `--model`,
`--effort`, `--run-usd`, `--workdir` and `--result`. What is asked is checked here, before the start's own checks,
against what the owner confirmed in the policy: a call chooses among its models and efforts, only lowers its run
ceiling, and works in one folder, the only root its session has.

The result's path is checked first and its file made, so every later refusal is written in it. The session must not be
able to write there, and no file the launcher reads or watches may be taken for one.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
from dataclasses import dataclass, replace
from pathlib import Path

from toolframe.launcher import policy as policy_mod
from toolframe.launcher import tree
from toolframe.launcher.policy import Policy, Refused
from toolframe.launcher.result import Result

NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]*')
# What opencode adds to a task before its first request: instructions and tools, measured near 50,000 bytes on 2.2.5
# with the four plugins `setup` installs.
ADDED_BYTES = 60_000
# The longest wait a provider's 429 may ask and still be tried again in the session.
PATIENCE_S = 60.0
TITLE = 'task'


@dataclass
class Call:
    task: Path
    model: str | None = None
    effort: str | None = None
    run_usd: str | None = None
    result: Result | None = None

    def relay_options(self, relay: policy_mod.Relay) -> dict:
        """What this call adds to the relay of a policy `apply` narrowed; the relay's notes are the result."""
        if self.result is not None:
            self.result.wanted, self.result.providers = relay.model, relay.providers.get(relay.model, ())
        return {'only': relay.model, 'effort': self.effort, 'patience_s': PATIENCE_S, 'notes': self.result}


def no_person(diff: str) -> None:
    """The confirmation of a changed policy in a call: refused, whatever terminal the caller was started from."""
    raise Refused('the policy differs from the one the owner confirmed, and a call has nobody to ask: confirm it with '
                  'toolframe record-policy')


def policy_path(value: str, folder: Path) -> Path:
    """The policy file `--policy` names: with a slash or ending in `.toml`, a path; else the name of one in `folder`."""
    if any(mark in value for mark in ('/', '\\')) or value.lower().endswith('.toml'):
        return Path(os.path.abspath(value))
    if not NAME.fullmatch(value):
        raise Refused(f'{value!r} is not a policy name (letters, digits, ".", "_" and "-")')
    path = folder / f'{value}.toml'
    if not path.is_file():
        raise Refused(f'there is no policy named {value}: {path} does not exist (for a file elsewhere, give its path, '
                      f'such as ./{value})')
    return path


def result_places(pol: Policy | None, home: Path, workdir: Path, policies: Path) -> list[tuple[Path, str]]:
    """Each folder no result may lie in, and what it is."""
    places = [(workdir, 'the working folder'), (home, 'the home'), (policies, "the policy's folder")]
    if pol is not None:
        roots = pol.roots if pol.real else pol.test_roots
        places += [(root, 'a root, where the session writes') for root in roots]
        places += [(root, 'a plugin root') for root in pol.plugin_roots]
        places += [(policy_mod.INSTALLATION / 'toolframe', 'toolframe itself')]
        places += [(pol.state_dir, "the relay's state folder")] if pol.state_dir else []
        places += [(pol.relay.key_file.parent, "the key's folder")] if pol.relay.key_file else []
    return places


def check_result(path: Path, pol: Policy | None, home: Path, workdir: Path, policies: Path) -> Path:
    """Where the result goes, links resolved; Refused when a file is there, or when the session or the launcher uses the
    place."""
    tree.check_form(path, 'the result')
    tree.check_form(home, 'the home')
    tree.check_form(policies, "the policy's folder")
    if os.path.lexists(path):
        raise Refused(f'the result {path} exists already')
    folder = Path(os.path.realpath(path.parent))
    if not folder.is_dir():
        raise Refused(f'the folder of the result {path} does not exist')
    tree.check_form(folder, 'the folder of the result')
    for place, what in result_places(pol, home, workdir, policies):
        if tree.within(folder, Path(os.path.realpath(place))):
            raise Refused(f'the result {path} lies in {what} ({place})')
    return folder / path.name


def check_task(path: Path) -> bytes:
    """The task's bytes; Refused unless it is a regular file holding UTF-8 text."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise Refused(f'the task {path} is not a file')
        data = path.read_bytes()
        data.decode('utf-8')
    except OSError as error:
        raise Refused(f'the task {path} cannot be read: {type(error).__name__}') from None
    except UnicodeDecodeError:
        raise Refused(f'the task {path} is not UTF-8 text') from None
    if not data.strip():
        raise Refused(f'the task {path} is empty')
    return data


def longest(relay: policy_mod.Relay, model: str) -> int:
    """The longest answer the policy allows `model`, in tokens."""
    return relay.output_caps.get(model, relay.max_output_tokens)


def least_usd(relay: policy_mod.Relay, model: str, task: bytes) -> float:
    """What the first request of `task` may cost at worst: the relay reserves every byte of it as a token, and the
    longest answer."""
    price_in, price_out = relay.prices[model]
    written = len(json.dumps(task.decode('utf-8'), ensure_ascii=False).encode('utf-8'))
    return ((written + ADDED_BYTES) * price_in + longest(relay, model) * price_out) / 1e6


def one_root(pol: Policy, workdir: Path) -> Policy:
    """The policy with the working folder as its only root: the session reaches no other folder of the owner's, and what
    another task left in its own clone refuses nothing here. What the launcher itself runs and trusts still may not lie
    in any of the policy's roots (`written_roots`): that other task could have left it."""
    if not any(tree.within(workdir, root) for root in pol.start_roots):
        raise Refused(f'the working folder {workdir} is outside the {"roots" if pol.real else "test roots"}')
    if not pol.real:
        return replace(pol, test_roots=(workdir,), wide_roots=pol.start_roots)
    targets = pol.feedback_targets_file
    if targets is not None and not tree.within(targets, workdir):
        targets = None  # a file of another folder
    return replace(pol, roots=(workdir,), wide_roots=pol.start_roots, feedback_targets_file=targets)


def without_written(environ: dict, roots: tuple[Path, ...]) -> tuple[dict, list[str]]:
    """`environ` with no folder on its PATH that some session could write in, and the folders left out. What the
    launcher, opencode or a plugin's hook starts by name is then nothing an earlier task left. An entry that is no
    absolute path is left out too: it names another folder in each place a program is started from."""
    name = next((name for name in environ if name.upper() == 'PATH'), None)
    if name is None:
        return environ, []
    kept, left = [], []
    for entry in environ[name].split(os.pathsep):
        folder = entry.strip().strip('"')
        written = any(tree.within(path, tree.real(root)) for path in (folder, tree.real(folder)) for root in roots)
        (left if written or not os.path.isabs(folder) else kept).append(entry)
    return {**environ, name: os.pathsep.join(kept)}, [entry for entry in left if entry.strip()]


def apply(pol: Policy, call: Call, workdir: Path) -> Policy:
    """The policy as this call narrows it: its model, its effort allowed, its run ceiling, its one root."""
    relay = pol.relay
    task = check_task(call.task)
    if relay.upstream is None:
        raise Refused('a call needs a relay: the policy has relay.upstream = "none"')
    model = call.model or relay.model
    if model not in relay.prices:
        raise Refused(f'the policy has no table for the model {model!r}; it has {", ".join(sorted(relay.prices))}')
    if call.effort is not None:
        known = relay.efforts.get(model, ())
        if pol.real and not policy_mod.is_router(relay.upstream):
            raise Refused(f'an effort is written the way OpenRouter reads it, and the upstream is {relay.upstream}')
        if not known:
            raise Refused(f'the policy does not say which efforts {model!r} takes: add efforts = ["{call.effort}"] to '
                          'its table, with every one it takes')
        if call.effort not in known:
            raise Refused(f'the effort {call.effort!r} is not one the policy gives {model!r}: {", ".join(known)}')
    try:
        most = relay.run_usd if call.run_usd is None else float(call.run_usd)
    except ValueError:
        most = math.nan
    if not math.isfinite(most) or most <= 0:
        raise Refused(f'the run ceiling {call.run_usd or most} is not a positive number')
    if most > relay.run_usd:
        raise Refused(f'the run ceiling {most:g} USD is over the policy\'s, {relay.run_usd:g}; a call only lowers it')
    least = least_usd(relay, model, task)
    if most < least:
        raise Refused(f'the run ceiling {most:g} USD does not cover the first request of this task, which may cost '
                      f'{least:.4f} USD: every byte counted as a token, and an answer of {longest(relay, model)} '
                      'tokens')
    return replace(one_root(pol, workdir), relay=replace(relay, model=model, run_usd=most))


def arguments(model: str) -> list[str]:
    """opencode's arguments: the task comes by its standard input, and a title saves the request it would ask one
    with."""
    return ['run', '--standalone', '--auto', '--format', 'json', '--title', TITLE, '--model', f'relay/{model}']
