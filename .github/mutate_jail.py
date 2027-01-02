"""Take each option and each check of a confined command out, one at a time: a test has to fail each time."""
import subprocess
import sys
from pathlib import Path

L = Path('toolframe/launcher')
J, I, T, M = L / 'jail.py', L / 'inside.py', L / 'tree.py', L / '__main__.py'
MUT = [
    (J, "'--unshare-all', ", ''), (J, "'--unshare-user', ", ''), (J, "'--disable-userns', ", ''),
    (J, "'--die-with-parent',", ''), (J, "'--new-session', ", ''), (J, "'--hostname', 'confined'", ''),
    (J, "return [*told, '--remount-ro', '/', ", 'return [*told, '), (J, "told += ['--ro-bind', '/usr', '/usr']", "told += ['--bind', '/usr', '/usr']"),
    (J, "(folder, '--ro-bind', 'ro') for folder in reads", "(folder, '--bind', 'ro') for folder in reads"),
    (J, "sorted(given, key=lambda item: len(item[0].parts))", 'given'), (J, "        told += ['--ro-bind', str(empty), str(file)]\n        wanted[str(file)] = 'ro'\n", '        pass\n'),
    (J, "'--seccomp', str(filter_), ", ''), (J, 'pass_fds=kept, env={}, close_fds=True', 'pass_fds=kept, close_fds=True'),
    (J, '            judge(json.loads(first), wanted)\n', ''), (J, '    if reached:\n', '    if False:\n'),
    (J, '        if found.get(point) != wanted.get(point):', '        if False:'), (J, "        if seen['limits'].get(name) != value:", '        if False:'),
    (J, "    if seen['interfaces']:", '    if False:'),
    (J, '    if found < LEAST:', '    if False:'), (J, "    if platform.machine() != 'x86_64':", '    if False:'),
    (J, '    check_streams()\n', ''), (J, 'for fd, name in ((0, ', 'for fd, name in ((9, '), (J, "(1, 'output'), ", ''), (J, ", (2, 'errors')", ''),
    (J, '    if not any(tree.within(cwd, folder) for folder in writes + reads):', '    if False:'),
    (J, '    _end_with_caller()\n', ''), (J, '        signal.signal(number, _stop)\n', '        pass\n'), (J, '    _sweep()\n', ''),
    (J, '            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)\n', ''), (J, '        _remove(own)\n        os.close(lock)', '        os.close(lock)'),
    (J, '        os.chmod(place, 0o700)\n', ''),
    (J, '            if not Path(folder).is_dir():', '            if False:'), (J, 'into.append(tree.real(folder))', 'into.append(Path(folder))'),
    (J, "        if folder == Path('/') or any(", '        if any('), (J, 'tree.within(place, folder) or tree.within(folder, place) for place in SYSTEM', 'tree.within(place, folder) for place in SYSTEM'),
    (J, 'tree.within(place, folder) or tree.within(folder, place) for place in SYSTEM', 'tree.within(folder, place) for place in SYSTEM'),
    (J, "        if any(tree.within(place, folder) for place in ('/tmp', '/var/tmp')):", '        if False:'), (J, '        if found := mounted_under(str(folder)):', '        if False:'),
    (J, '    if both:\n', '    if False:\n'), (J, '            if stat.S_ISSOCK(found.st_mode):', '            if False:'), (J, '            if stat.S_ISFIFO(found.st_mode):', '            if False:'),
    (J, '            if stat.S_ISBLK(found.st_mode) or stat.S_ISCHR(found.st_mode):', '            if False:'),
    (J, '            if links > seen:', '            if False:'), (J, '            if links > seen:', '            if links > 1:'), (J, 'if folder in writes and found.st_nlink > 1:', 'if found.st_nlink > 1:'),
    (J, '    if not write and not read:', '    if False:'), (J, "    if not command:\n        raise Refused('no command was given')\n", ''),
    (J, "told += ['--tmpfs', point, '--remount-ro', point]", 'told += []'),
    (J, 'return code if code >= 0 else 128 - code', 'return code'), (J, "        if failed:\n", '        if False:\n'),
    (I, "                os.set_inheritable(int(name), False)\n", '                pass\n'), (I, "    if os.read(wait, 3) != b'go\\n':\n        return 125\n", ''),
    (I, "if flags & UP and name != 'lo':", 'if False:'), (T, ' and not name.endswith(TEMPLATES)\n\n\ndef env_files', '\n\n\ndef env_files'),
]
for name in ('a file outside', 'a temporary file outside', 'the variables of a process outside', 'a process outside', 'a port of this machine',
             'a socket file outside', 'an abstract socket outside', 'a folder that may only be read', 'nothing, for it cannot write where it may',
             'the system programs, to write', 'the root, to write', 'a space of its own', "the kernel's keyring", 'io_uring', 'the host of this machine'):
    line = next(text for text in I.read_text().splitlines(True) if repr(name) in text or f'"{name}"' in text)
    MUT.append((I, line, line.split(':', 1)[0] + ': False,\n'))
missed = 0
for n, (file, old, new) in enumerate(MUT, 1):
    text = file.read_text()
    if text.count(old) != 1:
        print(n, 'NOT APPLIED', text.count(old), old[:90].strip(), flush=True)
        missed += 1
        continue
    file.write_text(text.replace(old, new))
    try:
        code = subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-x', '--tb=no', '-p', 'no:cacheprovider', 'tests/launcher/test_jail.py'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600).returncode
    except subprocess.TimeoutExpired:
        code = 1
    file.write_text(text)
    missed += code != 1
    print(n, 'caught' if code == 1 else f'PASSED ({code})', file.name, old[:90].strip().replace('\n', '|'), flush=True)
print('end', len(MUT), 'missed', missed)
