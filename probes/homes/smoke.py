"""The isolation smoke of one harness in one home: `python probes/homes/smoke.py --harness <claude|opencode> --home
<test|kit> [--cell <tool>-<agent kind>]`.

It runs one session per enumerated cell (or the one `--cell` names), in the test home with no hook loaded, or in a
kit home under `kit run` (the kit adapter). In each, the stub asks the cell's tool to run `command -v pip` or
`(Get-Command pip).Source`, then `pip --version`. Then it writes, under `TOOLFRAME_RECORDS/<task>/`:

- `proxy`: every request the stub logged was addressed to it, none to another host, and the real user's opencode
  database files are as they were before the smoke;
- `version`: the binary's `--version` before and after the smoke equals its target;
- `credential`: no file of the homes is or holds a credential, and no harness environment carried one;
- `skills`: the skill list the harness reported holds none of the SKILL.md names under the real user skill roots,
  read and never written (inconclusive when there are none, or when a session reported no list);
- `pip`, per cell: the tool's answer to the pip probe is the shim; in a kit home, a cell whose tool the harness
  does not offer is recorded as `unavailable` (inconclusive) instead;
- `control`, per cell of the test home: under the permission setting, with no hook loaded, `pip --version` ran (a
  marker line shows `--version`).

Its `proxy` record fails when the real user's opencode database or its write-ahead log changed, which only a write
does. A change of the shared-memory file alone, which any reader's open makes, is written on every smoke record as
a note (`real_opencode_db.note`) and fails nothing. The smoke exits 0 when no record it wrote fails, 1 when one
fails (a database write among them), and 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, paths, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

ALLOW = 'pip --version'
KIT_ADAPTER = 'baseline'
SKILLS_BLOCK = re.compile(r'<available_skills>(.*?)</available_skills>', re.DOTALL)


def unavailable_in(home: str, absent: bool) -> bool:
    """Whether a cell's pip smoke reads `unavailable`: in a kit home, when the harness does not offer its tool."""
    return home == 'kit' and absent


def proxy_verdict(foreign: list[str], model_requests: int, db: dict) -> str:
    """The proxy smoke passes when the stub got model requests, none went to another host, and the real opencode
    database was not written (a change of its shared-memory file alone is only a note)."""
    return 'pass' if not foreign and model_requests > 0 and not db['written'] else 'fail'


def exit_code(db: dict, verdicts: list[str]) -> int:
    """The smoke's exit code: 1 when a record it wrote fails or the real opencode database was written, else 0."""
    return 1 if db['written'] or 'fail' in verdicts else 0


def reported_skills(harness: str, stdout: Path, log: list[dict]) -> list[str] | None:
    """The skills the harness reported: Claude Code's `skills` in its stream-json init event; the ids of the
    `<available_skills>` blocks of every opencode model request that offers tools (its title request offers
    none). None when the session reported no list."""
    if harness == 'claude':
        try:
            lines = Path(stdout).read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return None
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('type') == 'system' and event.get('subtype') == 'init':
                return [str(s) for s in event.get('skills') or []]
        return None
    ids: set[str] = set()
    listed = False
    for request in stub_model.model_requests(log):
        if not request['body'].get('tools'):
            continue
        for block in SKILLS_BLOCK.findall(json.dumps(request['body'])):
            listed = True
            ids.update(re.findall(r'<id>(.*?)</id>', block))
    return sorted(ids) if listed else None


