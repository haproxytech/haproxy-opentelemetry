#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check benchmark failures, cleanup and level ordering with local processes.
#

import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import runner_common


TESTDIR = Path(__file__).resolve().parent
WORKROOT = Path(tempfile.gettempdir()) / ('haproxy-otel-usability-checks-%s' % os.geteuid())


class SpeedRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with runner_common.private_directory(WORKROOT):
            pass
        cls.test_lock = (WORKROOT / 'speed-runner.lock').open('w')
        cls.addClassCleanup(cls.test_lock.close)
        fcntl.flock(cls.test_lock, fcntl.LOCK_EX)

    def setUp(self):
        self.work = WORKROOT / 'speed-runner' / self._testMethodName
        # An interrupted run skips its cleanups and leaves the directory.
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.bin = self.work / 'bin'
        self.bin.mkdir()
        self.capture = self.work / 'capture.jsonl'
        self.children = self.work / 'children'
        self.children.mkdir()
        self.environment = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                                SPEED_CAPTURE=str(self.capture), SPEED_CHILDREN=str(self.children),
                                SPEED_LOCKDIR=str(self.work / 'lock'))
        self.environment.pop('OTEL_TEST_LOCK_FD', None)
        self.environment.pop('OTEL_TEST_READY_FILE', None)
        for name in ('test-speed.sh', 'run-scenario.py', 'runner_common.py'):
            shutil.copy2(TESTDIR / name, self.work / name)
        self.original = {}
        for name in ('sa', 'cmp', 'ctx', 'fe', 'be', 'full', 'tcp', 'updown'):
            directory = self.work / name
            directory.mkdir()
            for filename in ('haproxy.cfg', 'otel.cfg', 'otel.yml'):
                content = (TESTDIR / name / filename).read_bytes()
                (directory / filename).write_bytes(content)
                self.original[(name, filename)] = content
        # The benchmark must not take the scenario lock of the host.
        self.program(self.bin / 'python3', '''import importlib.util, os, pathlib, sys
if len(sys.argv) > 1 and sys.argv[1] == '-c':
    raise SystemExit(0)
if len(sys.argv) > 1 and os.path.basename(sys.argv[1]) == 'run-scenario.py':
    sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[1])))
    spec = importlib.util.spec_from_file_location('scenario_runner', sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.LOCKDIR = pathlib.Path(os.environ['SPEED_LOCKDIR'])
    raise SystemExit(module.main(sys.argv[2:]))
os.execv(sys.executable, [sys.executable] + sys.argv[1:])
''')
        self.program(self.bin / 'sleep', '''import os, sys
if sys.argv[1:] != ['10']:
    os.execv('/bin/sleep', ['sleep'] + sys.argv[1:])
''')
        self.program(self.bin / 'mpstat', 'print("Average: all 0 0 0 0 0 0 0 0 0 100")\n')
        self.program(self.bin / 'haterm', '''import os, pathlib, signal, time
root = pathlib.Path(os.environ['SPEED_CHILDREN'])
(root / ('backend-%s' % os.getpid())).write_text(str(os.getpid()))
signal.signal(signal.SIGTERM, lambda *_: exit(0))
if os.environ.get('SPEED_FAIL_ORIGIN'):
    raise SystemExit(7)
while True:
    time.sleep(0.01)
''')
        self.program(self.bin / 'wrk', '''import os, pathlib, time
root = pathlib.Path(os.environ['SPEED_CHILDREN'])
(root / ('wrk-%s' % os.getpid())).write_text(str(os.getpid()))
pathlib.Path('wrk.started').touch()
mode = os.environ.get('SPEED_WRK', '')
if mode == 'wait':
    while True:
        time.sleep(0.01)
if mode == 'fail':
    raise SystemExit(9)
print('Requests/sec: ' + ('0' if mode == 'zero' else '100'))
if mode == 'http-error':
    print('  Non-2xx or 3xx responses: 1')
if mode == 'socket-error':
    print('  Socket errors: connect 0, read 0, write 0, timeout 3')
''')
        runner = '''import json, os, pathlib, signal, sys, time
name = pathlib.Path(sys.argv[0]).stem.removeprefix('run-')
root = pathlib.Path(os.environ['SPEED_CHILDREN'])
(root / ('proxy-%s' % os.getpid())).write_text(str(os.getpid()))
if os.environ.get('SPEED_FAIL_START') in ('all', name):
    raise SystemExit(8)
record = {'scenario': name, 'haproxy': sys.argv[1]}
directory = pathlib.Path(sys.argv[sys.argv.index('--config-dir') + 1])
record['configuration'] = {filename: (directory / filename).read_text()
                           for filename in ('haproxy.cfg', 'otel.cfg', 'otel.yml')}
if name == 'fe-be':
    record.update({filename: pathlib.Path('be', filename).read_text()
                   for filename in ('haproxy.cfg', 'otel.cfg', 'otel.yml')})
with open(os.environ['SPEED_CAPTURE'], 'a') as stream:
    stream.write(json.dumps(record) + '\\n')
ready = pathlib.Path(os.environ['OTEL_TEST_READY_FILE'])
pidfile = pathlib.Path(sys.argv[2])
pidfile.write_text(str(os.getpid()))
def stop(*_):
    (root / ('soft-%s' % os.getpid())).touch()
    ready.unlink(missing_ok=True)
    pidfile.unlink(missing_ok=True)
    raise SystemExit(11 if os.environ.get('SPEED_FAIL_STOP') else 0)
signal.signal(signal.SIGUSR1, stop)
ready.touch()
print('Scenario ready.', flush=True)
while True:
    time.sleep(0.01)
'''
        for name in ('sa', 'cmp', 'ctx', 'fe-be', 'full', 'tcp', 'updown'):
            self.program(self.work / ('run-' + name + '.sh'), runner)
        self.haproxy = self.bin / 'haproxy'
        self.program(self.haproxy, '')

    def program(self, path, body):
        path.write_text('#!' + sys.executable + '\n' + body)
        path.chmod(0o755)

    def command(self, scenario='sa', rates='100.0'):
        return ['./test-speed.sh', '-b', str(self.bin / 'haterm'), '-d', '1', '-e', str(self.haproxy), '-r', rates, scenario]

    def run_benchmark(self, scenario='sa', rates='100.0', directory=None, **environment):
        command = self.command(scenario, rates)
        if (directory is not None):
            command.append(str(directory))
        result = subprocess.run(command, cwd=self.work,
                                env=dict(self.environment, **environment), capture_output=True, text=True, timeout=12)
        self.assert_restored()
        return result

    def assert_restored(self):
        for (directory, name), content in self.original.items():
            self.assertEqual((self.work / directory / name).read_bytes(), content)
            self.assertFalse((self.work / directory / (name + '.orig')).exists())
        for path in self.children.iterdir():
            if path.name.startswith(('backend-', 'wrk-', 'proxy-')):
                with self.assertRaises(ProcessLookupError, msg='unreaped child ' + path.name):
                    os.kill(int(path.read_text()), 0)

    def test_backend_restored_for_reordered_levels(self):
        result = self.run_benchmark('fe-be', 'off unsampled disabled 100.0')
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line) for line in self.capture.read_text().splitlines()]
        self.assertEqual(len(records), 4)
        self.assertNotIn('\n    filter opentelemetry', records[0]['haproxy.cfg'])
        for index in (1, 2, 3):
            self.assertIn('\n    filter opentelemetry', records[index]['haproxy.cfg'])
        self.assertIn('always_off', records[1]['otel.yml'])
        self.assertIn('\n        option disabled', records[2]['otel.cfg'])
        self.assertIn('\n        no option disabled', records[3]['otel.cfg'])
        self.assertEqual(len(list(self.children.glob('soft-*'))), 4)

    def alternate_directory(self, scenario):
        directory = self.work / 'alternate config'
        shutil.copytree(self.work / scenario, directory)
        for filename in ('haproxy.cfg', 'otel.cfg', 'otel.yml'):
            self.original[(directory.name, filename)] = (directory / filename).read_bytes()
        return directory

    def test_alternate_directory_levels_are_loaded_and_restored(self):
        directory = self.alternate_directory('sa')
        result = self.run_benchmark(rates='off disabled 25.0', directory=directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line)['configuration'] for line in self.capture.read_text().splitlines()]
        self.assertNotIn('\n    filter opentelemetry', records[0]['haproxy.cfg'])
        self.assertIn('\n        option disabled', records[1]['otel.cfg'])
        self.assertIn('\n        rate-limit 25.0', records[2]['otel.cfg'])
        for record in records:
            for signal_name in ('traces', 'metrics', 'logs'):
                self.assertIn('exporters:  exporter_%s_dev_null' % signal_name, record['otel.yml'])

    def test_alternate_frontend_keeps_backend_levels_and_restoration(self):
        directory = self.alternate_directory('fe')
        result = self.run_benchmark('fe-be', 'off 100.0', directory=directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line) for line in self.capture.read_text().splitlines()]
        self.assertNotIn('\n    filter opentelemetry', records[0]['configuration']['haproxy.cfg'])
        self.assertNotIn('\n    filter opentelemetry', records[0]['haproxy.cfg'])
        self.assertIn('\n    filter opentelemetry', records[1]['configuration']['haproxy.cfg'])
        self.assertIn('\n    filter opentelemetry', records[1]['haproxy.cfg'])

    def test_alternate_directory_is_restored_after_startup_failure(self):
        directory = self.alternate_directory('sa')
        result = self.run_benchmark(directory=directory, SPEED_FAIL_START='all')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('startup failed', result.stderr)
        self.assertFalse((self.work / 'wrk.started').exists())

    def test_empty_rate_lists_are_refused_before_startup(self):
        for rates in ('', ' ', '\t', '\n', ' \t\n '):
            with self.subTest(rates=rates):
                result = self.run_benchmark(rates=rates)
                self.assertEqual(result.returncode, os.EX_USAGE, result.stderr)
                self.assertIn('rate-limit list must not be empty', result.stderr)
                self.assertEqual(list(self.children.iterdir()), [])
                self.assertFalse((self.work / '_logs').exists())

    def test_backend_directory_is_refused_as_frontend(self):
        for directory in ('be', './be', 'be/', self.work / 'be'):
            with self.subTest(directory=directory):
                result = self.run_benchmark('fe-be', directory=directory)
                self.assertEqual(result.returncode, os.EX_USAGE, result.stderr)
                self.assertIn('the backend always runs from be', result.stderr)
                self.assertEqual(list(self.children.iterdir()), [])
                self.assertFalse((self.work / '_logs').exists())

    def test_startup_failure(self):
        result = self.run_benchmark(SPEED_FAIL_START='all')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('startup failed', result.stderr)
        self.assertFalse((self.work / 'wrk.started').exists())

    def test_origin_failure(self):
        result = self.run_benchmark(SPEED_FAIL_ORIGIN='true')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Origin startup failed', result.stderr)
        self.assertFalse((self.work / 'wrk.started').exists())

    def test_failed_load_and_invalid_measurements(self):
        for mode in ('fail', 'zero', 'http-error'):
            with self.subTest(mode=mode):
                result = self.run_benchmark(SPEED_WRK=mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('load run failed', result.stderr)

    def test_socket_errors_warn_without_failing(self):
        result = self.run_benchmark(SPEED_WRK='socket-error')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('wrk reported socket errors', result.stderr)

    def test_result_file_holds_only_measurements(self):
        result = self.run_benchmark()
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.work / '_logs' / 'README-speed-sa').read_text()
        self.assertIn('Requests/sec:', text)
        self.assertNotIn('Scenario ready', text)

    def test_named_executable_reaches_every_runner(self):
        result = self.run_benchmark('all')
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line) for line in self.capture.read_text().splitlines()]
        self.assertEqual([record['scenario'] for record in records], ['sa', 'cmp', 'ctx', 'fe-be', 'full', 'tcp', 'updown'])
        self.assertEqual({record['haproxy'] for record in records}, {str(self.haproxy)})

    def test_missing_executable_is_refused_before_startup(self):
        result = subprocess.run(['./test-speed.sh', '-e', str(self.work / 'absent'), 'sa'], cwd=self.work, env=self.environment,
                                capture_output=True, text=True, timeout=2)
        self.assertEqual(result.returncode, os.EX_NOINPUT)
        self.assertIn('absent', result.stderr)
        self.assertEqual(list(self.children.iterdir()), [])
        self.assert_restored()

    def test_run_outside_test_directory(self):
        result = subprocess.run([str(self.work / 'test-speed.sh'), 'sa'], cwd=self.bin, env=self.environment,
                                capture_output=True, text=True, timeout=2)
        self.assertEqual(result.returncode, os.EX_USAGE)
        self.assertIn('from the test directory', result.stderr)

    def test_failed_proxy_shutdown(self):
        result = self.run_benchmark(SPEED_FAIL_STOP='true')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HAProxy failed', result.stderr)

    def test_all_stops_after_first_failure(self):
        result = self.run_benchmark('all', SPEED_FAIL_START='cmp')
        self.assertNotEqual(result.returncode, 0)
        records = [json.loads(line) for line in self.capture.read_text().splitlines()]
        self.assertEqual([record['scenario'] for record in records], ['sa'])

    def interrupted_run(self, scenario, signum=signal.SIGTERM):
        process = subprocess.Popen(self.command(scenario), cwd=self.work,
                                   env=dict(self.environment, SPEED_WRK='wait'),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not (self.work / 'wrk.started').exists():
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline, 'load did not start')
                time.sleep(0.01)
            process.send_signal(signum)
            _, error = process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0, error)
            self.assertEqual(len(list(self.children.glob('soft-*'))), 1)
            self.assert_restored()
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                process.communicate(timeout=5)

    def test_term_cleans_up_owned_processes(self):
        self.interrupted_run('sa')

    def test_hup_cleans_up_owned_processes(self):
        self.interrupted_run('sa', signal.SIGHUP)

    def test_quit_cleans_up_owned_processes(self):
        self.interrupted_run('sa', signal.SIGQUIT)

    def test_all_runs_when_started_through_sh(self):
        result = subprocess.run(['/bin/sh', 'test-speed.sh'] + self.command('all')[1:], cwd=self.work, env=self.environment,
                                capture_output=True, text=True, timeout=12)
        self.assert_restored()
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line) for line in self.capture.read_text().splitlines()]
        self.assertEqual([record['scenario'] for record in records], ['sa', 'cmp', 'ctx', 'fe-be', 'full', 'tcp', 'updown'])

    def test_term_cleans_up_all_child_benchmark(self):
        self.interrupted_run('all')

    def test_usage_streams_and_status(self):
        for args, status, stdout in (([], os.EX_USAGE, False), (['-h'], 0, True)):
            result = subprocess.run(['./test-speed.sh'] + args, cwd=self.work, env=self.environment,
                                    capture_output=True, text=True, timeout=2)
            self.assertEqual(result.returncode, status)
            self.assertIn('usage:', result.stdout if stdout else result.stderr)
            self.assertEqual(result.stderr if stdout else result.stdout, '')


if (__name__ == '__main__'):
    unittest.main()
