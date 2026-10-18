#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Exercise startup and CLI creation of inherited OTel filter instances.
#

import argparse
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import runner_common


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, '%s: error: %s\n' % (self.prog, message))


def cli(sockpath, command, transcript):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(10)
        conn.connect(str(sockpath))
        conn.sendall((command + '\n').encode())
        conn.shutdown(socket.SHUT_WR)
        parts = []
        while True:
            part = conn.recv(65536)
            if (part == b''):
                break
            parts.append(part)
    response = b''.join(parts).decode()
    transcript.write('> %s\n%s\n' % (command, response))
    transcript.flush()
    return response


def cli_list(transcript, side):
    for line in transcript.splitlines():
        if (line.startswith(side + ':')):
            return [entry.strip() for entry in line.split(':', 1)[1].split('>')]
    return []


def cli_state(transcript):
    for line in transcript.splitlines():
        if (line.startswith('state:')):
            return line.split(':', 1)[1].strip()
    raise RuntimeError('no state line in the reply: %s' % transcript.strip())


def stop(proc):
    if (proc.poll() is None):
        proc.send_signal(signal.SIGUSR1)
    try:
        retval = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        # Force cleanup only after the soft stop has failed.
        proc.kill()
        proc.wait()
        raise RuntimeError('HAProxy did not stop after USR1')
    if (retval != 0):
        raise RuntimeError('HAProxy exited with status %s' % retval)


def wait_cli(proc, sockpath, transcript, logpath):
    runner_common.wait_cli(proc, sockpath, lambda: cli(sockpath, 'show version', transcript), 10, 0.02,
                           lambda message: RuntimeError('%s; read %s' % (message, logpath)))


def check_instance_api(haproxy, testdir):
    with tempfile.TemporaryDirectory(prefix='otel-backend-probe-') as tmp:
        sockpath = Path(tmp) / 'probe.sock'
        path = Path(tmp) / 'probe.cfg'
        path.write_text('''\
global
    nbthread 1

defaults
    mode http
    timeout connect 1s
    timeout client 1s
    timeout server 1s

frontend probe
    bind "unix@%s"
    filter-config trace id probe enabled
    filter-config otel id backend-test enabled config "${OTEL_BACKEND_DIR}/otel.cfg"
    http-request return status 200
''' % sockpath)
        env = dict(os.environ, OTEL_BACKEND_DIR=str(testdir / 'backend'))
        try:
            proc = subprocess.run([str(haproxy), '-c', '-f', str(path)],
                                  cwd=str(testdir), env=env, capture_output=True, text=True,
                                  timeout=10)
        except subprocess.TimeoutExpired as error:
            output = b''.join(part.encode() if isinstance(part, str) else part
                              for part in (error.stdout, error.stderr) if part).decode(errors='replace')
            raise RuntimeError('filter instance API probe timed out after 10 seconds: %s' %
                               output.strip()) from error
    output = proc.stdout + proc.stderr
    if (proc.returncode < 0):
        raise RuntimeError('configuration check terminated by signal %s' % -proc.returncode)
    if (proc.returncode == 0):
        return True
    if ("unknown keyword 'filter-config'" in output):
        print('%s: the executable carries no filter instance API' % haproxy, file=sys.stderr)
        return False
    for name in ('otel', 'trace'):
        if ("'filter-config' : unknown filter class '%s'" % name in output):
            print('%s: the executable carries no %s filter class' % (haproxy, name), file=sys.stderr)
            return False
    raise RuntimeError('filter instance API probe failed: %s' % output.strip())


