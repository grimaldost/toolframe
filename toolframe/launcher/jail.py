"""A command confined by bubblewrap, on Linux: it sees only the folders it is given, and no network.

`run` opens `bwrap` once. The first program inside is `inside.py`, of this package: it tries to reach what was planted
outside for this run (a file, a variable, a process, a local port, a socket file, a folder that may only be read) and
says what it saw, every mount and its own limits. Only when all of it is as asked does the command start, in its place.

What the line of `bwrap` holds, each with the case of `tests/launcher/test_jail.py` that notices it gone:

- No path exists inside but the system's programs (`/usr`), a few files of `/etc`, a `/tmp` of its own and the folders
  given. The root, `/usr` and the folders to read take no write. Of two folders, one in the other, the deeper decides.
- A `.env` file of a folder given is there, and empty (`tree.TEMPLATES` apart).
- No process, variable, network interface, port or abstract socket of the machine is there.
- The command has no permission of an administrator and can make no space of its own where it would.
- `refuse_calls`: the system calls that go round the rest.

It is not a machine of its own: a hole of the kernel goes through it. What the command writes in a folder stays there,
written by whoever it was: nobody outside should run a program, or git, in it without thinking.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

with contextlib.suppress(ImportError):  # Windows has none, and `check_machine` refuses there
    import fcntl

from toolframe.launcher import tree
from toolframe.launcher.policy import Refused

REFUSED = 125  # the exit code of a command that was not started, because it would not have been confined
BWRAP = '/usr/bin/bwrap'
PYTHON = '/usr/bin/python3'
LEAST = (0, 8)  # the first bubblewrap with `--disable-userns`
INSIDE = Path(__file__).with_name('inside.py')
WHERE = '/.confine/inside.py'
# Of `/etc`, what programs need to start, to read a certificate and to tell the time.
ETC = ('ld.so.cache', 'ld.so.conf', 'ld.so.conf.d', 'ssl', 'ca-certificates', 'alternatives', 'localtime',
       'nsswitch.conf')
LINKS = ('bin', 'sbin', 'lib', 'lib64', 'lib32', 'libx32')
SYSTEM = ('/usr', '/etc', '/proc', '/dev', '/sys', '/run', '/boot', *(f'/{name}' for name in LINKS))
WAIT_S = 120  # for the first program inside to say what it saw: a guard against one that hangs, not a limit it nears
PR_SET_PDEATHSIG = 1
OWN = 'toolframe-confine-'  # the folder a run makes in `/var/tmp`, which is on the disk, for its `/tmp` and its plants


def refuse_calls() -> bytes:
    """The filter of system calls (x86_64), a program of 17 instructions for the kernel:

    - 0 to 2: a call made the 32-bit way is refused, whatever it asks: its numbers are others, and none is checked here
    - 3 and 4: so is one of the `x32` way, which has numbers of its own
    - 5 to 7: the kernel's keyring (`add_key`, `request_key`, `keyctl`), which is the account's and no namespace's
    - 8 to 10: `io_uring` is answered as absent, since it opens sockets this filter does not see
    - 11 to 13: a socket of the family 40 (`AF_VSOCK`), which reaches the host of a virtual machine, Windows under WSL
    - 14 to 16: the three answers, refused, absent and allowed
    """
    def op(code: int, k: int, yes: int = 0, no: int = 0) -> bytes:
        return struct.pack('HBBI', code, yes, no, k)
    load, equal, least, give = 0x20, 0x15, 0x35, 0x06
    refuse, absent, allow = 0x00050001, 0x00050026, 0x7FFF0000
    return b''.join([
        op(load, 4), op(equal, 0xC000003E, 1, 0), op(give, refuse),
        op(load, 0), op(least, 0x40000000, 9, 0),
        op(equal, 248, 8, 0), op(equal, 249, 7, 0), op(equal, 250, 6, 0),
        op(equal, 425, 6, 0), op(equal, 426, 5, 0), op(equal, 427, 4, 0),
        op(equal, 41, 0, 4), op(load, 16), op(equal, 40, 0, 2),
        op(give, refuse), op(give, absent), op(give, allow)])


# ---- what is asked of this machine


def check_machine() -> None:
    if sys.platform != 'linux':
        raise Refused('a command is confined on Linux only')
    if platform.machine() != 'x86_64':
        raise Refused(f'the filter of system calls is written for x86_64, and this is {platform.machine()}')
    try:
        said = subprocess.run([BWRAP, '--version'], capture_output=True, text=True, env={}, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise Refused(f'{BWRAP} is absent: install bubblewrap (on Ubuntu, `sudo apt install bubblewrap`)') from None
    found = tuple(int(part) for part in re.findall(r'\d+', said)[:2])
    if found < LEAST:
        raise Refused(f'bubblewrap {said.split()[-1]} is older than {LEAST[0]}.{LEAST[1]}')
    if not os.path.isfile(PYTHON):
        raise Refused(f'{PYTHON} is absent')


# ---- the folders


def _walk(folder: Path):
    """Every entry under `folder`, never through a link."""
    left = [str(folder)]
    while left:
        try:
            with os.scandir(left.pop()) as entries:
                for entry in entries:
                    yield entry
                    if entry.is_dir(follow_symlinks=False):
                        left.append(entry.path)
        except PermissionError as error:
            raise Refused(f'{error.filename} cannot be read, so what it holds is not known') from None


def mounted_under(folder: str) -> list[str]:
    """The mount points below `folder`, deepest last."""
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as lines:
        points = [re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]) for line in lines]
    return sorted({point for point in points if point.startswith(folder.rstrip('/') + '/')})


def check_folders(write: list[Path], read: list[Path]) -> tuple[list[Path], list[Path], list[Path]]:
    """The folders as their real paths, and the `.env` files they hold; refused when one of them would let the command
    reach something that is not in it."""
    if not write and not read:
        raise Refused('a confined command needs a folder: --write or --read')
    kept: list[list[Path]] = [[], []]
    for given, into in ((write, kept[0]), (read, kept[1])):
        for folder in given:
            if not Path(folder).is_dir():
                raise Refused(f'the folder {folder} does not exist')
            into.append(tree.real(folder))
    writes, reads = kept
    for folder in writes + reads:
        if folder == Path('/') or any(tree.within(place, folder) or tree.within(folder, place) for place in SYSTEM):
            raise Refused(f'the folder {folder} holds a part of the system, or lies in one')
        if any(tree.within(place, folder) for place in ('/tmp', '/var/tmp')):
            raise Refused(f'the folder {folder} holds the one of temporary files, which the command has its own of')
        if found := mounted_under(str(folder)):
            raise Refused(f'another disk or folder is mounted inside {folder}, at {found[0]}')
    both = [folder for folder in writes if folder in reads]
    if both:
        raise Refused(f'the folder {both[0]} is given both to write and to read')
    hidden = []
    for folder in writes + reads:
        names: dict[tuple[int, int], list] = {}
        for entry in _walk(folder):
            found = entry.stat(follow_symlinks=False)
            if stat.S_ISSOCK(found.st_mode):
                raise Refused(f'{entry.path} is a socket: whoever listens there is outside')
            if stat.S_ISBLK(found.st_mode) or stat.S_ISCHR(found.st_mode):
                raise Refused(f'{entry.path} is a device')
            if stat.S_ISFIFO(found.st_mode):
                raise Refused(f'{entry.path} is a pipe: whoever has its other end is outside')
            if stat.S_ISREG(found.st_mode):
                if tree.env_name(entry.name):
                    hidden.append(Path(entry.path))
                if folder in writes and found.st_nlink > 1:
                    names.setdefault((found.st_dev, found.st_ino), [found.st_nlink, 0, entry.path])[1] += 1
        for links, seen, path in names.values():
            if links > seen:
                raise Refused(f'{path} has another name outside {folder}, and would change there too: clone with '
                              '--no-hardlinks, install with UV_LINK_MODE=copy')
    return writes, reads, sorted(set(hidden))


# ---- the line of bubblewrap


def options(writes: list[Path], reads: list[Path], hidden: list[Path], tmp: Path, empty: Path, cwd: Path,
            ) -> tuple[list[str], dict[str, str]]:
    """What `bwrap` is told, but for the command, and the mounts that have to be there then: `ro` or `rw` by point."""
    told = ['--unshare-all', '--unshare-user', '--disable-userns', '--cap-drop', 'ALL', '--die-with-parent',
            '--new-session', '--hostname', 'confined']
    wanted = {'/': 'ro', '/usr': 'ro', WHERE: 'ro', '/tmp': 'rw'}
    told += ['--ro-bind', '/usr', '/usr']
    for point in mounted_under('/usr'):  # as WSL puts its drivers
        if os.path.isdir(point):
            told += ['--tmpfs', point, '--remount-ro', point]
            wanted[point] = 'ro'
        else:
            told += ['--ro-bind', str(empty), point]
            wanted[point] = 'ro'
    for name in LINKS:
        if os.path.islink(f'/{name}'):
            told += ['--symlink', os.readlink(f'/{name}'), f'/{name}']
    for name in ETC:
        if os.path.exists(f'/etc/{name}'):
            told += ['--ro-bind', os.path.realpath(f'/etc/{name}'), f'/etc/{name}']
            wanted[f'/etc/{name}'] = 'ro'
    told += ['--proc', '/proc', '--dev', '/dev', '--bind', str(tmp), '/tmp', '--ro-bind', str(INSIDE), WHERE]
    given = [(folder, '--bind', 'rw') for folder in writes] + [(folder, '--ro-bind', 'ro') for folder in reads]
    for folder, how, mode in sorted(given, key=lambda item: len(item[0].parts)):
        told += [how, str(folder), str(folder)]
        wanted[str(folder)] = mode
    for file in hidden:
        told += ['--ro-bind', str(empty), str(file)]
        wanted[str(file)] = 'ro'
    return [*told, '--remount-ro', '/', '--chdir', str(cwd)], wanted


# ---- what is planted outside, for the first program inside to look for


@contextmanager
def planted(folder: Path):
    """A file, a folder that may only be read inside one that may be written, a port, a socket file, an abstract socket
    and a process with a word in its variables and its command line; each answers from here while it is open."""
    word = secrets.token_hex(16)
    (folder / 'file').write_text(word, encoding='utf-8')
    loose = tempfile.NamedTemporaryFile(prefix=OWN, dir='/tmp')  # noqa: SIM115 - closed below, and gone with that
    loose.write(word.encode())
    loose.flush()
    (folder / 'write' / 'read').mkdir(parents=True)
    port = socket.create_server(('127.0.0.1', 0))
    unix, abstract = socket.socket(socket.AF_UNIX), socket.socket(socket.AF_UNIX)
    unix.bind(str(folder / 'socket'))
    abstract.bind(f'\0{word}')
    for listener in (unix, abstract):
        listener.listen(8)
    sleeper = subprocess.Popen([PYTHON, '-I', '-S', '-c', 'import sys; sys.stdin.read()', word], env={'PLANTED': word},
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield {'word': word, 'file': str(folder / 'file'), 'loose': loose.name, 'port': port.getsockname()[1],
               'socket': str(folder / 'socket'), 'write': str(folder / 'write'),
               'read': str(folder / 'write' / 'read')}
    finally:
        sleeper.stdin.close()
        sleeper.wait()
        for listener in (port, unix, abstract, loose):
            listener.close()


def judge(seen: dict, wanted: dict[str, str]) -> None:
    """Refused unless the first program inside reached nothing that was planted and stands where it should."""
    reached = [name for name, got in seen['tries'].items() if got]
    if reached:
        raise Refused(f'the command would not have been confined: from the inside it reached {", ".join(reached)}')
    found = {point: mode for point, mode in seen['mounts'] if point.split('/')[1] not in ('proc', 'dev')}
    for point in sorted({*found, *wanted}):
        if found.get(point) != wanted.get(point):
            raise Refused(f'the command would not have been confined: {point} is {found.get(point, "absent")} inside, '
                          f'and was to be {wanted.get(point, "absent")}')
    limits = {'Seccomp': '2', 'NoNewPrivs': '1', 'CapEff': '0' * 16, 'CapPrm': '0' * 16, 'CapBnd': '0' * 16}
    for name, value in limits.items():
        if seen['limits'].get(name) != value:
            raise Refused(f'the command would not have been confined: {name} is {seen["limits"].get(name)} inside, '
                          f'and was to be {value}')
    if seen['interfaces']:
        raise Refused(f'the command would not have been confined: the network {seen["interfaces"][0]} is up inside')


# ---- the run


def _held(data: bytes) -> int:
    """A file of the memory that holds `data`, to be read from its start by whoever gets it."""
    fd = os.memfd_create('confine')
    with os.fdopen(os.dup(fd), 'wb') as file:
        file.write(data)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def check_streams() -> None:
    """Refused when the input or an output is a file: the command could open it again, to write, by `/proc/self/fd`."""
    for fd, name in ((0, 'input'), (1, 'output'), (2, 'errors')):
        try:
            mode = os.fstat(fd).st_mode
        except OSError:
            raise Refused(f'the {name} of a confined command is closed: give it a pipe or /dev/null') from None
        if not (stat.S_ISFIFO(mode) or stat.S_ISCHR(mode)):
            raise Refused(f'the {name} of a confined command is a file, which it could open again and change: give it '
                          'a pipe (`cat file | ...`, `... | cat > file`)')


def _end_with_caller() -> None:
    """Have the kernel end this process when the one that started it ends, and so the command with it."""
    caller = os.getppid()
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != caller:
        raise Refused('whoever started this has ended')


def run(write: list[Path], read: list[Path], command: list[str], *, cwd: Path | None = None,
        env: dict[str, str] | None = None) -> int:
    """Run `command` confined and answer with its exit code, 128 and the signal's number when one ended it. `Refused`
    when it would not be confined: then it was not started."""
    check_machine()
    if not command:
        raise Refused('no command was given')
    check_streams()
    writes, reads, hidden = check_folders(write, read)
    cwd = tree.real(cwd or Path.cwd())
    if not any(tree.within(cwd, folder) for folder in writes + reads):
        raise Refused(f'the current folder {cwd} is in none of the folders given')
    _end_with_caller()
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, _stop)
    _sweep()
    own = Path(tempfile.mkdtemp(prefix=OWN, dir='/var/tmp'))
    lock = os.open(own, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        for name in ('tmp', 'planted'):
            (own / name).mkdir()
        (own / 'empty').touch()
        with planted(own / 'planted') as baits:
            told, wanted = options([*writes, Path(baits['write'])], [*reads, Path(baits['read'])], hidden, own / 'tmp',
                                   own / 'empty', cwd)
            spec = {'command': command, 'env': dict(os.environ if env is None else env), 'planted': baits}
            return _start(told, wanted, spec)
    finally:
        _remove(own)
        os.close(lock)


def _stop(number: int, _) -> None:
    raise SystemExit(128 + number)


def _sweep() -> None:
    """Remove what a run that was killed left: a folder of this account's that no run holds."""
    for left in Path('/var/tmp').glob(f'{OWN}*'):
        try:
            if left.is_symlink() or left.stat().st_uid != os.getuid():
                continue
            held = os.open(left, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _remove(left)
        except OSError:
            pass  # another run is using it, or is removing it too
        finally:
            os.close(held)


def _start(told: list[str], wanted: dict[str, str], spec: dict) -> int:
    said, tell = os.pipe()
    wait, go = os.pipe()
    who, name = os.pipe()
    given = _held(b''.join(os.fsencode(arg) + b'\0' for arg in told))
    filter_, spec_ = _held(refuse_calls()), _held(json.dumps(spec).encode('utf-8', 'surrogateescape'))
    kept = (given, filter_, spec_, tell, wait, name)
    line = [BWRAP, '--args', str(given), '--seccomp', str(filter_), '--info-fd', str(name), '--', PYTHON, '-I', '-S', WHERE,
            str(spec_), str(tell), str(wait)]
    process = subprocess.Popen(line, pass_fds=kept, env={}, close_fds=True)
    first_process = None
    try:
        for fd in kept:
            os.close(fd)
        with (os.fdopen(said, 'rb') as report, os.fdopen(go, 'wb', buffering=0) as start,
              os.fdopen(who, 'rb') as info):
            first_process = json.loads(info.read() or b'{}').get('child-pid')
            if not select.select([report], [], [], WAIT_S)[0]:
                raise Refused(f'the command would not have been confined: nothing was heard from inside in {WAIT_S} s')
            first = report.readline()
            if not first:
                process.wait()
                raise Refused('bubblewrap did not start, for the reason it gives above; on Ubuntu 24.04 an '
                              'administrator has to allow it user namespaces first (the README says how)')
            judge(json.loads(first), wanted)
            start.write(b'go\n')
            failed = report.read()  # empty once the command is in its place
        code = process.wait()
        if failed:
            print(f'confine: {failed.decode("utf-8", "replace").strip()}', file=sys.stderr)
        return code if code >= 0 else 128 - code
    finally:
        if process.poll() is None:
            # The first process inside takes every other with it, and bubblewrap ends once they are gone.
            os.kill(first_process or process.pid, signal.SIGKILL)
            process.wait()


def _remove(folder: Path) -> None:
    """Remove a folder the command wrote in, of whatever permissions it left."""
    def open_it(function, path, _) -> None:
        for place in (os.path.dirname(path), path):
            if not os.path.islink(place):
                os.chmod(place, 0o700)
        function(path)

    shutil.rmtree(folder, onexc=open_it)
