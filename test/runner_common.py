#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Helpers shared by the Python runners: CLI readiness and the private run lock.
#

import contextlib
import fcntl
import os
import stat
import time


class LockError(RuntimeError):
    pass


def wait_cli(proc, sockpath, probe, timeout, interval, failure=RuntimeError):
    # HAProxy binds the socket before it starts its threads, so only an
    # answered command shows that the startup is over.
    deadline = time.monotonic() + timeout
    while True:
        if (proc.poll() is not None):
            raise failure('HAProxy exited with status %s during startup' % proc.returncode)
        if sockpath.exists():
            try:
                reply = probe()
                if ((proc.poll() is None) and (reply.strip() != '')):
                    return reply
            except OSError:
                pass
        if (time.monotonic() >= deadline):
            raise failure('HAProxy did not answer on its CLI socket')
        time.sleep(interval)


@contextlib.contextmanager
def private_directory(directory):
    # The directory sits under a shared temporary root, so a link or a
    # directory somebody else can write to must not be trusted.
    directory.mkdir(mode=0o700, exist_ok=True)
    dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(dirfd)
        if ((info.st_uid != os.geteuid()) or (stat.S_IMODE(info.st_mode) != 0o700)):
            raise LockError('%s: run directory must be owned by the current user with mode 0700' % directory)
        yield dirfd
    finally:
        os.close(dirfd)


def open_lock(dirfd, name):
    return os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dirfd)


def check_lock(lockfd, path):
    info = os.fstat(lockfd)
    if ((not stat.S_ISREG(info.st_mode)) or (info.st_uid != os.geteuid()) or
            (stat.S_IMODE(info.st_mode) != 0o600) or (info.st_nlink != 1)):
        raise LockError('%s: lock must be a private, user-owned regular file with no other links' % path)
    return info


@contextlib.contextmanager
def locked_rundir(directory):
    with private_directory(directory) as dirfd:
        lockfd = open_lock(dirfd, 'run.lock')
        try:
            check_lock(lockfd, directory / 'run.lock')
            # Every instance binds the same socket names, so runs take turns.
            fcntl.flock(lockfd, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(lockfd)
