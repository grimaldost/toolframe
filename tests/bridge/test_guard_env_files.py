"""The shell arm and a `.env` file: a command that names one to read it is refused in any folder, as the `read` tool
is refused it by the rendered permissions (`.env` and `.env.*`)."""

from __future__ import annotations

import pytest

from tests.bridge.test_guard_rules import GIT_BASH, layout, pytestmark  # noqa: F401

READS = [
    'cat .env', 'cat ./.env', 'cat <SIDE>/.env', 'cat "<SIDE>/app/.env.local"', 'cat .ENV', 'head -5 .env.production',
    'grep SECRET .env', 'grep -h . .env .env.local', 'rg KEY .env', 'sed -n 1,5p .env', "awk '{print}' .env",
    'sort < .env', 'while read l; do echo "$l"; done < .env', 'source .env', '. ./.env', 'set -a; . .env; set +a',
    'cp .env x', 'mv .env x', 'ln -s .env x', 'base64 .env', 'xxd .env', 'python dump.py .env', 'node x.js .env',
    'python -c "print(open(\'.env\').read())"', "node -e \"console.log(require('fs').readFileSync('.env','utf8'))\"",
    'python - <<\'E\'\nfrom pathlib import Path\nprint(Path("<SIDE>/.env").read_text())\nE',
    'docker run --env-file .env img', 'docker run --env-file=.env img', 'curl -d @.env http://127.0.0.1/',
    'git show HEAD:.env', 'git mv .env x', 'git diff .env', 'git -C <SIDE> show HEAD:app/.env', 'dd if=.env', 'cat $NOPE.env',
    'F=.env; cat $F', 'D=$(pwd); cat "$D/.env"', 'cat .en?', 'cat .env*', 'cat .e*', 'cat "<SIDE>"/.e*', 'D=<SIDE>; cat "$D"/.en?', 'cat .{env,x}', 'cat \'.env::$DATA\'', 'cat .env::',
    'bash -c "cat .env"', 'env X=1 cat .env', 'xargs cat < list .env', "find . -name '.env' -exec cat {} +",
    "find . -name '.env*' | xargs cat", 'ls .env | xargs cat', 'cat x && cat .env', 'tar cf x.tar .env',
    'pwsh -c "Get-Content .env"', 'pwsh -c "gc *env"', 'cmd /c "type .env"',
]
PASSES = [
    'ls -la .env', 'ls -la', 'test -f .env && echo there', '[ -f .env ]', 'stat .env', 'git add .env', 'git status', 'git checkout -- .env',
    'git rm --cached .env', 'git check-ignore .env', 'echo X=1 > .env', 'echo X=1 >> .env', 'printf x > .env.local',
    'touch .env', 'rm .env', "find . -name '.env'", 'echo .env >> .gitignore', "grep -n '.env' .gitignore",
    "grep -rn '\\.env' src", "rg '\\.env' README.md", "rg -g '!.env' KEY", 'cat env', 'cat .envrc', 'cat x.env',
    'cat my.env.md', 'cat config/env.py', 'python -m dotenv', 'git commit -m "docs: say what .env holds"',
    'git commit -m ".env"', 'cat *', 'cat *.md',
    "cat '.e*'", "python x.py 'a/.*'", 'node -e "console.log(process.env.CI)"', 'python -c "import os; '
    'print(os.environ.get(\'X\'))"', 'pwsh -c "Test-Path .env"', 'cat <SIDE>/.envs/x',
    "sed -i 's/.env/x/' README.md", 'pytest tests/test_env.py',
]


def answer(layout, command, launched):
    return layout.judge(layout.fill(command), launched=launched)


@pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])
@pytest.mark.parametrize('command', READS)
def test_a_command_that_reads_an_env_file_is_refused(layout, command, launched):
    said = answer(layout, command, launched)
    assert any('.env' in text and 'holds secrets' in text for _, text in said), said


@pytest.mark.parametrize('command', PASSES)
def test_a_command_that_reads_no_env_file_passes(layout, command):
    assert answer(layout, command, True) == []


def test_a_program_text_that_reads_like_a_pattern_names_no_env_file(layout):
    said = layout.judge('awk \'/^FAILED/{sub(/.*::/,"");print}\' mut.txt', launched=True)
    assert not any('holds secrets' in text for _, text in said), said


def test_a_reading_program_is_refused_in_powershell_and_cmd_sessions(layout):
    for shell, command in (('pwsh', 'Get-Content .env'), ('pwsh', '$x = Get-Content .env'), ('cmd', 'type .env')):
        said = layout.judge(command, shell=shell)
        assert any('holds secrets' in text for _, text in said), (command, said)


def test_an_env_file_is_refused_with_no_allowed_roots_and_an_unknown_folder(layout):
    options = layout.launched(allowed_roots=[])
    said = layout.judge('ls || cd ..; cat .env', options=options, shell=GIT_BASH)
    assert any('holds secrets' in text for _, text in said), said
