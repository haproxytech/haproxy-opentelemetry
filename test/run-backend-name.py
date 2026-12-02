#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check callback-local backend names without relaxing thread restrictions.
#

import argparse
import concurrent.futures
import os
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import runner_common


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, '%s: error: %s\n' % (self.prog, message))


class EchoHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        while True:
            data = self.request.recv(1024)
            if (data == b''):
                return
            self.request.sendall(data)
            if (b'\n' in data):
                return


def cli(sockpath, command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(sockpath))
        conn.sendall((command + '\n').encode())
        conn.shutdown(socket.SHUT_WR)
        parts = []
        while True:
            part = conn.recv(65536)
            if (part == b''):
                break
            parts.append(part)
    return b''.join(parts).decode()


def http_request(sockpath, backend):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(sockpath))
        conn.sendall(('GET / HTTP/1.1\r\nHost: localhost\r\nX-Backend: %s\r\nConnection: close\r\n\r\n' % backend).encode())
        parts = []
        while True:
            part = conn.recv(65536)
            if (part == b''):
                break
            parts.append(part)
    response = b''.join(parts)
    if (not response.startswith((b'HTTP/1.0 200', b'HTTP/1.1 200'))):
        raise RuntimeError('unexpected HTTP response: %r' % response)


def tcp_request(sockpath, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(sockpath))
        conn.sendall(payload)
        parts = []
        remaining = len(payload)
        while remaining:
            part = conn.recv(remaining)
            if (part == b''):
                raise RuntimeError('TCP connection closed before the payload was forwarded')
            parts.append(part)
            remaining -= len(part)
        if (b''.join(parts) != payload):
            raise RuntimeError('TCP payload was not forwarded')


def stop(proc):
    if (proc.poll() is None):
        proc.send_signal(signal.SIGUSR1)
    try:
        retval = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError('HAProxy did not stop after USR1')
    if (retval != 0):
        raise RuntimeError('HAProxy exited with status %s' % retval)


def clear_sockets(tmpdir):
    for path in tmpdir.glob('*.sock*'):
        path.unlink()


def wait_cli(proc, sockpath, logpath):
    return runner_common.wait_cli(proc, sockpath, lambda: cli(sockpath, 'help'), 3, 0.01,
                                  lambda message: RuntimeError('%s; read %s' % (message, logpath)))


def cleanup(proc, tmpdir, created):
    primary = sys.exc_info()[1]
    errors = []
    try:
        if ((proc is not None) and (proc.poll() is None)):
            stop(proc)
    except (OSError, RuntimeError) as error:
        errors.append(error)
    for path in [tmpdir / name for name in ('admin.sock', 'http.sock', 'bare.sock', 'tcp.sock')] + list(reversed(created)):
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            errors.append(error)
    for error in (errors if primary is not None else errors[1:]):
        print('cleanup failed: %s' % error, file=sys.stderr)
    if ((primary is None) and errors):
        raise errors[0]