def run_case(haproxy, testdir, logdir, tmpdir, allow):
    name = 'allow' if allow else 'deny'
    sockpath = tmpdir / (name + '.sock')
    env = dict(os.environ, OTEL_BACKEND_SOCKET=str(sockpath), OTEL_BACKEND_DIR=str(testdir / 'backend'))
    command = [str(haproxy), '-db', '-f', 'backend/haproxy.cfg']
    if allow:
        command.extend(['-f', 'backend/haproxy-insecure.cfg'])
    logpath = logdir / (name + '.log')
    for path in tmpdir.glob('*.sock*'):
        path.unlink()
    with logpath.open('w') as log, (logdir / (name + '-cli.log')).open('w') as transcript:
        proc = subprocess.Popen(command, cwd=testdir, env=env, stdout=log, stderr=log)
        try:
            wait_cli(proc, sockpath, transcript, logpath)
            classes = cli_list(cli(sockpath, 'show filter classes request', transcript), 'request')
            if ('otel' not in classes):
                raise RuntimeError('%s: the otel filter class is not registered' % name)
            instances = cli_list(cli(sockpath, 'show filter instances startup request', transcript), 'request')
            if (instances != ['otel/backend-test', 'otel/backend-test-off']):
                raise RuntimeError('%s: the startup filter instances are %s' % (name, instances))
            state = cli_state(cli(sockpath, 'show filter instance startup otel/backend-test', transcript))
            if (not state.startswith('enabled')):
                raise RuntimeError('%s: the enabled instance reports the state %s' % (name, state))
            state = cli_state(cli(sockpath, 'show filter instance startup otel/backend-test-off', transcript))
            if (not state.startswith('disabled')):
                raise RuntimeError('%s: the disabled instance reports the state %s' % (name, state))
            backends = cli(sockpath, 'show backend', transcript).splitlines()
            if ('startup' not in backends):
                raise RuntimeError('%s: startup backend is missing' % name)
            response = cli(sockpath, 'add backend runtime from otel-backend-defaults', transcript)
            backends = cli(sockpath, 'show backend', transcript).splitlines()
            if allow:
                if ('New backend registered' not in response):
                    raise RuntimeError('runtime creation with insecure-fork-wanted failed')
                if ('runtime' not in backends):
                    raise RuntimeError('created runtime backend is missing')
            else:
                if ('Error during backend creation' not in response):
                    raise RuntimeError('runtime creation without insecure-fork-wanted was not rejected')
                if ('runtime' in backends):
                    raise RuntimeError('rejected runtime backend is still registered')
        except BaseException:
            if (proc.poll() is None):
                try:
                    stop(proc)
                except (OSError, RuntimeError) as error:
                    print('%s: cleanup failed: %s' % (name, error), file=sys.stderr)
            raise
        else:
            stop(proc)
    if not allow:
        diagnostic = logpath.read_text()
        if ("runtime creation is unavailable while HAProxy restricts new threads" not in diagnostic):
            raise RuntimeError('runtime creation failed without the expected thread restriction diagnostic')
        if ("declare OTel at startup or instrument a startup frontend (see README-filters)" not in diagnostic):
            raise RuntimeError('runtime creation diagnostic did not explain the supported alternatives')
    print('PASS startup with insecure-fork-wanted' if allow else 'PASS startup without insecure-fork-wanted')
    print('PASS filter class and instance listing')
    print('PASS runtime creation with insecure-fork-wanted' if allow else 'PASS runtime rejection without insecure-fork-wanted')


def interrupted(signum, frame):
    raise InterruptedError('interrupted by signal %s' % signum)


def main():
    testdir = Path(__file__).resolve().parent
    parser = UsageParser(description='Check startup and add backend with inherited OTel filter instances.')
    parser.add_argument('haproxy', type=Path, nargs='?', default=testdir / '../../haproxy/haproxy',
                        help='HAProxy executable built with the OTel filter class '
                             '(default: ../../haproxy/haproxy, relative to this script)')
    args = parser.parse_args()
    haproxy = args.haproxy.resolve()
    if not haproxy.is_file():
        print('%s: executable not found' % haproxy, file=sys.stderr)
        return os.EX_NOINPUT
    if not os.access(haproxy, os.X_OK):
        print('%s: file is not executable' % haproxy, file=sys.stderr)
        return os.EX_UNAVAILABLE
    logdir = None
    try:
        if not check_instance_api(haproxy, testdir):
            return os.EX_UNAVAILABLE
        logroot = testdir / '_logs'
        logroot.mkdir(exist_ok=True)
        logdir = Path(tempfile.mkdtemp(prefix='_log-run-backend-%d-' % time.time(), dir=logroot))
        signal.signal(signal.SIGINT, interrupted)
        signal.signal(signal.SIGTERM, interrupted)
        with tempfile.TemporaryDirectory(prefix='otel-backend-') as tmp:
            for allow in (False, True):
                run_case(haproxy, testdir, logdir, Path(tmp), allow)
    except (OSError, RuntimeError) as error:
        print('FAIL %s' % error, file=sys.stderr)
        return os.EX_SOFTWARE
    finally:
        if (logdir is not None):
            print('Logs: %s' % logdir)
    return 0


if (__name__ == '__main__'):
    sys.exit(main())
