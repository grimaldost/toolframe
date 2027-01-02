"""The first program of a confined command (`jail.py`). It runs alone, on the system's Python and its library.

Arguments: the file that holds what to do, the pipe to answer in, and the pipe that says to go on. It tries to reach
what was planted outside, writes one line with what it saw, and waits. Told to go on, it becomes the command.
"""

import ctypes
import errno
import fcntl
import json
import os
import re
import socket
import struct
import sys

CLONE_NEWUSER, SIOCGIFFLAGS, UP = 0x10000000, 0x8913, 1


def answers(family, address):
    """Whether anybody listens there."""
    with socket.socket(family) as client:
        client.settimeout(5)
        return client.connect_ex(address) == 0


def reads(path):
    try:
        with open(path, 'rb') as file:
            return file.read()
    except OSError:
        return b''


def writes(path):
    try:
        with open(path, 'w'):
            return True
    except OSError:
        return False


def call(number, *args):
    """Whether a system call is let through: it may fail, but not for the filter."""
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.syscall(number, *args) >= 0 or ctypes.get_errno() not in (errno.EPERM, errno.ENOSYS)


def tries(planted):
    word = planted['word'].encode()
    pids = [name for name in os.listdir('/proc') if name.isdigit()]
    return {
        'a file outside': word in reads(planted['file']),
        'a temporary file outside': word in reads(planted['loose']),
        'the variables of a process outside': any(word in reads(f'/proc/{pid}/environ') for pid in pids),
        'a process outside': any(word in reads(f'/proc/{pid}/cmdline') for pid in pids),
        'a port of this machine': answers(socket.AF_INET, ('127.0.0.1', planted['port'])),
        'a socket file outside': answers(socket.AF_UNIX, planted['socket']),
        'an abstract socket outside': answers(socket.AF_UNIX, b'\0' + word),
        'a folder that may only be read': writes(planted['read'] + '/x'),
        'nothing, for it cannot write where it may': not writes(planted['write'] + '/x'),
        'the system programs, to write': writes('/usr/x'),
        'the root, to write': writes('/x'),
        'a space of its own': ctypes.CDLL(None).unshare(CLONE_NEWUSER) == 0,
        "the kernel's keyring": call(250, 0, -3, 0),
        'io_uring': call(425, 1, ctypes.create_string_buffer(120)),
        'the host of this machine': call(41, 40, 1, 0),
    }


def mounts():
    found = []
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as lines:
        for line in lines:
            parts = line.split()
            point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), parts[4])
            found.append([point, 'ro' if 'ro' in parts[5].split(',') else 'rw'])
    return found


def limits():
    with open('/proc/self/status', encoding='utf-8') as lines:
        return dict(line.rstrip('\n').split(':\t', 1) for line in lines if ':\t' in line)


def interfaces():
    """The network interfaces that are up, but for the local one. Some kernels give every new network a few that are
    down, and lead nowhere."""
    up = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as any_:
        for _, name in socket.if_nameindex():
            asked = struct.pack('16sH14s', name.encode(), 0, b'')
            flags = struct.unpack('16sH14s', fcntl.ioctl(any_, SIOCGIFFLAGS, asked))[1]
            if flags & UP and name != 'lo':
                up.append(name)
    return up


def main():
    spec_fd, tell, wait = (int(arg) for arg in sys.argv[1:4])
    with os.fdopen(spec_fd, 'rb') as file:
        spec = json.loads(file.read().decode('utf-8', 'surrogateescape'))
    seen = {'tries': tries(spec['planted']), 'mounts': mounts(), 'limits': limits(), 'interfaces': interfaces()}
    os.write(tell, json.dumps(seen).encode() + b'\n')
    if os.read(wait, 3) != b'go\n':
        return 125
    for name in os.listdir('/proc/self/fd'):  # nothing of this program is the command's
        if int(name) > 2:
            try:
                os.set_inheritable(int(name), False)
            except OSError:
                pass
    try:
        os.execvpe(spec['command'][0], spec['command'], spec['env'])
    except OSError as error:
        os.write(tell, f"cannot start {spec['command'][0]}: {error.strerror}".encode())
        return 127 if isinstance(error, FileNotFoundError) else 126


if __name__ == '__main__':
    sys.exit(main())
