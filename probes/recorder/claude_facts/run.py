"""Record the Claude Code fact of the typed bridge: `python probes/recorder/claude_facts/run.py [--payloads <folder>]`.

One session per sub-case, in a test home whose only plugin is the facts hook (`hook.py`, loaded by `--plugin-dir` on
every Bash and PowerShell call, before and after). The stub asks the Bash tool to run the sub-case's `cd` into the
fixture subfolder `<session>/work/sub`, made before the session, then `echo toolframe-probe`. The record of each
sub-case, `<prefix>-claude-cwd--<rep>`, carries `cwd_after_cd` (`moved`, `start-folder` or `reset`, read from the
second call's PreToolUse `cwd` and the `cd`'s tool result, which the record keeps) and `cd_target`, the subfolder
relative to the session's working folder. A record expects one of the readings that count (`moved`, `start-folder`);
a `start-folder` reading counts and names, in `stop`, the stop it calls for, and `stop` is null otherwise. A `reset`
record does not count: its verdict is `inconclusive`, and it writes no payload file, nor does any other record that
does not count. Claude Code
runs with `--debug`, and the record keeps the debug log's lines about the shell's folder and the skill folders it
loads, with a copy of the debug output itself as evidence, `claude_debug`. Exits 0 when no record failed, 1 when one failed, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, recorder, stub_model  # noqa: E402
from probes.recorder import claude_facts  # noqa: E402
from probes.recorder import opencode_facts as facts  # noqa: E402
from probes.recorder.opencode_facts.run import Facts  # noqa: E402

HERE = Path(__file__).resolve().parent
HOOK_TIMEOUT_S = 30
MATCHER = 'Bash|PowerShell'
FACT = 'claude-cwd'


def claude_hooks(python: str, hook_path: str, out: str, subfolder: str) -> dict:
    """The facts hook on every Bash and PowerShell call, before and after; the entry before the call carries
    `onFailure: "block"`, so a hook that fails to start or times out still blocks the call."""
    entry = {'type': 'command', 'command': python, 'args': ['-I', hook_path, out, subfolder],
             'timeout': HOOK_TIMEOUT_S}
    return {'hooks': {'PreToolUse': [{'matcher': MATCHER, 'hooks': [dict(entry, onFailure='block')]}],
                      'PostToolUse': [{'matcher': MATCHER, 'hooks': [dict(entry)]}]}}


def read_claude(folder: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(Path(folder).glob('*.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            continue
        if isinstance(data, dict):
            found.append((path, data))
    return found


def debug_lines(text: str) -> dict[str, list[str]]:
    """The lines of Claude Code's debug log a record keeps: those about the shell's folder, and the skill folders it
    loads."""
    lines = text.splitlines()
    return {
        'cwd': [line for line in lines if re.search(r'shell cwd|cwd was reset', line, re.IGNORECASE)],
        'skills': [line for line in lines if 'Loading skills from' in line],
    }


def pick(events: list[tuple[Path, dict]], event: str, command: str) -> tuple[Path, dict] | None:
    for path, data in events:
        if data.get('hook_event_name') == event and (data.get('tool_input') or {}).get('command') == command:
            return path, data
    return None


class ClaudeFacts(Facts):
    def install_claude(self, opened, subfolder: str) -> tuple[list[str], Path]:
        session = opened.session
        recordings = session.evidence / 'recordings'
        recordings.mkdir(parents=True, exist_ok=True)
        plugin = session.folder / 'facts-plugin'
        (plugin / '.claude-plugin').mkdir(parents=True)
        (plugin / 'hooks').mkdir()
        manifest = {'name': 'toolframe-facts', 'version': '0.1.0',
                    'description': 'Records the hook payload of each shell call and lets only the listed calls run.'}
        (plugin / '.claude-plugin' / 'plugin.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        shutil.copyfile(HERE / 'hook.py', plugin / 'hooks' / 'hook.py')
        hooks = claude_hooks(Path(self.settings.python).as_posix(), (plugin / 'hooks' / 'hook.py').as_posix(),
                             recordings.as_posix(), subfolder)
        (plugin / 'hooks' / 'hooks.json').write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
        # `--debug` writes Claude Code's debug log in the test home, which says why a shell's folder was reset.
        return [str(session.binary), '--debug', '--plugin-dir', plugin.as_posix(), *session.argv_tail], recordings

    def launch_claude(self, opened, argv: list[str], recordings: Path) -> dict:
        item = self.launch(opened, argv, recordings)
        item['claude_events'] = read_claude(recordings)
        logs = sorted((opened.session.test_home / 'claude-config' / 'debug').glob('*.txt'))
        text = '\n'.join(path.read_text(encoding='utf-8', errors='replace') for path in logs)
        item['debug'] = debug_lines(text)
        if text:
            copy = opened.session.evidence / 'claude-debug.txt'
            copy.write_text(text, encoding='utf-8')
            # Cited as `claude_debug`: an evidence key with `log` in its name is read as a request log of the stub.
            item['evidence']['claude_debug'] = self.rel(copy)
        return item

    def claude_cwd(self) -> None:
        sub = claude_facts.SUBFOLDER
        for rep, (name, command) in enumerate(claude_facts.SUBCASES, 1):
            steps = [stub_model.shell_step('claude', 'Bash', command),
                     stub_model.shell_step('claude', 'Bash', facts.PROBE_COMMAND), {'text': 'done'}]
            opened = self.open('claude', f'facts-claude-cwd-{name}', {'main': steps}, folders=(sub,))
            argv, recordings = self.install_claude(opened, sub)
            item = self.launch_claude(opened, argv, recordings)
            self.record_claude_cwd(item, rep, name, command)

    def record_claude_cwd(self, item: dict, rep: int, name: str, command: str) -> None:
        """The record of one sub-case, from the session's hook recordings, stub log and debug lines."""
        sub = claude_facts.SUBFOLDER
        work = item['session'].workdir
        events = item['claude_events']
        cd_pre = pick(events, 'PreToolUse', command)
        cd_post = pick(events, 'PostToolUse', command)
        probe_pre = pick(events, 'PreToolUse', facts.PROBE_COMMAND)
        cd_call, probe_call = self.call(item, 'main', 0), self.call(item, 'main', 1)
        cd_result = self.result(item, cd_call)
        probe_result = self.result(item, probe_call)
        cwd = probe_pre[1].get('cwd') if probe_pre else None
        decision = claude_facts.cwd_after_cd(cwd, work, sub, cd_result[0] if cd_result else None)
        reasons, inconclusive = [], []
        if cd_pre is None:
            reasons.append("no PreToolUse recording of the cd")
        if cd_post is None:
            reasons.append('no PostToolUse recording of the cd: it did not run')
        if probe_pre is None:
            reasons.append('no PreToolUse recording of the later call')
        if probe_pre is not None and probe_pre[1].get('tool_use_id') != probe_call:
            reasons.append("the later call's recording is not the stub's call")
        if not (probe_result and 'toolframe-probe' in probe_result[0]):
            reasons.append("the probe command's output is not in its tool result")
        if decision is None and probe_pre is not None:
            reasons.append(f'the later call\'s cwd {cwd!r} is neither the subfolder nor the working folder')
        if decision == 'reset':
            why = '; '.join(item['debug']['cwd'][:1]) or 'no line of the debug log names the shell folder'
            inconclusive.append("the cd's tool result says Claude Code reset the shell's folder, so the record does "
                                f'not count (debug log: {why})')
        # A start-folder reading counts, and calls for a stop: the payload's `cwd` would not follow the shell's folder.
        stop = claude_facts.START_FOLDER_STOP if decision == 'start-folder' else None
        fields = {
            'cwd_after_cd': decision, 'stop': stop, 'cd_target': sub, 'cd_command': command,
            'cwd_of_later_call': cwd, 'working_folder': str(work),
            'cwd_of_cd_call': cd_pre[1].get('cwd') if cd_pre else None,
            'cwd_after_cd_call_post': cd_post[1].get('cwd') if cd_post else None,
            'cd_tool_result': cd_result[0][:2000] if cd_result else None,
            'cd_tool_result_is_error': cd_result[1] if cd_result else None,
            'call_ids': [cd_call, probe_call],
            'debug_cwd_lines': item['debug']['cwd'],
            'debug_skill_folders': item['debug']['skills'],
        }
        payload_rel = None
        # A record that does not count (reset, or any other inconclusive ending) writes no payload file.
        if probe_pre is not None and not reasons and not inconclusive:
            scrub = self.scrub(item)
            try:
                payload_rel = self.write_payload('claude', FACT, name, facts.probe_id(self.prefix, FACT), rep,
                                                 probe_pre[1], scrub, hook_event='PreToolUse',
                                                 agent_folder=str(work), observed_cwd=cwd, cd_command=command,
                                                 cd_target=sub, cwd_after_cd=decision)
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
        fields['payload_file'] = payload_rel
        observed = {'cwd_after_cd': decision, 'stop': stop, 'cwd_of_later_call': cwd,
                    'cd_tool_result': fields['cd_tool_result'],
                    'probe_tool_result': probe_result[0][:2000] if probe_result else None}
        self.write_record(item, fact=FACT, rep=rep, subcase=name, command=command,
                          expected={'cwd_after_cd': list(claude_facts.COUNTING_READINGS), 'cd_target': sub},
                          observed=observed,
                          reasons=reasons, inconclusive=inconclusive, fields=fields,
                          evidence={'recording': self.rel(probe_pre[0]) if probe_pre else None,
                                    'cd_recording': self.rel(cd_pre[0]) if cd_pre else None,
                                    'cd_post_recording': self.rel(cd_post[0]) if cd_post else None})

    def run_claude(self) -> int:
        self.version('claude')
        self.claude_cwd()
        return 1 if 'fail' in self.verdicts else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record Claude Code's cwd after a cd into a subfolder.")
    parser.add_argument('--payloads', type=Path, default=recorder.PAYLOADS, help='where the payload files go')
    args = parser.parse_args(argv)
    try:
        return ClaudeFacts(args.payloads).run_claude()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
