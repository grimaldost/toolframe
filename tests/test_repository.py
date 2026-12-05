"""Facts about the tracked files themselves."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# A control byte other than tab, LF and the CR of a CRLF.
CONTROL = re.compile(rb'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n)')


def tracked_files() -> list[Path]:
    listed = subprocess.run(
        ['git', '-C', str(REPO), 'ls-files', '-z'], capture_output=True, check=True
    ).stdout.split(b'\0')
    return [REPO / name.decode('utf-8') for name in listed if name]


def test_no_tracked_file_holds_a_control_character():
    found = []
    for path in tracked_files():
        if not path.is_file():
            continue
        data = path.read_bytes()
        for hit in CONTROL.finditer(data):
            line = data.count(b'\n', 0, hit.start()) + 1
            found.append(f'{path.relative_to(REPO).as_posix()}:{line}: byte {hit.group(0)[:1]!r}')
    assert found == []


def readme_section(title: str) -> str:
    text = (REPO / 'README.md').read_text(encoding='utf-8')
    found = re.search(rf'^## {re.escape(title)}\n(.*?)(?=^## |\Z)', text, re.MULTILINE | re.DOTALL)
    assert found, title
    return ' '.join(found.group(1).split())


def test_an_adapter_is_told_to_report_its_hook_timeout():
    from probes import paths

    assert 'hook_timeout_s' in paths.Launch.__doc__
    assert 'hook_timeout_s' in readme_section('Writing an adapter')


def test_the_isolation_section_says_the_wsl_launchers_stay_reachable():
    section = readme_section('Isolation, as measured')
    assert 'System32' in section
    assert 'wsl.exe' in section and 'bash.exe' in section
    assert 'only the scripted commands run' in section


SECTION_MARK = chr(0xA7)
CITATION = re.compile(SECTION_MARK + r'|\bP[0-9]{1,2}\b')


def test_no_code_cites_an_unpublished_document_s_sections_or_task_names():
    """Docstrings, comments and help text describe a rule in place, never by a section mark or a task name of a
    document the public reader cannot see."""
    found = []
    for path in tracked_files():
        if path.suffix not in ('.py', '.js', '.toml') or 'payloads' in path.parts or not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if CITATION.search(line):
                found.append(f'{path.relative_to(REPO).as_posix()}:{number}: {line.strip()}')
    assert found == []


def test_the_citation_scan_sees_a_section_mark_and_a_task_name():
    assert CITATION.search(f'as spec {SECTION_MARK}9 says') and CITATION.search('P' + "8's records")
    assert not CITATION.search('the pr08/ folder') and not CITATION.search('PATH=1')


def test_the_control_scan_sees_a_backspace(tmp_path):
    assert CONTROL.search(b'rf\'\x08{name}\x08\'')
    assert CONTROL.search(b'line\rmore')
    assert not CONTROL.search(b'a\tb\r\nc\n')
