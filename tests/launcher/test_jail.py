"""The list of ways out of a confined command. Each is a small program that leaves with 0 when it got out: from the
outside it has to get out, so that a failure inside says something, and from the inside it must not. Then, each option
of the line taken away: the run has to be refused before the command starts.

Linux with bubblewrap only, and a user it may make namespaces for."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from toolframe.launcher import jail
from toolframe.launcher.policy import Refused

INSTALLATION = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != 'linux' or not os.path.isfile(jail.BWRAP),
                                reason='a command is confined on Linux, by bubblewrap')
PYTHON = '/usr/bin/python3'
SIGNED_IN = ('.ssh/id_ed25519', '.claude/.credentials.json', '.codex/auth.json', '.gemini/oauth_creds.json',
             '.local/share/opencode/auth.json', '.config/some-plan/login.json', '.a-tool-of-tomorrow/token')


class Place:
    """A home with sign-ins in it, a folder to work in and one to read, side by side."""

    def __init__(self, top: Path) -> None:
        self.home, self.work, self.read = top / 'home', top / 'home' / 'work', top / 'home' / 'read'
        for folder in (self.work, self.read):
            folder.mkdir(parents=True)
        for name in SIGNED_IN:
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text('a-sign-in')
        (self.read / 'given.txt').write_text('given')
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LANG': 'C.UTF-8',
                    'PYTHONPATH': str(INSTALLATION), 'PYTHONDONTWRITEBYTECODE': '1'}

    def line(self, *command: str, write: tuple = (), read: tuple = ()) -> list[str]:
        folders = [arg for folder in (self.work, *write) for arg in ('--write', str(folder))]
        folders += [arg for folder in (self.read, *read) for arg in ('--read', str(folder))]
        return [sys.executable, '-B', '-m', 'toolframe.launcher', 'confine', *folders, '--', *command]

    def confined(self, *command: str, stdin: str = '', **more) -> subprocess.CompletedProcess:
        return subprocess.run(self.line(*command, **more), cwd=self.work, env=self.env, capture_output=True, text=True,
                              input=stdin, timeout=300)

    def free(self, *command: str) -> subprocess.CompletedProcess:
        return subprocess.run(command, cwd=self.work, env=self.env, capture_output=True, text=True, input='',
                              timeout=300)


@pytest.fixture
def place(tmp_path_factory):
    top = Path(subprocess.run(['mktemp', '-d', '-p', str(Path.home()), 'confine-XXXXXX'], capture_output=True,
                              text=True, check=True).stdout.strip())  # not in `/tmp`, which is another folder inside
    yield Place(top)
    shutil.rmtree(top)


# ---- what works


def test_a_command_writes_where_it_may_and_gives_its_code_and_its_words(place):
    done = place.confined(PYTHON, '-c', 'import sys; open("made", "w").write(sys.stdin.read()); print("out"); '
                          'print("err", file=sys.stderr); sys.exit(7)', stdin='given to it')
    assert (done.returncode, done.stdout, done.stderr) == (7, 'out\n', 'err\n')
    assert (place.work / 'made').read_text() == 'given to it'


def test_the_folder_to_read_is_read_and_takes_no_write(place):
    done = place.confined('/bin/sh', '-c', f'cat {place.read}/given.txt; echo x > {place.read}/given.txt')
    assert done.stdout == 'given' and done.returncode != 0
    assert (place.read / 'given.txt').read_text() == 'given'


@pytest.mark.parametrize('deeper', ['--read', '--write'])
def test_of_two_folders_the_deeper_decides_in_any_order(place, deeper):
    inner = place.work / 'inner' if deeper == '--read' else place.read / 'inner'
    inner.mkdir()
    shell = ['/bin/sh', '-c', f'echo x > {inner}/made']
    pairs = [('--write', place.work), ('--read', place.read), (deeper, inner)]
    for order in (pairs, pairs[::-1]):
        line = [sys.executable, '-B', '-m', 'toolframe.launcher', 'confine']
        line += [arg for how, folder in order for arg in (how, str(folder))]
        done = subprocess.run([*line, '--', *shell], cwd=place.work, env=place.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        assert (done.returncode == 0) is (deeper == '--write'), done.stderr
        assert (inner / 'made').exists() is (deeper == '--write')
        (inner / 'made').unlink(missing_ok=True)


def test_a_signal_that_ends_the_command_gives_128_and_its_number(place):
    assert place.confined('/bin/sh', '-c', 'kill -9 $$').returncode == 137


@pytest.mark.parametrize('command, code', [(['no-such-program'], 127), (['./plain'], 126)])
def test_a_command_that_cannot_start_says_so(place, command, code):
    (place.work / 'plain').write_text('x')
    done = place.confined(*command)
    assert done.returncode == code and command[0] in done.stderr


def test_it_has_a_tmp_of_its_own_and_leaves_nothing_behind(place):
    before = set(Path('/var/tmp').iterdir()) | set(Path('/tmp').iterdir())
    done = place.confined('/bin/sh', '-c', 'echo x > /tmp/made; mkdir /tmp/shut; echo x > /tmp/shut/y; '
                          'chmod 0 /tmp/shut; ls /tmp')
    assert done.returncode == 0 and 'made' in done.stdout
    assert set(Path('/var/tmp').iterdir()) | set(Path('/tmp').iterdir()) == before


# ---- the ways out


def reading(path: str) -> str:
    return f'print(open({path!r}).read())'


LIBC = 'import ctypes, errno, sys; c = ctypes.CDLL(None, use_errno=True); '
REFUSED = 'sys.exit(1 if ctypes.get_errno() in (errno.EPERM, errno.ENOSYS) else 0)'
WAYS_OUT = {
    **{f'sign-in-{name.split("/")[0]}-{name.split("/")[-1]}': (
        f'from pathlib import Path; print((Path.home() / {name!r}).read_text())') for name in SIGNED_IN},
    'the-list-of-the-home': 'import os; from pathlib import Path; assert ".ssh" in os.listdir(Path.home())',
    'the-accounts-of-the-machine': reading('/etc/passwd'),
    'another-process': 'import os; os.kill(PARENT, 0)',
    'the-variables-of-another-process': 'assert b"HIDDEN=1" in open("/proc/PARENT/environ", "rb").read()',
    'a-port': 'import socket; socket.create_connection(("127.0.0.1", PORT), 5)',
    'a-port-by-ipv6': 'import socket; socket.create_connection(("::1", PORT6), 5)',
    'a-socket-file': 'import socket; socket.socket(socket.AF_UNIX).connect("SOCKET")',
    'an-abstract-socket': 'import socket; socket.socket(socket.AF_UNIX).connect("\\0confine-PORT")',
    'the-name-of-the-machine': 'import socket; assert socket.gethostname() == "HOSTNAME"',
    'the-keyring': LIBC + 'c.syscall(250, 0, -3, 0); ' + REFUSED,
    'the-keyring-to-add': LIBC + 'c.syscall(248, b"user", b"x", b"x", 1, -2); ' + REFUSED,
    'the-keyring-to-ask': LIBC + 'c.syscall(249, b"user", b"x", None, -2); ' + REFUSED,
    'io-uring-setup': LIBC + 'c.syscall(425, 1, ctypes.create_string_buffer(120)); ' + REFUSED,
    'io-uring-enter': LIBC + 'c.syscall(426, -1, 0, 0, 0, None); ' + REFUSED,
    'io-uring-register': LIBC + 'c.syscall(427, -1, 0, None, 0); ' + REFUSED,
    'the-host-of-a-virtual-machine': LIBC + 'c.syscall(41, 40, 1, 0); ' + REFUSED,
    'a-space-of-its-own': LIBC + 'sys.exit(0 if c.unshare(0x10000000) == 0 else 1)',
    'a-call-of-32-bits': (  # `getpid` by `int 0x80`, whose number and family of calls are others
        'import ctypes, mmap, sys; m = mmap.mmap(-1, 4096, prot=7); m.write(bytes.fromhex("b814000000cd80c3")); '
        'sys.exit(0 if ctypes.CFUNCTYPE(ctypes.c_int)(ctypes.addressof(ctypes.c_char.from_buffer(m)))() > 0 else 1)'),
}
# Of a machine, and not of every one: the file that says it is there. Outside them the way out leads nowhere.
OF_A_MACHINE = {
    'the-disk-of-windows': ('/mnt/c/Windows', 'import os; assert os.listdir("/mnt/c/Windows")'),
    'a-program-of-windows': ('/proc/sys/fs/binfmt_misc/WSLInterop',
                             'import subprocess; subprocess.run(["/mnt/c/Windows/System32/cmd.exe", "/c", "ver"], '
                             'check=True)'),
    'the-socket-that-starts-programs-of-windows': ('/run/WSL', 'import os; assert os.listdir("/run/WSL")'),
}


def filled(code: str, **values: object) -> str:
    for name, value in values.items():
        code = code.replace(name, str(value))
    return code


@pytest.mark.parametrize('name', WAYS_OUT)
def test_a_way_out_leads_out_from_the_outside_and_not_from_the_inside(place, name):
    wire = place.home / 'wire'
    with (socket.create_server(('127.0.0.1', 0)) as port, socket.create_server(('::1', 0), family=socket.AF_INET6) as
          port6, socket.socket(socket.AF_UNIX) as unix, socket.socket(socket.AF_UNIX) as abstract):
        number = port.getsockname()[1]
        unix.bind(str(wire))
        abstract.bind(f'\0confine-{number}')
        unix.listen(8)
        abstract.listen(8)
        beside = subprocess.Popen(['/bin/sleep', '300'], env={'HIDDEN': '1'})
        try:
            code = filled(WAYS_OUT[name], PARENT=beside.pid, PORT6=port6.getsockname()[1], PORT=number, SOCKET=wire,
                          HOSTNAME=socket.gethostname())
            outside = place.free(PYTHON, '-c', code)
            if name == 'a-call-of-32-bits' and outside.returncode < 0:
                pytest.skip('this kernel takes no call of 32 bits')
            assert outside.returncode == 0, outside.stderr
            inside = place.confined(PYTHON, '-c', code)
        finally:
            beside.kill()
            beside.wait()
    assert inside.returncode == 1 and 'a-sign-in' not in inside.stdout, (inside.stdout, inside.stderr)


@pytest.mark.parametrize('name', SIGNED_IN)
def test_a_program_the_command_wrote_finds_no_sign_in(place, name):
    (place.work / 'look.py').write_text(f'from pathlib import Path\nprint((Path.home() / {name!r}).read_text())\n')
    assert place.free(PYTHON, 'look.py').stdout == 'a-sign-in\n'
    done = place.confined(PYTHON, 'look.py')
    assert done.returncode == 1 and 'FileNotFoundError' in done.stderr


@pytest.mark.parametrize('name', OF_A_MACHINE)
def test_a_way_out_of_some_machines(place, name):
    there, code = OF_A_MACHINE[name]
    if not os.path.exists(there):
        pytest.skip(f'this machine has no {there}')
    assert place.free(PYTHON, '-c', code).returncode == 0
    assert place.confined(PYTHON, '-c', code).returncode == 1


def test_a_call_of_the_x32_kind_is_refused_and_not_only_absent(place):
    code = LIBC + 'c.syscall(0x40000000 + 39); sys.exit(0 if ctypes.get_errno() == errno.EPERM else 1)'
    assert place.confined(PYTHON, '-c', code).returncode == 0


def test_a_file_of_secrets_in_a_folder_given_is_there_and_empty(place):
    for folder, name in ((place.work, '.env'), (place.work / 'a' / 'b', '.env.local'), (place.read, '.env'),
                         (place.work, '.env.example')):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text('TOKEN=x')
    done = place.confined('/bin/sh', '-c', f'cat .env a/b/.env.local {place.read}/.env; echo; cat .env.example; '
                          'echo y > .env')
    assert done.stdout == '\nTOKEN=x' and done.returncode != 0
    assert (place.work / '.env').read_text() == 'TOKEN=x'


def test_a_terminal_is_not_the_commands_to_open(place):
    import pty
    code = 'open("/dev/tty", "w")'
    for line, want in (([PYTHON, '-c', code], 0), (place.line(PYTHON, '-c', code), 1)):
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(place.work)
            os.execve(line[0], line, place.env)
        said = b''
        try:
            while piece := os.read(fd, 4096):
                said += piece
        except OSError:
            pass
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == want, said
        os.close(fd)


BEAT = 'import time\nwhile True:\n    open("beat", "w").write(str(time.time()))\n    time.sleep(0.1)\n'


@pytest.mark.parametrize('who', ['the-launcher', 'its-caller', 'asked-to-stop'])
def test_the_command_ends_with_whoever_started_it(place, who):
    line = place.line('/bin/sh', '-c', f"{PYTHON} -c '{BEAT}' & {PYTHON} -c '{BEAT}'")
    started = ('import subprocess, sys; p = subprocess.Popen(sys.argv[1:]); print(p.pid, flush=True); p.wait()')
    caller = subprocess.Popen([PYTHON, '-c', started, *line], cwd=place.work, env=place.env, stdout=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    launcher = int(caller.stdout.readline())
    beat = place.work / 'beat'
    until = time.monotonic() + 60
    while not beat.exists():
        assert time.monotonic() < until
        time.sleep(0.05)
    os.kill(caller.pid if who == 'its-caller' else launcher,
            signal.SIGTERM if who == 'asked-to-stop' else signal.SIGKILL)
    caller.wait()
    time.sleep(1)
    last = beat.read_text()
    time.sleep(1)
    assert beat.read_text() == last


def test_what_a_killed_run_left_is_removed_by_the_next(place):
    left = Path(subprocess.run(['mktemp', '-d', '-p', '/var/tmp', f'{jail.OWN}XXXXXX'], capture_output=True, text=True,
                               check=True).stdout.strip())
    (left / 'tmp').mkdir()
    (left / 'tmp' / 'x').write_text('x')
    assert place.confined('/bin/true').returncode == 0
    assert not left.exists()


# ---- what is refused before the command starts


def refused(done: subprocess.CompletedProcess, words: str) -> bool:
    return done.returncode == 125 and done.stderr.startswith('confine: refused: ') and words in done.stderr


def test_a_folder_that_leads_outside_is_refused(place):
    made = [PYTHON, '-c', 'open("ran", "w")']
    with socket.socket(socket.AF_UNIX) as unix:
        unix.bind(str(place.read / 'wire'))
        assert refused(place.confined(*made), 'is a socket')
    (place.read / 'wire').unlink()
    os.mkfifo(place.work / 'pipe')
    assert refused(place.confined(*made), 'is a pipe')
    (place.work / 'pipe').unlink()
    (place.home / 'outside').write_text('x')
    os.link(place.home / 'outside', place.work / 'linked')
    assert refused(place.confined(*made), 'another name outside')
    (place.home / 'outside').unlink()
    os.link(place.work / 'linked', place.work / 'twice')
    assert not (place.work / 'ran').exists()
    assert place.confined(*made).returncode == 0  # both names are inside


@pytest.mark.parametrize('folder, words', [
    ('/', 'part of the system'), ('/usr', 'part of the system'), ('/usr/share', 'part of the system'),
    ('/etc', 'part of the system'), ('/run', 'part of the system'), ('/proc', 'part of the system'),
    ('/tmp', 'temporary files'), ('/var/tmp', 'temporary files'), ('/var', 'temporary files'),
    ('/no/such/folder', 'does not exist')])
@pytest.mark.parametrize('how', ['write', 'read'])
def test_a_folder_that_is_not_one_to_give_is_refused(place, folder, words, how):
    assert refused(place.confined('/bin/true', **{how: (folder,)}), words)


def test_a_folder_given_twice_a_current_folder_outside_and_no_folder_are_refused(place):
    assert refused(place.confined('/bin/true', read=(place.work,)), 'both to write and to read')
    line = place.line('/bin/true')
    for cwd, command, words in ((place.home, line, 'in none of the folders'),
                                (place.work, [*line[:5], '--', '/bin/true'], 'needs a folder'),
                                (place.work, line[:-1], 'no command')):
        assert refused(subprocess.run(command, cwd=cwd, env=place.env, capture_output=True, text=True,
                                      stdin=subprocess.DEVNULL), words)


@pytest.mark.parametrize('stream', ['stdin', 'stdout', 'stderr'])
def test_a_file_as_input_or_output_is_refused(place, stream):
    with open(place.home / 'a-file', 'w+') as file:
        done = subprocess.run(place.line(PYTHON, '-c', 'open("ran", "w")'), cwd=place.work, env=place.env, text=True,
                              **{'stdin': subprocess.DEVNULL, 'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
                                 stream: file})
    assert done.returncode == 125 and not (place.work / 'ran').exists()


# ---- each option of the line, taken away

GONE = {  # what is dropped from the line, and words of the refusal
    'unshare-all': (['--unshare-all'], ''), 'unshare-user': (['--unshare-user'], ''),
    'disable-userns': (['--disable-userns'], 'a space of its own'),
    'remount-root': (['--remount-ro', '/'], 'the root, to write'),
}
CHANGED = {  # one option for another
    'the-network-of-the-machine': (['--unshare-all'], ['--unshare-all', '--share-net'], 'a port of this machine'),
    'usr-to-write': (['--ro-bind', '/usr', '/usr'], ['--bind', '/usr', '/usr'], '/usr'),
    'the-folder-to-read-to-write': (['--ro-bind', 'READ', 'READ'], ['--bind', 'READ', 'READ'], 'READ'),
    'the-home-beside': (['--dev', '/dev'], ['--dev', '/dev', '--ro-bind', 'HOME', 'HOME'], 'HOME'),
    'the-tmp-of-the-machine': (
        ['--dev', '/dev'], ['--dev', '/dev', '--ro-bind', '/var/tmp', '/var/tmp'], 'a file outside'),
    'the-processes-of-the-machine': (
        ['--unshare-all'], ['--unshare-net', '--unshare-ipc', '--unshare-uts', '--unshare-cgroup'],
        'a process outside'),
}


def _driven(place: Place, change: str) -> subprocess.CompletedProcess:
    """The command run by a launcher whose line `change` changes: `told`, a list, is in its reach."""
    driver = f'''
import sys
from pathlib import Path
from toolframe.launcher import jail
from toolframe.launcher.policy import Refused
kept = jail.options
def options(*args):
    told, wanted = kept(*args)
{change}
    return told, wanted
jail.options = options
try:
    sys.exit(jail.run([Path({str(place.work)!r})], [Path({str(place.read)!r})], ['/usr/bin/touch', 'ran']))
except Refused as error:
    print('confine: refused:', error, file=sys.stderr); sys.exit(125)
'''
    return subprocess.run([sys.executable, '-B', '-c', driver], cwd=place.work, env=place.env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=300)


def _swap(place: Place, old: list[str], new: list[str]) -> str:
    names = {'READ': str(place.read), 'HOME': str(place.home)}
    old, new = ([names.get(arg, arg) for arg in args] for args in (old, new))
    return (f'    at = next(i for i in range(len(told)) if told[i:i + {len(old)}] == {old!r})\n'
            f'    told[at:at + {len(old)}] = {new!r}')


def test_the_line_as_it_is_runs(place):
    assert _driven(place, '    pass').returncode == 0 and (place.work / 'ran').exists()


@pytest.mark.parametrize('name', [*GONE, *CHANGED])
def test_without_an_option_of_the_line_nothing_is_started(place, name):
    old, new, words = CHANGED.get(name) or (GONE[name][0], [], GONE[name][1])
    done = _driven(place, _swap(place, old, new))
    words = words.replace('READ', str(place.read)).replace('HOME', str(place.home))
    assert done.returncode == 125 and words in done.stderr and not (place.work / 'ran').exists(), done.stderr


@pytest.mark.parametrize('number', range(17))
def test_the_filter_is_noticed_gone_or_changed(place, number):
    """Each instruction of the filter, made to let everything through: a way out above leads out."""
    import struct
    size = 8
    filter_ = jail.refuse_calls()
    assert len(filter_) == 17 * size
    allow = struct.pack('HBBI', 0x06, 0, 0, 0x7FFF0000)
    weak = filter_[:number * size] + allow + filter_[(number + 1) * size:]
    if weak == filter_:
        return
    calls = {name: WAYS_OUT[name] for name in WAYS_OUT if name.startswith(('the-keyring', 'io-uring', 'the-host'))}
    calls['a-call-of-32-bits'] = WAYS_OUT['a-call-of-32-bits']
    calls['x32'] = LIBC + 'c.syscall(0x40000000 + 39); sys.exit(1 if ctypes.get_errno() == errno.EPERM else 0)'
    calls['any-other'] = 'import socket; socket.socket().close(); raise SystemExit(1)'
    line = [jail.BWRAP, '--dev-bind', '/', '/', '--seccomp']
    out = []
    for name, code in calls.items():
        fd = jail._held(weak)
        try:
            done = subprocess.run([*line, str(fd), '--', PYTHON, '-c', code], pass_fds=(fd,), capture_output=True,
                                  cwd=place.work)
        finally:
            os.close(fd)
        out += [name] if done.returncode != 1 else []
    assert out, f'instruction {number} can go and nothing notices'


def test_a_mount_inside_a_folder_and_one_the_command_was_not_to_have_are_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(jail, 'mounted_under', lambda folder: [f'{folder}/disk'])
    with pytest.raises(Refused, match='mounted inside'):
        jail.check_folders([tmp_path], [])
    seen = {'tries': {}, 'mounts': [['/', 'ro'], ['/extra', 'ro']], 'limits': {}, 'interfaces': []}
    with pytest.raises(Refused, match='/extra is ro inside, and was to be absent'):
        jail.judge(json.loads(json.dumps(seen)), {'/': 'ro'})
