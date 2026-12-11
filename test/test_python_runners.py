#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check the lock, cleanup, readiness and timeout handling of the Python runners.
#

import contextlib
import fcntl
import importlib.util
import io
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

import runner_common


TESTDIR = Path(__file__).resolve().parent


def load_runner(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), TESTDIR / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


API = load_runner('run-api')
BACKEND = load_runner('run-backend')
NAME = load_runner('run-backend-name')
LIMITS = load_runner('run-limits')


class ConnectedSocket:
    def __init__(self, conn, received):
        self.conn = conn
        self.received = received

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.conn.close()

    def settimeout(self, timeout):
        self.conn.settimeout(timeout)

    def connect(self, path):
        pass

    def sendall(self, payload):
        self.conn.sendall(payload)

    def recv(self, size):
        data = self.conn.recv(size)
        self.received.set()
        return data


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / ('haproxy-otel-usability-checks-%s' % os.geteuid())
        with runner_common.private_directory(self.root):
            pass
        self.lock = (self.root / 'python-runners.lock').open('a')
        self.addCleanup(self.lock.close)
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        self.work = self.root / 'python-runners'
        # An interrupted run skips its cleanups and leaves the directory.
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, self.work)
        tempdir = mock.patch.object(tempfile, 'tempdir', str(self.work))
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def rundir(self):
        return self.work / ('haproxy-otel-backend-name-%d' % os.geteuid())

    def test_limits_rejects_attributes_on_second_event(self):
        trace_id = '1' * 32
        attrs = [{'key': key, 'value': {'string_value': ''}} for key in ('ascii', 'utf8', 'overflow')]
        target = {'name': 'target', 'span_id': '2' * 16, 'trace_id': trace_id}
        span = {
            'name': 'payload',
            'span_id': '3' * 16,
            'trace_id': trace_id,
            'attributes': attrs,
            'events': [
                {'name': 'first'},
                {'name': 'second', 'attributes': [{'key': 'ascii', 'value': {'string_value': 'abcdefghij'}}]},
            ],
            'links': [{'span_id': target['span_id'], 'trace_id': trace_id} for _ in range(2)],
        }
        log = {
            'body': {'string_value': 'limits'},
            'span_id': span['span_id'],
            'trace_id': trace_id,
            'attributes': attrs,
        }
        with mock.patch.object(LIMITS, 'records', side_effect=[[span, target], [log]]):
            with self.assertRaisesRegex(RuntimeError, 'second event attributes'):
                LIMITS.check_exports(self.work, 'zero_length')

    def test_private_directory_rejects_bad_mode(self):
        self.rundir().mkdir(mode=0o755)
        self.rundir().chmod(0o755)
        with mock.patch.object(NAME.tempfile, 'gettempdir', return_value=str(self.work)):
            with self.assertRaisesRegex(RuntimeError, 'mode 0700'):
                with NAME.locked_rundir():
                    self.fail('unsafe directory was accepted')

    def test_private_directory_rejects_wrong_owner(self):
        info = types.SimpleNamespace(st_uid=os.geteuid() + 1, st_mode=0o40700)
        with mock.patch.object(NAME.tempfile, 'gettempdir', return_value=str(self.work)):
            with mock.patch.object(NAME.os, 'fstat', return_value=info):
                with self.assertRaisesRegex(RuntimeError, 'owned by the current user'):
                    with NAME.locked_rundir():
                        self.fail('foreign directory was accepted')

    def test_private_directory_rejects_symlink(self):
        target = self.work / 'target'
        target.mkdir(mode=0o700)
        self.rundir().symlink_to(target, target_is_directory=True)
        with mock.patch.object(NAME.tempfile, 'gettempdir', return_value=str(self.work)):
            with self.assertRaises(OSError):
                with NAME.locked_rundir():
                    self.fail('symlink directory was accepted')
        self.assertEqual(list(target.iterdir()), [])

    def test_private_lock_rejects_symlink_and_bad_mode(self):
        self.rundir().mkdir(mode=0o700)
        target = self.work / 'target'
        target.write_text('keep')
        lock = self.rundir() / 'run.lock'
        lock.symlink_to(target)
        with mock.patch.object(NAME.tempfile, 'gettempdir', return_value=str(self.work)):
            with self.assertRaises(OSError):
                with NAME.locked_rundir():
                    self.fail('symlink lock was accepted')
            lock.unlink()
            lock.write_text('')
            lock.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, 'private, user-owned regular file'):
                with NAME.locked_rundir():
                    self.fail('public lock was accepted')
        self.assertEqual(target.read_text(), 'keep')

    def test_directory_creation_error_is_reported_without_traceback(self):
        with mock.patch.object(sys, 'argv', ['run-backend-name.py', sys.executable]):
            with mock.patch.object(NAME.Path, 'mkdir', side_effect=PermissionError('directory denied')):
                with contextlib.redirect_stderr(io.StringIO()) as errors:
                    with mock.patch.object(NAME.signal, 'signal'):
                        self.assertEqual(NAME.main(), os.EX_SOFTWARE)
        self.assertIn('FAIL directory denied', errors.getvalue())

    def test_stale_sockets_are_removed_before_startup(self):
        logdir = self.work / 'logs'
        logdir.mkdir()
        stale = [self.work / name for name in ('admin.sock', 'http.sock', 'bare.sock', 'tcp.sock')]
        for path in stale:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.bind(str(path))

        def fail_start(*args, **kwargs):
            self.assertTrue(all(not path.exists() for path in stale))
            raise OSError('startup refused')

        with mock.patch.object(NAME.subprocess, 'Popen', side_effect=fail_start):
            with self.assertRaisesRegex(OSError, 'startup refused'):
                NAME.run_case(Path('/unused'), TESTDIR, self.work, logdir, 'legacy', 1)
        self.assertFalse((self.work / 'haproxy.cfg').exists())
        self.assertFalse((self.work / 'http-a.yml').exists())

    def test_cleanup_removes_files_when_stop_fails(self):
        config = self.work / 'haproxy.cfg'
        sockpath = self.work / 'admin.sock'
        config.write_text('config')
        sockpath.write_text('stale')
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(NAME, 'stop', side_effect=RuntimeError('stop failed')):
            with self.assertRaisesRegex(RuntimeError, 'stop failed'):
                NAME.cleanup(proc, self.work, [config])
        self.assertFalse(config.exists())
        self.assertFalse(sockpath.exists())

    def test_cleanup_keeps_primary_error(self):
        config = self.work / 'haproxy.cfg'
        config.write_text('config')
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(NAME, 'stop', side_effect=RuntimeError('stop failed')):
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                with self.assertRaisesRegex(ValueError, 'original failure'):
                    try:
                        raise ValueError('original failure')
                    finally:
                        NAME.cleanup(proc, self.work, [config])
        self.assertIn('cleanup failed: stop failed', errors.getvalue())
        self.assertFalse(config.exists())

    def test_readiness_rejects_reply_from_exited_child(self):
        path = self.work / 'admin.sock'
        path.touch()
        logpath = self.work / 'startup.log'
        for module, extra in ((NAME, (logpath,)), (API, (io.StringIO(),)), (BACKEND, (io.StringIO(), logpath))):
            with self.subTest(runner=module.__name__):
                proc = mock.Mock()
                proc.poll.side_effect = [None, 1, 1]
                proc.returncode = 1
                with mock.patch.object(module, 'cli', return_value='a reply'):
                    with self.assertRaisesRegex(RuntimeError, 'during startup') as failure:
                        module.wait_cli(proc, path, *extra)
                if (module is not API):
                    self.assertIn(str(logpath), str(failure.exception))

    def test_readiness_requires_nonempty_cli_reply(self):
        path = self.work / 'admin.sock'
        path.touch()
        proc = mock.Mock()
        proc.poll.return_value = None
        with mock.patch.object(NAME, 'cli', return_value='\n'):
            with mock.patch.object(NAME.time, 'monotonic', side_effect=[0, 4]):
                with self.assertRaisesRegex(RuntimeError, 'did not answer'):
                    NAME.wait_cli(proc, path, self.work / 'startup.log')

    def test_echo_handler_accepts_fragmented_line(self):
        client, server = socket.socketpair()
        failures = []

        def handle():
            try:
                with server:
                    NAME.EchoHandler(server, None, None)
            except BaseException as error:
                failures.append(error)

        worker = threading.Thread(target=handle)
        worker.start()
        try:
            with client:
                client.settimeout(2)
                for part in (b'backend-', b'name', b'\n'):
                    client.sendall(part)
                    actual = bytearray()
                    while len(actual) < len(part):
                        chunk = client.recv(len(part) - len(actual))
                        self.assertNotEqual(chunk, b'')
                        actual.extend(chunk)
                    self.assertEqual(actual, part)
        finally:
            worker.join(timeout=4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])

    def test_tcp_client_accepts_fragmented_reply(self):
        client, server = socket.socketpair()
        received = threading.Event()
        failures = []

        def echo():
            try:
                with server:
                    server.settimeout(2)
                    payload = bytearray()
                    while not payload.endswith(b'\n'):
                        part = server.recv(1024)
                        if not part:
                            raise RuntimeError('client closed before newline')
                        payload.extend(part)
                    server.sendall(payload[:3])
                    if not received.wait(2):
                        raise RuntimeError('client did not read the first fragment')
                    server.sendall(payload[3:])
            except BaseException as error:
                failures.append(error)

        worker = threading.Thread(target=echo)
        worker.start()
        try:
            with mock.patch.object(NAME.socket, 'socket', return_value=ConnectedSocket(client, received)):
                NAME.tcp_request(self.work / 'tcp.sock', b'backend-name\n')
        finally:
            client.close()
            worker.join(timeout=4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])

    def test_tcp_client_reports_truncated_reply(self):
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        conn.recv.side_effect = [b'backend-', b'']
        with mock.patch.object(NAME.socket, 'socket', return_value=conn):
            with self.assertRaisesRegex(RuntimeError, 'closed before the payload'):
                NAME.tcp_request(self.work / 'tcp.sock', b'backend-name\n')

    def test_config_timeout_keeps_partial_output(self):
        error = subprocess.TimeoutExpired(['haproxy'], 10, output=b'partial output', stderr=b'partial error')
        with mock.patch.object(API.subprocess, 'run', side_effect=error) as run:
            with self.assertRaisesRegex(API.CaseFailure, 'example: configuration check timed out after 10 seconds'):
                API.check_config(Path('/unused'), TESTDIR, {}, self.work, 'example', '')
        self.assertEqual((self.work / 'example.log').read_text(), 'partial outputpartial error')
        self.assertGreater(run.call_args.kwargs['timeout'], 0)

    def test_version_timeout_is_a_reported_failure(self):
        error = subprocess.TimeoutExpired(['haproxy', '-v'], 3)
        with mock.patch.object(API.subprocess, 'run', side_effect=error) as run:
            with self.assertRaisesRegex(API.CaseFailure, 'version probe timed out after 3 seconds'):
                API.probe_version(Path('/unused'))
        self.assertGreater(run.call_args.kwargs['timeout'], 0)

    def test_backend_probe_timeout_keeps_diagnostic(self):
        error = subprocess.TimeoutExpired(['haproxy'], 10, output=b'waiting for parser')
        with mock.patch.object(BACKEND.subprocess, 'run', side_effect=error) as run:
            with self.assertRaisesRegex(RuntimeError, 'probe timed out after 10 seconds: waiting for parser'):
                BACKEND.check_instance_api(Path('/unused'), TESTDIR)
        self.assertGreater(run.call_args.kwargs['timeout'], 0)

    def test_backend_probe_reports_missing_classes_as_unavailable(self):
        for name in ('otel', 'trace'):
            with self.subTest(filter_class=name):
                result = subprocess.CompletedProcess([], 1, '', "'filter-config' : unknown filter class '%s'" % name)
                with mock.patch.object(BACKEND.subprocess, 'run', return_value=result):
                    with contextlib.redirect_stderr(io.StringIO()) as errors:
                        self.assertFalse(BACKEND.check_instance_api(Path('/unused'), TESTDIR))
                self.assertIn('no %s filter class' % name, errors.getvalue())

    def test_stand_in_wrapper_is_reported_as_unavailable(self):
        result = subprocess.CompletedProcess([], 0, 'C++ version none', '')
        with mock.patch.object(sys, 'argv', ['run-backend-name.py', sys.executable]):
            with mock.patch.object(NAME.subprocess, 'run', return_value=result):
                with mock.patch.object(NAME.signal, 'signal'):
                    with contextlib.redirect_stderr(io.StringIO()) as errors:
                        self.assertEqual(NAME.main(), os.EX_UNAVAILABLE)
        self.assertIn('stand-in wrapper', errors.getvalue())


if (__name__ == '__main__'):
    unittest.main()