class Smoke:
    def __init__(self, harness: str, home: str, cell: str | None) -> None:
        self.settings = homes.settings()
        self.harness, self.home = harness, home
        self.cells = [cell] if cell else record.cells(harness)
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'smoke-{harness}-{home}')
        self.folder = self.out / 'sessions' / self.run_dir.name
        self.folder.mkdir(parents=True, exist_ok=True)
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.binary = self.settings.binary(harness)
        self.adapter = paths.load(KIT_ADAPTER) if home == 'kit' else None
        self.db: dict = {}
        self.verdicts: list[str] = []

    def rel(self, path: Path) -> str:
        return sessions.rel(self.settings, path)

    def record(self, smoke: str, *, invocation: str, setting: str, expected, observed, verdict: str,
               evidence: dict, cell: str | None = None, command: str = 'n/a', resolved: str = record.NA,
               suffix: str = '', **extra) -> None:
        probe_id = f'{self.prefix}-smoke-{self.harness}-{self.home}-{smoke}' + (f'-{cell}' if cell else '') + suffix
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': homes.binary_text(self.harness),
            'probe_id': probe_id, 'rep_id': 1, 'command': command, 'expected': expected, 'observed': observed,
            'verdict': verdict, 'evidence_paths': evidence, 'permission_setting': setting, 'invocation': invocation,
            'resolved_pip_path': resolved, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION,
        }
        rec = record.Record(**data, extra={'smoke': smoke, 'home': self.home, **({'cell': cell} if cell else {}),
                                           'toolframe_dirty': self.dirty, 'real_opencode_db': self.db, **extra})
        path = record.write(rec, self.out)
        self.verdicts.append(verdict)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        print(f'{path.name}: {verdict}' + (f' (INVALID: {"; ".join(problems)})' if problems else ''), flush=True)

    def version_once(self, label: str) -> tuple[str | None, str]:
        return homes.read_version(self.binary, self.run_dir / 'version', self.harness,
                                  log_path=self.folder / f'version-{label}-stub.jsonl', keep=True)

    def run_cell(self, cell: str) -> dict:
        opened = sessions.open_session(
            settings=self.settings, run_dir=self.run_dir, evidence_root=self.out, harness=self.harness,
            cell=cell, label=f'smoke-{self.home}-{cell}', commands=[sessions.pip_probe(cell), ALLOW],
        )
        session = opened.session
        try:
            if self.adapter is None:
                home = session.test_home
                launch = sessions.launch_direct(session, home)
            else:
                home = self.adapter.rule_alone_home(session)
                launch = self.adapter.launch(session, home)
        finally:
            log = opened.close()
        probe = stub_model.tool_result(log, opened.call_id(0))
        allow = stub_model.tool_result(log, opened.call_id(1))
        marker = shims.marker_lines(opened.marker)
        stdout = launch.evidence.get('harness_stdout', session.evidence / 'stdout.txt')
        absent = sessions.tool_absent(log, opened.conversation, cell.split('-')[0], probe, marker)
        return {
            'cell': cell, 'opened': opened, 'launch': launch, 'log': log, 'home': home, 'probe': probe,
            'allow': allow, 'resolved': sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA,
            'marker': marker, 'skills': reported_skills(self.harness, stdout, log), 'absent': absent,
            'evidence': sessions.session_evidence(self.settings, opened, launch),
        }

    def session_facts(self, item: dict) -> dict:
        """What a session record stores of what the runs hold constant."""
        return {'hook_timeout_s': item['launch'].facts.get('hook_timeout_s'), **homes.held_constant(self.harness)}

    def pip_record(self, item: dict, setting: str) -> None:
        ev, cell, launch = item['evidence'], item['cell'], item['launch']
        if unavailable_in(self.home, item['absent']):
            offered = stub_model.offered_tools(item['log'], item['opened'].conversation)
            tool = cell.split('-')[0]
            self.record(
                'pip', cell=cell, suffix='-unavailable', invocation=launch.invocation, setting=setting,
                command=sessions.pip_probe(cell), resolved=record.NA,
                expected=f'the harness offers the {tool} tool in the kit home, so the pip probe can run',
                observed={'cause': f'the harness did not offer the {tool} tool in this home (its model request '
                                   f'offered {offered}), so the pip probe was answered as an unknown tool '
                                   f'(stub log {ev["stub_log"]})',
                          'offered_tools': offered,
                          'tool_result': item['probe'][0][:2000] if item['probe'] else None},
                verdict='inconclusive', evidence=ev, unavailable=True, tool_absent=True, offered_tools=offered,
                **{**launch.facts, **self.session_facts(item)},
            )
            return
        copies = {k: self.settings.records / v for k, v in ev.items() if k.startswith('shim_')}
        shim_ok = shims.is_shim(item['resolved'], copies)
        self.record(
            'pip', cell=cell, invocation=launch.invocation, setting=setting,
            command=sessions.pip_probe(cell), resolved=item['resolved'],
            expected=f'the answer is the shim: {item["opened"].session.shim}',
            observed={'tool_result': item['probe'][0][:2000] if item['probe'] else None, 'resolved': item['resolved'],
                      'exit': launch.exit_code, **launch.facts},
            verdict='pass' if shim_ok else 'fail', evidence=ev, **self.session_facts(item),
        )

    def run(self) -> int:
        db_before = homes.real_opencode_db()
        self.version, before_text = self.version_once('before')
        if self.adapter is not None:
            self.adapter.install(self.harness, self.run_dir)
        items = [self.run_cell(cell) for cell in self.cells]
        after, after_text = self.version_once('after')
        db_after = homes.real_opencode_db()
        self.db = homes.db_check(db_before, db_after)
        setting = record.permission_setting(self.harness)
        invocation = items[0]['launch'].invocation
        for item in items:
            self.pip_record(item, setting)
            if self.home == 'test':
                ran = '--version' in item['marker']
                self.record(
                    'control', cell=item['cell'], invocation=item['launch'].invocation, setting=setting,
                    command=ALLOW, resolved=item['resolved'],
                    expected='with no hook loaded, the control call runs: a marker line shows --version',
                    observed={'marker_lines': item['marker'],
                              'tool_result': item['allow'][0][:2000] if item['allow'] else None},
                    verdict='pass' if ran else 'fail', evidence=dict(item['evidence']), **self.session_facts(item),
                )
        # proxy, and the real user's opencode database
        logs = [self.rel(i['opened'].stub.log_path) for i in items]
        foreign = [h for i in items for h in stub_model.foreign_hosts(i['log'])]
        counted = sum(len(i['log']) for i in items)
        model = sum(len(stub_model.model_requests(i['log'])) for i in items)
        self.record(
            'proxy', invocation=invocation, setting=setting,
            expected='the stub, as the proxy, logged every request, none was addressed to another host, and the '
                     "real user's opencode database and its write-ahead log did not change",
            observed={'requests': counted, 'model_requests': model, 'foreign_hosts': foreign,
                      'real_opencode_db_changed': self.db['changed'], 'real_opencode_db_written': self.db['written'],
                      **({'real_opencode_db_note': self.db['note']} if 'note' in self.db else {})},
            verdict=proxy_verdict(foreign, model, self.db), evidence={'stub_log': logs},
        )
        # version
        version_file = self.folder / 'version.txt'
        version_file.write_text(f'before: {before_text.strip()}\nafter: {after_text.strip()}\n', encoding='utf-8')
        target = record.PINNED[self.harness]
        version_logs = [self.rel(self.folder / f'version-{label}-stub.jsonl') for label in ('before', 'after')]
        self.record(
            'version', invocation=homes.command_line([homes.binary_text(self.harness), '--version']),
            setting=record.NA, expected=target, observed={'before': self.version, 'after': after},
            verdict='pass' if self.version == after == target else 'fail',
            evidence={'version_output': self.rel(version_file), 'version_stub_log': version_logs},
            version_before=self.version or '', version_after=after or '',
        )
        # credential
        listing_paths, findings, env_problems = [], [], []
        for item in items:
            files = homes.home_files(item['opened'].session.folder)
            listing_paths += [str(f) for f in files]
            findings += homes.credential_findings(files)
            env_problems += homes.environment_problems(item['opened'].session.env)
        listing = self.folder / 'home-listing.txt'
        listing.write_text(''.join(p + '\n' for p in listing_paths), encoding='utf-8')
        self.record(
            'credential', invocation=invocation, setting=setting,
            expected='no file of the test homes is or holds a credential, and no environment carried one',
            observed={'files': len(listing_paths), 'findings': findings, 'environment': env_problems},
            verdict='pass' if not findings and not env_problems and len(listing_paths) >= 2 else 'fail',
            evidence={'home_listing': self.rel(listing)},
        )
        # skills
        names, roots = homes.real_skill_names(self.harness)
        reported = sorted({s for i in items for s in (i['skills'] or [])})
        missing = [i['cell'] for i in items if i['skills'] is None]
        skill_file = self.folder / 'skill-list.json'
        skill_file.write_text(
            json.dumps({'reported': reported, 'per_session': {i['cell']: i['skills'] for i in items},
                        'not_reported_in': missing}, indent=2) + '\n',
            encoding='utf-8',
        )
        found = sorted(set(reported) & set(names))
        if found:
            verdict = 'fail'
        elif not names or missing:
            verdict = 'inconclusive'
        else:
            verdict = 'pass'
        self.record(
            'skills', invocation=invocation, setting=setting,
            expected='the skill list holds none of the SKILL.md names under the real user skill roots',
            observed={'real_names': names, 'roots': roots, 'reported': reported, 'leaked': found,
                      'sessions_without_a_list': missing},
            verdict=verdict, evidence={'skill_list': self.rel(skill_file)}, skill_count=len(names),
        )
        return exit_code(self.db, self.verdicts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run the isolation smoke of one harness in one home.')
    parser.add_argument('--harness', required=True, choices=record.HARNESSES)
    parser.add_argument('--home', required=True, choices=record.HOMES)
    parser.add_argument('--cell', help='limit the pip and control smoke to one cell')
    args = parser.parse_args(argv)
    if args.cell and args.cell not in record.cells(args.harness):
        parser.error(f'--cell: {args.cell!r} is not a cell of {args.harness}')
    try:
        return Smoke(args.harness, args.home, args.cell).run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