def run_case(haproxy, testdir, tmpdir, logdir, api, port):
    created = []
    proc = None

    def put(name, content):
        path = tmpdir / name
        path.write_text(content)
        created.append(path)
        return path

    def declaration(name):
        if (api == 'class'):
            return 'filter-config otel id %s enabled config "%s"' % (name, tmpdir / (name + '.cfg'))
        return 'filter opentelemetry id %s config "%s"' % (name, tmpdir / (name + '.cfg'))

    try:
        for name in ('http-a', 'http-b', 'tcp-a', 'tcp-b'):
            tracepath = logdir / (api + '-' + name + '.out')
            tracepath.write_text('')
            yaml = (testdir / 'backend/otel.yml').read_text().replace('filename: /dev/null', 'filename: "%s"' % tracepath, 1)
            yamlpath = put(name + '.yml', yaml)
            put(name + '.cfg', '''[%s]
    otel-instrumentation backend-name-test
        config "%s" default
        scopes before selected after
    otel-scope before
        span %s root
            event leaked-before present int(1) if { otel.backend_name -m found }
        otel-event on-stream-start
    otel-scope selected
        span %s
            attribute selected.backend otel.backend_name
        otel-event on-backend-set if { otel.backend_name -m found }
    otel-scope after
        span %s
            event leaked-after present int(1) if { otel.backend_name -m found }
        finish *
        otel-event on-stream-stop
''' % (name, yamlpath, name, name, name))
        config = put('haproxy.cfg', '''global
    chroot /
    nbthread 2
    maxconn 64
    stats socket "%s" level admin

defaults ordinary
    mode http
    timeout connect 1s
    timeout client 2s
    timeout server 2s

frontend incoming from ordinary
    bind "%s"
    %s
    %s
    tcp-request connection reject if { otel.backend_name -m found }
    http-request return status 500 if { otel.backend_name -m found }
    use_backend %%[req.hdr(x-backend)]

backend be-a from ordinary
    http-request return status 500 if { otel.backend_name -m found }
    http-request return status 200

backend be-b from ordinary
    http-request return status 500 if { otel.backend_name -m found }
    http-request return status 200

frontend bare from ordinary
    bind "%s"
    http-request return status 500 if { otel.backend_name -m found }
    http-request return status 200

frontend raw from ordinary
    mode tcp
    bind "%s"
    %s
    %s
    default_backend raw-target

backend raw-target from ordinary
    mode tcp
    server echo 127.0.0.1:%s

defaults runtime-defaults
    mode http
    timeout connect 1s
    timeout client 2s
    timeout server 2s
    http-request return status 500 if { otel.backend_name -m found }
    http-request return status 200
''' % (tmpdir / 'admin.sock', tmpdir / 'http.sock', declaration('http-a'), declaration('http-b'),
       tmpdir / 'bare.sock', tmpdir / 'tcp.sock', declaration('tcp-a'), declaration('tcp-b'), port))
        logpath = logdir / (api + '.log')
        clear_sockets(tmpdir)
        with logpath.open('w') as output:
            proc = subprocess.Popen([str(haproxy), '-db', '-f', str(config)], stdout=output, stderr=output)
        # A CLI reply comes from the poll loop after thread initialization.
        commands = wait_cli(proc, tmpdir / 'admin.sock', logpath)
        backends = ['be-a', 'be-b'] * 4
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(lambda backend: http_request(tmpdir / 'http.sock', backend), backends))
        http_request(tmpdir / 'bare.sock', 'unused')
        tcp_request(tmpdir / 'tcp.sock', b'backend-name\n')
        if ('add backend' in commands):
            response = cli(tmpdir / 'admin.sock', 'add backend runtime from runtime-defaults')
            if ('New backend registered' not in response):
                raise RuntimeError('filter-free runtime creation failed: %s' % response)
            response = cli(tmpdir / 'admin.sock', 'publish backend runtime')
            if ('Backend published' not in response):
                raise RuntimeError('runtime publication failed: %s' % response)
            http_request(tmpdir / 'http.sock', 'runtime')
            backends.append('runtime')
        stop(proc)
        for name in ('http-a', 'http-b', 'tcp-a', 'tcp-b'):
            text = (logdir / (api + '-' + name + '.out')).read_text()
            selected = [line.split(': ', 1)[1] for line in text.splitlines() if line.strip().startswith('selected.backend: ')]
            expected = backends if name.startswith('http-') else ['raw-target']
            if (sorted(selected) != sorted(expected)):
                raise RuntimeError('%s/%s: backend names %s, expected %s' % (api, name, selected, expected))
            if (('leaked-before' in text) or ('leaked-after' in text)):
                raise RuntimeError('%s/%s: callback backend leaked into another event' % (api, name))
        print('PASS %s: HTTP/TCP backend names, multiple filters, stream isolation and callback lifetime' % api)
    finally:
        cleanup(proc, tmpdir, created)


def interrupted(signum, frame):
    raise InterruptedError('interrupted by signal %s' % signum)


def locked_rundir():
    return runner_common.locked_rundir(Path(tempfile.gettempdir()) / ('haproxy-otel-backend-name-%d' % os.geteuid()))


def main():
    testdir = Path(__file__).resolve().parent
    parser = UsageParser(description='Check otel.backend_name with legacy and available class declarations.')
    parser.add_argument('haproxy', type=Path, nargs='?', default=testdir / '../../haproxy/haproxy',
                        help='HAProxy executable built with the OTel filter and real wrapper '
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
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        with locked_rundir() as tmpdir:
            result = subprocess.run([str(haproxy), '-vv'], capture_output=True, text=True, check=True, timeout=3)
            # The stand-in of dummy/ reports this C++ version and exports nothing.
            if ('C++ version none' in result.stdout):
                print('%s: the executable is linked against the stand-in wrapper, which exports no telemetry' % haproxy,
                      file=sys.stderr)
                return os.EX_UNAVAILABLE
            logroot = testdir / '_logs'
            logroot.mkdir(exist_ok=True)
            logdir = Path(tempfile.mkdtemp(prefix='_log-run-backend-name-%d-' % time.time(), dir=logroot))
            apis = ['legacy', 'class'] if 'Available filter classes' in result.stdout else ['legacy']
            with socketserver.TCPServer(('127.0.0.1', 0), EchoHandler) as server:
                worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
                worker.start()
                try:
                    for api in apis:
                        run_case(haproxy, testdir, tmpdir, logdir, api, server.server_address[1])
                finally:
                    server.shutdown()
                    worker.join()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print('FAIL %s' % error, file=sys.stderr)
        return os.EX_SOFTWARE
    finally:
        if (logdir is not None):
            print('Logs: %s' % logdir)
    return 0


if (__name__ == '__main__'):
    sys.exit(main())
