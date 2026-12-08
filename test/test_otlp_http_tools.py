#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Local-only regression tests for OTLP/HTTP capture and replay.
#
import base64
import contextlib
import fcntl
import gzip
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import runner_common


def load_tool(name):
    path = Path(__file__).with_name(name + '.py')
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recorder = load_tool('otlp_http-recorder')
replay = load_tool('otlp_http-replay')
WORKROOT = Path(tempfile.gettempdir()) / ('haproxy-otel-usability-checks-%s' % os.geteuid())


@contextlib.contextmanager
def serve(handler):
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def post(server, path, body, headers):
    connection = http.client.HTTPConnection(*server.server_address, timeout=2)
    try:
        connection.request('POST', path, body=body, headers=headers)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def capture_handler(sink):
    class Handler(recorder.OTLPHandler):
        endpoints = {'/v1/traces': sink}
        stats = {'/v1/traces': {'count': 0, 'bytes': 0}}
        lock = threading.Lock()
        quiet = True
        upstream_url = None
    return Handler


class ReceivingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        self.server.received.append((self.path, self.headers, body))
        self.send_response(503 if (self.path == '/fail') else 200)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


class HTTPToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with runner_common.private_directory(WORKROOT):
            pass
        cls.test_lock = (WORKROOT / 'otlp-tools.lock').open('w')
        cls.addClassCleanup(cls.test_lock.close)
        fcntl.flock(cls.test_lock, fcntl.LOCK_EX)

    def replay_files(self, server, files, names, dry_run=False):
        def open_capture(path, *args, **kwargs):
            if (path not in files):
                raise FileNotFoundError(path)
            return io.StringIO(files[path])

        args = ['otlp_http-replay.py', '--quiet', '--target',
                'http://127.0.0.1:%d' % server.server_port]
        if (dry_run == True):
            args.append('--dry-run')
        args.extend(names)
        with mock.patch.object(replay.sys, 'argv', args), \
             mock.patch.object(replay.sys, 'stderr', io.StringIO()), \
             mock.patch('builtins.open', side_effect=open_capture):
            return replay.main()

    def replay_capture(self, capture):
        with serve(ReceivingHandler) as server:
            server.received = []
            status = self.replay_files(server, {'capture': capture}, ['capture'])
            self.assertEqual(status, 0)
            self.assertEqual(len(server.received), 1)
            return server.received[0]

    def post_raw(self, server, framing, body):
        with socket.create_connection(server.server_address, timeout=2) as connection:
            connection.sendall(b'POST /v1/traces HTTP/1.1\r\nHost: localhost\r\n'
                               b'Content-Type: application/x-protobuf\r\n' + framing + b'\r\n' + body)
            connection.shutdown(socket.SHUT_WR)
            with http.client.HTTPResponse(connection) as response:
                response.begin()
                response.read()
                return response.status

    def test_invalid_request_framing_is_not_recorded_or_forwarded(self):
        cases = (
            ('short', b'Content-Length: 10\r\n', b'abc', 400),
            ('empty-short', b'Content-Length: 1\r\n', b'', 400),
            ('chunked', b'Transfer-Encoding: chunked\r\n', b'3\r\nabc\r\n0\r\n\r\n', 501),
            ('ambiguous', b'Transfer-Encoding: chunked\r\nContent-Length: 3\r\n', b'abc', 501),
            ('missing', b'', b'abc', 411),
            ('invalid', b'Content-Length: unknown\r\n', b'abc', 400),
            ('negative', b'Content-Length: -1\r\n', b'abc', 400),
            ('duplicate', b'Content-Length: 3\r\nContent-Length: 3\r\n', b'abc', 400),
            ('over-limit', b'Content-Length: 17\r\n', b'a' * 17, 413),
            ('oversized', b'Content-Length: 99999999999999999999\r\n', b'abc', 413),
            ('unparsable', b'Content-Length: ' + b'9' * 5000 + b'\r\n', b'abc', 413),
        )
        for name, framing, body, expected in cases:
            with self.subTest(framing=name):
                sink = io.BytesIO()
                handler = capture_handler(sink)
                handler.upstream_url = 'http://127.0.0.1:1'
                handler.max_body_bytes = 16
                with mock.patch.object(handler, '_forward') as forward, serve(handler) as server:
                    self.assertEqual(self.post_raw(server, framing, body), expected)
                    forward.assert_not_called()
                self.assertEqual(sink.getvalue(), b'')
                self.assertEqual(handler.stats['/v1/traces'], {'count': 0, 'bytes': 0})

    def test_padded_length_at_the_limit_is_recorded(self):
        sink = io.BytesIO()
        handler = capture_handler(sink)
        handler.max_body_bytes = 3
        with serve(handler) as server:
            self.assertEqual(self.post_raw(server, b'Content-Length: 3 \t\r\n', b'abc'), 200)
        self.assertEqual(handler.stats['/v1/traces'], {'count': 1, 'bytes': 3})

    def test_zero_length_request_is_recorded(self):
        sink = io.BytesIO()
        handler = capture_handler(sink)
        with serve(handler) as server:
            self.assertEqual(post(server, '/v1/traces', b'', {'Content-Type': 'application/x-protobuf'}), 200)
        records = list(replay.parse_records(sink.getvalue().decode()))
        self.assertEqual([record[3] for record in records], [b''])
        self.assertEqual(handler.stats['/v1/traces'], {'count': 1, 'bytes': 0})

    def test_invalid_replay_target_is_a_usage_error(self):
        for target in ('not-a-url', 'http://[invalid', 'http://127.0.0.1:invalid', 'http://'):
            with self.subTest(target=target):
                with mock.patch.object(replay.sys, 'argv', ['otlp_http-replay.py', '--target', target, 'capture']), \
                     contextlib.redirect_stderr(io.StringIO()) as errors:
                    with self.assertRaises(SystemExit) as status:
                        replay.main()
                self.assertEqual(status.exception.code, os.EX_USAGE)
                self.assertIn('--target', errors.getvalue())
                self.assertNotIn('Replayed', errors.getvalue())

    def test_gzip_json_round_trip(self):
        body = b'{"resourceSpans": [], "message": "captured"}'
        compressed = gzip.compress(body, mtime=0)
        for pretty in (False, True):
            with self.subTest(pretty=pretty):
                sink = io.BytesIO()
                handler = capture_handler(sink)
                handler.pretty_enabled = pretty
                with serve(handler) as server:
                    self.assertEqual(post(server, '/v1/traces', compressed, {
                        'Content-Type': 'application/json',
                        'Content-Encoding': 'gzip',
                    }), 200)
                capture = sink.getvalue().decode()
                self.assertIn('# body decoded from Content-Encoding: gzip (', capture)
                path, headers, replayed = self.replay_capture(capture)
                self.assertEqual(path, '/v1/traces')
                self.assertIsNone(headers.get('Content-Encoding'))
                self.assertEqual(json.loads(replayed), json.loads(body))

    def test_gzip_protobuf_round_trip_preserves_wire_bytes(self):
        body = b'\x0a\x05\x00\xff\n\x80\x01'
        compressed = gzip.compress(body, mtime=0)
        sink = io.BytesIO()
        with serve(capture_handler(sink)) as server:
            self.assertEqual(post(server, '/v1/traces', compressed, {
                'Content-Type': 'application/x-protobuf',
                'Content-Encoding': 'gzip',
            }), 200)
        capture = sink.getvalue().decode()
        self.assertNotIn('# body decoded from Content-Encoding:', capture)
        path, headers, replayed = self.replay_capture(capture)
        self.assertEqual(path, '/v1/traces')
        self.assertEqual(headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(replayed, compressed)
        self.assertEqual(gzip.decompress(replayed), body)

    def test_existing_decompressed_protobuf_capture(self):
        body = b'\x0a\x03\x00\xff\n'
        capture = (
            '=== POST /v1/traces from 127.0.0.1 ===\n'
            'Content-Type: application/x-protobuf\n'
            'cOnTeNt-EnCoDiNg: gzip\n'
            '\n'
            '# body decoded from Content-Encoding: gzip (25 -> 5 bytes)\n'
            '# body-base64 (5 bytes):\n' +
            base64.b64encode(body).decode() + '\n\n'
        )
        path, headers, replayed = self.replay_capture(capture)
        self.assertEqual(path, '/v1/traces')
        self.assertIsNone(headers.get('Content-Encoding'))
        self.assertEqual(replayed, body)

    def test_failed_gzip_decode_preserves_wire_bytes(self):
        # A bad header and a bad deflate stream fail in different ways.
        damaged = bytearray(gzip.compress(b'{"resourceSpans": []}' * 50, mtime=0))
        damaged[14:20] = b'\xff' * 6
        for body in (b'not a gzip stream', bytes(damaged)):
            with self.subTest(body=body[:4]):
                sink = io.BytesIO()
                with serve(capture_handler(sink)) as server:
                    self.assertEqual(post(server, '/v1/traces', body, {
                        'Content-Type': 'application/json',
                        'Content-Encoding': 'gzip',
                    }), 200)
                capture = sink.getvalue().decode()
                self.assertIn('# gzip decode failed', capture)
                _, headers, replayed = self.replay_capture(capture)
                self.assertEqual(headers.get('Content-Encoding'), 'gzip')
                self.assertEqual(replayed, body)

    def test_damaged_base64_record_is_not_sent(self):
        body = b'\x0a\x05\x00\xff\n\x80\x01'
        head = ('=== POST /v1/traces from 127.0.0.1 ===\n'
                'Content-Type: application/x-protobuf\n\n'
                '# body-base64 (%d bytes):\n' % len(body))
        encoded = base64.b64encode(body).decode()
        files = {
            'good': head + encoded + '\n\n',
            'cut': head,
            'short': head + base64.b64encode(body[:3]).decode() + '\n\n',
            'padding': head + encoded[:-1] + '\n\n',
        }
        with serve(ReceivingHandler) as server:
            server.received = []
            for names, dry_run in ((['cut'], False), (['short'], False), (['padding'], False),
                                   (['good', 'cut'], False), (['cut'], True)):
                with self.subTest(names=names, dry_run=dry_run):
                    self.assertEqual(self.replay_files(server, files, names, dry_run), os.EX_DATAERR)
            self.assertEqual([received[2] for received in server.received], [body])

    def test_port_out_of_range_is_a_usage_error(self):
        with mock.patch.object(recorder.sys, 'argv', ['otlp_http-recorder.py', '--port', '70000']), \
             mock.patch.object(recorder.sys, 'stderr', io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as status:
                recorder.main()
        self.assertEqual(status.exception.code, os.EX_USAGE)
        self.assertIn('between 0 and 65535', errors.getvalue())

    def test_failed_reopen_keeps_recording(self):
        work = WORKROOT / 'otlp-tools'
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, work)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        errors = work / 'stderr'
        with errors.open('w') as stream:
            process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('otlp_http-recorder.py')), '--quiet',
                                        '--host', '127.0.0.1', '--port', str(port), '--prefix', str(work / 'capture')],
                                       stderr=stream)

        def send(body):
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
            try:
                connection.request('POST', '/v1/traces', body=body, headers={'Content-Type': 'application/json'})
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        def wait_for(predicate):
            deadline = time.monotonic() + 5
            while not predicate():
                self.assertIsNone(process.poll(), errors.read_text())
                self.assertLess(time.monotonic(), deadline, errors.read_text())
                time.sleep(0.02)

        try:
            wait_for(lambda: 'listening' in errors.read_text())
            self.assertEqual(send(b'{"record": "first"}'), 200)
            # A directory in the place of the log makes the reopen fail.
            (work / 'capture-traces').rename(work / 'kept-traces')
            (work / 'capture-traces').mkdir()
            process.send_signal(signal.SIGHUP)
            wait_for(lambda: 'keeping the open file' in errors.read_text())
            self.assertEqual(send(b'{"record": "second"}'), 200)
            process.send_signal(signal.SIGUSR1)
            self.assertEqual(process.wait(timeout=5), 0, errors.read_text())
        finally:
            if (process.poll() is None):
                process.kill()
                process.wait()
        capture = (work / 'kept-traces').read_text()
        self.assertIn('"first"', capture)
        self.assertIn('"second"', capture)

    def test_replay_status_keeps_every_failure(self):
        files = {
            name: ('=== POST %s from 127.0.0.1 ===\n'
                   'Content-Type: application/json\n\n{}\n\n' % path)
            for name, path in (('success', '/v1/traces'), ('failure', '/fail'))
        }
        cases = (
            (['success'], False, os.EX_OK),
            (['missing'], False, os.EX_NOINPUT),
            (['failure'], False, os.EX_SOFTWARE),
            (['success', 'failure'], False, os.EX_SOFTWARE),
            (['failure', 'success'], False, os.EX_SOFTWARE),
            (['success', 'missing'], False, os.EX_NOINPUT),
            (['missing', 'success'], False, os.EX_NOINPUT),
            (['success', 'failure', 'missing'], False, os.EX_SOFTWARE),
            (['missing', 'failure'], False, os.EX_SOFTWARE),
            (['success'], True, os.EX_OK),
            (['success', 'missing'], True, os.EX_NOINPUT),
        )
        with serve(ReceivingHandler) as server:
            server.received = []
            for names, dry_run, expected in cases:
                with self.subTest(names=names, dry_run=dry_run):
                    self.assertEqual(self.replay_files(server, files, names,
                                                       dry_run), expected)

    def test_rotation_during_request_uses_current_sink(self):
        old_sink = io.BytesIO()
        new_sink = io.BytesIO()
        new_sink.write(b'previous capture\n')
        recording = threading.Event()
        resume = threading.Event()
        handler = capture_handler(old_sink)

        class PausedHandler(handler):
            def _record(self, *args):
                recording.set()
                if (resume.wait(timeout=2) == False):
                    raise TimeoutError('recording was not resumed')
                super()._record(*args)

        result = []
        errors = []
        with serve(PausedHandler) as server:
            def send_request():
                try:
                    result.append(post(server, '/v1/traces', b'{"rotated": true}',
                                       {'Content-Type': 'application/json'}))
                except Exception as e:
                    errors.append(e)

            request = threading.Thread(target=send_request, daemon=True)
            request.start()
            try:
                self.assertTrue(recording.wait(timeout=2))
                # The request has read its body but has not taken the write
                # lock.  Rotate exactly here, rather than depending on timing.
                with handler.lock:
                    old_sink.close()
                    handler.endpoints['/v1/traces'] = new_sink
            finally:
                resume.set()
                request.join(timeout=2)
            self.assertFalse(request.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(result, [200])
        capture = new_sink.getvalue().decode()
        self.assertTrue(capture.startswith('previous capture\n'))
        _, headers, replayed = self.replay_capture(capture)
        self.assertEqual(headers.get('Content-Type'), 'application/json')
        self.assertEqual(json.loads(replayed), {'rotated': True})


if (__name__ == '__main__'):
    unittest.main()
