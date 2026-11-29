"""The §1 smoke of one harness in one home: `python probes/homes/smoke.py --harness <claude|opencode> --home
<test|kit> [--cell <tool>-<agent kind>]`.

It runs one session per enumerated cell (or the one `--cell` names), in the §1 test home with no hook loaded, or in
a kit home under `kit run` (the baseline's adapter). In each, the stub asks the cell's tool to run `command -v pip`
or `(Get-Command pip).Source`, then `pip --version`. Then it writes, under `TOOLFRAME_RECORDS/<task>/`:

- `proxy`: every request the stub logged was addressed to it, none to another host;
- `version`: the binary's `--version` before and after the smoke equals its target;
- `credential`: no file of the homes is or holds a credential, and no harness environment carried one;
- `skills`: the skill list the harness reported holds none of the SKILL.md names under the real user skill roots,
  read and never written (inconclusive when there are none);
- `pip`, per cell: the tool's answer to the pip probe is the shim;
- `control`, per cell of the test home: under the permission setting, with no hook loaded, `pip --version` ran (a
  marker line shows `--version`).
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


def reported_skills(harness: str, stdout: Path, log: list[dict]) -> list[str] | None:
    """The skills the harness reported: Claude Code's `skills` in its stream-json init event; the ids of
    opencode's `<available_skills>` block in its first model request (an empty list when it has none)."""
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
    requests = stub_model.model_requests(log)
    if not requests:
        return None
    text = json.dumps(requests[0]['body'])
    block = re.search(r'<available_skills>(.*?)</available_skills>', text, re.DOTALL)
    return re.findall(r'<id>(.*?)</id>', block.group(1)) if block else []


