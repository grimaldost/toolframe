"""The typed bridge's runner: it runs the listed Claude Code hook entries for opencode, as their plugins publish them.

Run as `<python> -I -B runner.py <command> --options <options file>`, from this folder, on the standard library only.
This module is the command line; the plan is `bridge_plan.py`, the data folder `datafolder.py`, and each command's
handler a module of `events/`. Every command but `status` reads one JSON object, the envelope, on stdin, answers with
exactly one JSON object on stdout and exits 0 whenever it answered, the decision being inside the answer; `status`
reads nothing.

- The options file holds the plugin's own options: `plugin_roots` (absolute folders, each holding
  `.claude-plugin/plugin.json` and, for a plugin with hook entries, `hooks/hooks.json`), `data_folder`, `python`
  (the interpreter this runner runs under), `allowed_list` (the list file), and, in test homes only,
  `test_default_timeout_s` (it replaces the 60 s default timeout of an entry that has none), `test_control` (it
  switches off the adapter's three refusals: an entry's failure, a listed plugin whose digest differs, and the
  `prompt not recorded` mark, for a paired control) and `test_no_launcher` (a session the launcher did not start).
  `status` and every log line show each test option that is set. The plugin also passes the launcher's options
  (`launch_token`, `real_guard`, `forbidden_roots`, `allowed_roots`, `protected_paths`, `model_clients`,
  `config_shell` and `env_shell`), which no command reads yet.
- `plan` reads the roots, their versions and hooks digests, the list and the type table, and answers with the
  entries that will run per event and type, the watched types, the known tools of the running opencode version, the
  losses and the refusals (`bridge_plan.py`). The running version is the one the envelope gives, which the plugin
  reads from its context; a version with no table row, or none at all, is planned as refusing every call of a
  watched type, since no known tool fills it.
- `pre` answers one decision for a tool call (`events/pre.py`); `post` and `prompt` run the listed entries of their
  event and report the endings, since opencode cannot block there (`events/post.py`, `events/prompt.py`).
- `session-start`, `stop` and `batch` run the entries of SessionStart, Stop and PostToolBatch and report their
  endings (`events/session_start.py`, `events/stop.py`, `events/batch.py`).
- A command that fails, inside its handler or on its envelope before the handler runs (empty stdin, not JSON, not an
  object), answers its failed answer and writes a log line with the refusal `failure` and the `error`, unless the
  options file could not be read (no data folder is known) or the log could not be written.
- An envelope whose event is not an object, whose event names no tool (`pre`, `post`), or whose prompt text is not a
  string (`prompt`) breaks the plugin's contract: the call is refused with `[toolframe bridge] the envelope ...` and
  the refusal `failure`, and `prompt` leaves the session's mark.
- `status` prints, for a person, the plan's entries and losses, the unknown tools the log holds, the refusals by
  failure, and the last ending of each entry (`status.py`).

Every command appends one JSON line to `<data_folder>/bridge-log.jsonl`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import bridge_plan  # noqa: E402
import content  # noqa: E402
import datafolder  # noqa: E402
import entries  # noqa: E402
import status  # noqa: E402
from events import batch, post, pre, prompt, session_start, shared, stop  # noqa: E402

TAG = datafolder.TAG
COMMANDS = ('plan', 'pre', 'post', 'prompt', 'session-start', 'stop', 'batch', 'content', 'status')


def run_plan(options: dict, envelope: dict, data: Path) -> dict:
    plan = bridge_plan.build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))
    datafolder.keep_adapter(data)
    answer = plan.answer()
    datafolder.write_last_plan(data, answer)
    datafolder.append_log(data, shared.log_line(plan, 'plan', envelope, refusals=plan.refusals))
    return answer


HANDLERS = {'plan': run_plan, 'pre': pre.run, 'post': post.run, 'prompt': prompt.run,
            'session-start': session_start.run, 'stop': stop.run, 'batch': batch.run}
HANDLERS['content'] = content.run

NO_ENTRIES = {'entries': [], 'clean': False}
FAILED_ANSWERS = {
    'plan': lambda error: {'ok': False, 'error': error, 'harness_version': None, 'entries': [], 'watched_types': [],
                           'known_tools': [], 'unfilled_watched_types': [], 'losses': [], 'refusals': [],
                           'test_options': {}},
    'pre': lambda error: {'decision': 'deny', 'reasons': [f'{TAG} the runner failed: {error}'], 'entries': [],
                          'refusals': ['failure']},
    'post': lambda error: dict(NO_ENTRIES),
    'prompt': lambda error: dict(NO_ENTRIES),
    'session-start': lambda error: dict(NO_ENTRIES),
    'stop': lambda error: dict(NO_ENTRIES),
    'batch': lambda error: dict(NO_ENTRIES),
    'content': lambda error: {'ok': False, 'error': error, 'plugins': []},
}


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in COMMANDS or argv[1] != '--options':
        print(f'usage: runner.py <{"|".join(COMMANDS)}> --options <options file>', file=sys.stderr)
        return 2
    command, options_path = argv[0], argv[2]
    # No command search of this process, or of an entry it starts, looks in the current folder.
    os.environ[entries.NO_CWD_SEARCH] = '1'
    if command == 'status':
        _write(status.run(options_path))
        return 0
    options: dict | None = None
    envelope: object = None
    try:
        options = bridge_plan.load_options(options_path)
        # The plugin writes UTF-8, and the interpreter runs under `-I`, which ignores PYTHONUTF8 and PYTHONIOENCODING:
        # a text read would decode with the locale's code page.
        envelope = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        if not isinstance(envelope, dict):
            raise ValueError('the envelope is not a JSON object')
        answer = HANDLERS[command](options, envelope, Path(options['data_folder']))
    except Exception as error:  # noqa: BLE001 - every failure is answered, so the plugin can refuse on it.
        failure = f'{type(error).__name__}: {error}'
        answer = FAILED_ANSWERS[command](failure)
        _log_failure(command, options, envelope, failure)
    _write(json.dumps(answer) + '\n')
    return 0


def _log_failure(command: str, options: dict | None, envelope: object, failure: str) -> None:
    """Write the runner's own failure as its command's log line, with the refusal `failure` and the `error`, so no
    failure inside a command is silent; nothing is written when the options never named a data folder."""
    if not isinstance(options, dict):
        return
    try:
        data = Path(options['data_folder'])
        line = shared.log_line(None, command, envelope if isinstance(envelope, dict) else {}, refusals=['failure'])
        line['error'] = failure
        datafolder.append_log(data, line)
    except Exception:  # noqa: BLE001 - the log is evidence beside the answer; a lost line changes no answer.
        pass


def _write(text: str) -> None:
    """Write `text` to stdout as UTF-8, which the plugin reads, whatever the locale's code page; a character that
    cannot be encoded (a lone surrogate in a logged tool name) is written as its backslash escape, never a crash."""
    sys.stdout.buffer.write(text.encode('utf-8', errors='backslashreplace'))
    sys.stdout.buffer.flush()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