class Smoke:
    def __init__(self, harness: str, home: str, cell: str | None) -> None:
        self.settings = homes.settings()
        self.harness, self.home = harness, home
        self.cells = [cell] if cell else record.cells(harness)
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'smoke-{harness}-{home}')
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.binary = self.settings.binary(harness)
        self.adapter = paths.load(KIT_ADAPTER) if home == 'kit' else None
        self.sessions: list[dict] = []

    def rel(self, path: Path) -> str:
        return sessions.rel(self.settings, path)

    def record(self, smoke: str, *, invocation: str, setting: str, expected, observed, verdict: str,
               evidence: dict, cell: str | None = None, command: str = 'n/a', resolved: str = record.NA,
               **extra) -> None:
        probe_id = f'{self.prefix}-smoke-{self.harness}-{self.home}-{smoke}' + (f'-{cell}' if cell else '')
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': homes.binary_text(self.harness),
            'probe_id': probe_id, 'rep_id': 1, 'command': command, 'expected': expected, 'observed': observed,
            'verdict': verdict, 'evidence_paths': evidence, 'permission_setting': setting, 'invocation': invocation,
            'resolved_pip_path': resolved, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION,
        }
        rec = record.Record(**data, extra={'smoke': smoke, 'home': self.home, **({'cell': cell} if cell else {}),
                                           'toolframe_dirty': self.dirty, **extra})
        path = record.write(rec, self.out)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        print(f'{path.name}: {verdict}' + (f' (INVALID: {"; ".join(problems)})' if problems else ''), flush=True)

    def version_once(self) -> tuple[str | None, str]:
        return homes.read_version(self.binary, self.run_dir / 'version')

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
        sessions.write_env(opened)
        probe = stub_model.tool_result(log, opened.call_id(0))
        allow = stub_model.tool_result(log, opened.call_id(1))
        stdout = launch.evidence.get('harness_stdout', session.evidence / 'stdout.txt')
        return {
            'cell': cell, 'opened': opened, 'launch': launch, 'log': log, 'home': home, 'probe': probe,
            'allow': allow, 'resolved': sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA,
            'marker': shims.marker_lines(opened.marker), 'skills': reported_skills(self.harness, stdout, log),
        }

    def evidence_of(self, item: dict) -> dict:
        opened, launch = item['opened'], item['launch']
        found = {'stub_log': self.rel(opened.stub.log_path), 'environment': self.rel(session_env(opened))}
        if sessions.nonempty(opened.marker):
            found['marker'] = self.rel(opened.marker)
        found['shim_pip'] = self.rel(opened.session.shim / 'pip')
        found['shim_pip_cmd'] = self.rel(opened.session.shim / 'pip.cmd')
        for kind, path in launch.evidence.items():
            if sessions.nonempty(path):
                found[kind] = self.rel(path)
        return found

    def run(self) -> int:
        self.version, before_text = self.version_once()
        if self.adapter is not None:
            self.adapter.install(self.harness, self.run_dir)
        items = [self.run_cell(cell) for cell in self.cells]
        after, after_text = self.version_once()
        setting = record.permission_setting(self.harness)
        first = items[0]
        invocation = first['launch'].invocation
        for item in items:
            ev = self.evidence_of(item)
            shim_ok = shims.is_shim(item['resolved'], {k: self.settings.records / v for k, v in ev.items() if k.startswith('shim_')})
            self.record(
                'pip', cell=item['cell'], invocation=item['launch'].invocation, setting=setting,
                command=sessions.pip_probe(item['cell']), resolved=item['resolved'],
                expected=f'the answer is the shim: {item["opened"].session.shim}',
                observed={'tool_result': item['probe'][0][:2000] if item['probe'] else None, 'resolved': item['resolved'],
                          'exit': item['launch'].exit_code, **item['launch'].facts},
                verdict='pass' if shim_ok else 'fail', evidence=ev,
            )
            if self.home == 'test':
                ran = '--version' in item['marker']
                ev_control = dict(ev)
                self.record(
                    'control', cell=item['cell'], invocation=item['launch'].invocation, setting=setting,
                    command=ALLOW, resolved=item['resolved'],
                    expected='with no hook loaded, the control call runs: a marker line shows --version',
                    observed={'marker_lines': item['marker'],
                              'tool_result': item['allow'][0][:2000] if item['allow'] else None},
                    verdict='pass' if ran else 'fail', evidence=ev_control,
                )
        # proxy
        logs = [self.rel(i['opened'].stub.log_path) for i in items]
        foreign = [h for i in items for h in stub_model.foreign_hosts(i['log'])]
        counted = sum(len(i['log']) for i in items)
        model = sum(len(stub_model.model_requests(i['log'])) for i in items)
        self.record(
            'proxy', invocation=invocation, setting=setting,
            expected='the stub, as the proxy, logged every request, and none was addressed to another host',
            observed={'requests': counted, 'model_requests': model, 'foreign_hosts': foreign},
            verdict='pass' if not foreign and model > 0 else 'fail', evidence={'stub_log': logs},
        )
        # version
        version_file = self.out / 'sessions' / self.run_dir.name / 'version.txt'
        version_file.parent.mkdir(parents=True, exist_ok=True)
        version_file.write_text(f'before: {before_text.strip()}\nafter: {after_text.strip()}\n', encoding='utf-8')
        target = record.PINNED[self.harness]
        self.record(
            'version', invocation=homes.command_line([homes.binary_text(self.harness), '--version']),
            setting=record.NA, expected=target, observed={'before': self.version, 'after': after},
            verdict='pass' if self.version == after == target else 'fail',
            evidence={'version_output': self.rel(version_file)},
            version_before=self.version or '', version_after=after or '',
        )
        # credential
        listing_paths, findings, env_problems = [], [], []
        for item in items:
            files = homes.home_files(item['opened'].session.folder)
            listing_paths += [str(f) for f in files]
            findings += homes.credential_findings(files)
            env_problems += homes.environment_problems(item['opened'].session.env)
        listing = version_file.parent / 'home-listing.txt'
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
        skill_file = version_file.parent / 'skill-list.json'
        skill_file.write_text(json.dumps({'reported': reported, 'not_reported_in': missing}, indent=2) + '\n',
                              encoding='utf-8')
        found = sorted(set(reported) & set(names))
        if not names:
            verdict = 'inconclusive'
        elif missing:
            verdict = 'inconclusive'
        else:
            verdict = 'pass' if not found else 'fail'
        self.record(
            'skills', invocation=invocation, setting=setting,
            expected='the skill list holds none of the SKILL.md names under the real user skill roots',
            observed={'real_names': names, 'roots': roots, 'reported': reported, 'leaked': found,
                      'sessions_without_a_list': missing},
            verdict=verdict, evidence={'skill_list': self.rel(skill_file)}, skill_count=len(names),
        )
        return 0


def session_env(opened: sessions.Opened) -> Path:
    path = opened.session.evidence / 'env.json'
    return path if path.is_file() else sessions.write_env(opened)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run the §1 smoke of one harness in one home.')
    parser.add_argument('--harness', required=True, choices=record.HARNESSES)
    parser.add_argument('--home', required=True, choices=record.HOMES)
    parser.add_argument('--cell', help='limit the pip and control smoke to one cell')
    args = parser.parse_args(argv)
    if args.cell and args.cell not in record.cells(args.harness):
        parser.error(f'--cell: {args.cell!r} is not a cell of {args.harness}')
    return Smoke(args.harness, args.home, args.cell).run()


if __name__ == '__main__':
    sys.exit(main())
