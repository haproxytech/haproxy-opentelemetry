#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#

import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import unittest

import runner_common


TESTDIR = Path(__file__).resolve().parent
WORKROOT = Path(os.environ.get('TMPDIR', '/tmp')) / ('haproxy-otel-usability-checks-%s' % os.geteuid())
BOOTSTRAP = '''\
import importlib.util
import os
from pathlib import Path
import sys
sys.path.insert(0, os.path.dirname(os.environ['SCENARIO_MODULE']))
spec = importlib.util.spec_from_file_location('scenario_runner', os.environ['SCENARIO_MODULE'])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
work = Path(os.environ['SCENARIO_WORK'])
module.TESTDIR = work
module.DEFAULT_HAPROXY = work / 'haproxy'
module.LOCKDIR = work / 'lock'
module.DEFAULT_SOCKET = work / 'sa.sock'
module.SOCKETS = {name: work / (name + '.sock') for name in ('fe', 'be', 'class', 'trace')}
module.STARTUP_TIMEOUT = 0.5
module.STOP_TIMEOUT = 0.5
module.PROBE_TIMEOUT = 0.3
sys.exit(module.main())
'''
FAKE_HAPROXY = '''\
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time

if '-vv' in sys.argv:
    if os.environ.get('SCENARIO_HANG_PROBE'):
        time.sleep(60)
    print('Available filter classes: otel; +TRACE ')
    sys.exit(0)
work = Path(os.environ['SCENARIO_WORK'])
configs = [sys.argv[index + 1] for index, arg in enumerate(sys.argv) if arg == '-f']
loaded_configs = [Path(config).read_text() for config in configs]
config = json.loads(loaded_configs[-1])
name = config['name']
reference = Path(config['reference']).read_text()
stopping = False

def record(event, signum=None):
    with (work / 'events.jsonl').open('a') as output:
        output.write(json.dumps({'name': name, 'pid': os.getpid(), 'event': event,
                                 'signal': signum, 'argv': sys.argv[1:],
                                 'configs': loaded_configs, 'reference': reference}) + '\\n')

def stop(signum, frame):
    global stopping
    record('signal', signum)
    if (signum == signal.SIGUSR1 and
            os.environ.get('SCENARIO_IGNORE_USR1') == name):
        return
    stopping = True

if os.environ.get('SCENARIO_SLOW_START') == name:
    # HAProxy installs its soft-stop handler late in its startup.
    record('start')
    time.sleep(60)
for signum in (signal.SIGUSR1, signal.SIGTERM, signal.SIGINT):
    signal.signal(signum, stop)
record('start')
if os.environ.get('SCENARIO_FAIL_START') == name:
    sys.exit(42)
path = work / (name + '.sock')
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
    server.bind(str(path))
    server.listen()
    server.settimeout(0.02)
    try:
        while not stopping:
            if (work / ('fail-' + name)).exists():
                sys.exit(42)
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            with conn:
                command = conn.recv(4096)
                if (os.environ.get('SCENARIO_NO_REPLY') != name and
                        command == b'show version\\n'):
                    conn.sendall(b'3.5-test\\n')
    finally:
        path.unlink()
record('exit')
'''
LOCK_HOLDER = '''\
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
work = Path(os.environ['SCENARIO_WORK'])
child = subprocess.Popen([sys.executable, '-c', os.environ['SCENARIO_BOOTSTRAP'],
                          'sa', str(work / 'haproxy'), str(work / 'nested.pid'),
                          str(work / 'nested.log')],
                         pass_fds=(int(os.environ['OTEL_TEST_LOCK_FD']),))

def stop(signum, frame):
    if child.poll() is None:
        child.send_signal(signal.SIGUSR1)
    child.wait()
    sys.exit(0)

signal.signal(signal.SIGUSR1, stop)
(work / 'nested-runner.pid').write_text(str(child.pid))
status = child.wait()
(work / 'between-runs').touch()
while not (work / 'release-lock').exists():
    time.sleep(0.01)
sys.exit(status)
'''


class ScenarioRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with runner_common.private_directory(WORKROOT):
            pass
        cls.test_lock = (WORKROOT / 'scenario-regression.lock').open('w')
        fcntl.flock(cls.test_lock.fileno(), fcntl.LOCK_EX)

    @classmethod
    def tearDownClass(cls):
        cls.test_lock.close()

    def setUp(self):
        self.work = WORKROOT / ('scenario-runner-%s' % os.getuid())
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(mode=0o700)
        self.processes = []
        self.environment = dict(os.environ, SCENARIO_WORK=str(self.work),
                                SCENARIO_MODULE=str(TESTDIR / 'run-scenario.py'),
                                SCENARIO_BOOTSTRAP=BOOTSTRAP)
        self.environment.pop('OTEL_TEST_LOCK_FD', None)
        self.environment.pop('OTEL_TEST_READY_FILE', None)
        self.binary = self.work / 'haproxy'
        self.binary.write_text('#!%s\n%s' % (sys.executable, FAKE_HAPROXY))
        self.binary.chmod(0o700)
        (self.work / 'haproxy-common.cfg').write_text('# shared config\n')
        (self.work / 'shared-reference').write_text('reference from TESTDIR\n')
        for name in ('sa', 'cmp', 'ctx', 'fe', 'be', 'full', 'tcp', 'updown',
                     'optctx', 'empty', 'class', 'err', 'lua', 'trace', 'outsider'):
            directory = self.work / name
            directory.mkdir()
            (directory / 'haproxy.cfg').write_text(json.dumps({
                'name': name, 'setting': 'default-' + name,
                'reference': 'shared-reference'}))
        bindir = self.work / 'bin'
        bindir.mkdir()
        shim = bindir / 'python3'
        shim.write_text('#!%s\nimport sys\nsys.argv = sys.argv[1:]\n%s' %
                        (sys.executable, BOOTSTRAP))
        shim.chmod(0o700)
        self.environment['PATH'] = str(bindir) + os.pathsep + os.environ.get('PATH', '')

    def tearDown(self):
        for process in reversed(self.processes):
            if (process.poll() is None):
                process.send_signal(signal.SIGUSR1)
            try:
                process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
        # Reap orphaned fake children if a broken supervisor left any behind.
        for event in self.events():
            if (event['event'] == 'start'):
                try:
                    os.kill(event['pid'], signal.SIGUSR1)
                except ProcessLookupError:
                    pass
        shutil.rmtree(self.work)

    def launch(self, command, environment=None, pass_fds=(), cwd=None):
        process = subprocess.Popen(command, cwd=cwd or self.work,
                                   env=environment or self.environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, pass_fds=pass_fds,
                                   start_new_session=True)
        self.processes.append(process)
        return process

    def start(self, scenario='sa', label='run', extra=None, binary=None,
              pass_fds=(), arguments=(), cwd=None):
        environment = dict(self.environment, OTEL_TEST_READY_FILE=str(self.marker(label)))
        if extra:
            environment.update(extra)
        return self.launch(['/bin/sh', str(TESTDIR / ('run-%s.sh' % scenario)),
                            str(self.binary if binary is None else binary),
                            str(self.work / (label + '.pid')),
                            str(self.work / (label + '.log'))] + list(arguments), environment, pass_fds, cwd)

    def marker(self, label='run'):
        return self.work / (label + '.ready')

    def wait_for(self, predicate, process):
        deadline = time.monotonic() + 3
        while not predicate():
            if (process.poll() is not None):
                output, errors = process.communicate()
                self.fail('runner exited with %s: %s%s' %
                          (process.returncode, output, errors))
            if (time.monotonic() >= deadline):
                self.fail('runner did not reach the expected state')
            time.sleep(0.01)

    def events(self):
        path = self.work / 'events.jsonl'
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def assert_gone(self, pid):
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def finish(self, process, signum=signal.SIGUSR1):
        process.send_signal(signum)
        output, errors = process.communicate(timeout=3)
        self.assertEqual(process.returncode, 0, output + errors)

    def test_config_directory_loads_content(self):
        for absolute in (False, True):
            with self.subTest(absolute=absolute):
                # A relative directory is looked up from where the runner starts.
                origin = self.work / ('origin-%s' % absolute)
                directory = origin / 'alternate config'
                directory.mkdir(parents=True)
                content = json.dumps({'name': 'sa', 'setting': 'alternate-sa',
                                      'reference': 'shared-reference'})
                (directory / 'haproxy.cfg').write_text(content)
                # A config-relative reference would load the wrong content.
                (directory / 'shared-reference').write_text('wrong reference\n')
                argument = str(directory if absolute else directory.relative_to(origin))
                label = 'custom-%s' % absolute
                runner = self.start(label=label, arguments=('--config-dir', argument), cwd=origin)
                self.wait_for(lambda: self.marker(label).exists(), runner)
                pidfile = self.work / (label + '.pid')
                pid = int(pidfile.read_text())
                event = next(event for event in self.events()
                             if event['pid'] == pid and event['event'] == 'start')
                self.assertEqual(event['configs'], ['# shared config\n', content])
                self.assertEqual(event['reference'], 'reference from TESTDIR\n')
                self.finish(runner)
                self.assertFalse(pidfile.exists())
                self.assertFalse(self.marker(label).exists())
                self.assert_gone(pid)

    def test_config_directory_option_between_arguments(self):
        directory = self.work / 'alternate trace config'
        directory.mkdir()
        content = json.dumps({'name': 'trace', 'setting': 'alternate-trace',
                              'reference': 'shared-reference'})
        (directory / 'haproxy.cfg').write_text(content)
        runner = self.start('trace', arguments=('--config-dir', str(directory), 'otel:user:clean'))
        self.wait_for(lambda: self.marker().exists(), runner)
        pid = int((self.work / 'run.pid').read_text())
        event = next(event for event in self.events()
                     if event['pid'] == pid and event['event'] == 'start')
        self.assertEqual(event['configs'][-1], content)
        self.assertEqual(event['argv'][event['argv'].index('-dt') + 1], 'otel:user:clean')
        self.finish(runner)

    def test_fe_be_config_directory_overrides_only_frontend(self):
        directory = self.work / 'alternate frontend config'
        directory.mkdir()
        content = json.dumps({'name': 'fe', 'setting': 'alternate-fe',
                              'reference': 'shared-reference'})
        (directory / 'haproxy.cfg').write_text(content)
        runner = self.start('fe-be', arguments=('--config-dir', str(directory)))
        self.wait_for(lambda: self.marker().exists(), runner)
        pids = {}
        for name, expected in (('fe', content),
                               ('be', (self.work / 'be/haproxy.cfg').read_text())):
            pid = int((self.work / ('run.pid-' + name)).read_text())
            pids[name] = pid
            event = next(event for event in self.events()
                         if event['pid'] == pid and event['event'] == 'start')
            self.assertEqual(event['name'], name)
            self.assertEqual(event['configs'], ['# shared config\n', expected])
            self.assertEqual(event['reference'], 'reference from TESTDIR\n')
        self.finish(runner)
        self.assertFalse(self.marker().exists())
        for name, pid in pids.items():
            self.assertFalse((self.work / ('run.pid-' + name)).exists())
            self.assert_gone(pid)

    def test_signals_reap_only_owned_children_and_remove_pidfiles(self):
        outsider = self.launch([str(self.binary), '-f', 'outsider/haproxy.cfg'])
        self.wait_for(lambda: (self.work / 'outsider.sock').exists(), outsider)
        for signum in (signal.SIGUSR1, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
            with self.subTest(signal=signum):
                label = str(signum.value)
                runner = self.start('fe-be', label)
                self.wait_for(lambda: self.marker(label).exists(), runner)
                pidfiles = [self.work / (label + '.pid-' + side) for side in ('fe', 'be')]
                pids = [int(path.read_text()) for path in pidfiles]
                self.assertNotIn(runner.pid, pids)
                self.assertNotEqual(*pids)
                self.finish(runner, signum)
                self.assertFalse(self.marker(label).exists())
                for pid, pidfile in zip(pids, pidfiles):
                    self.assertFalse(pidfile.exists())
                    self.assert_gone(pid)
                    signals = [event['signal'] for event in self.events()
                               if event['pid'] == pid and event['event'] == 'signal']
                    self.assertEqual(signals, [signal.SIGUSR1])
                self.assertIsNone(outsider.poll())
        self.assertFalse(any(event['event'] == 'signal' and event['name'] == 'outsider'
                             for event in self.events()))

    def test_direct_soft_stop_of_child_ends_run_cleanly(self):
        runner = self.start('fe-be')
        self.wait_for(lambda: self.marker().exists(), runner)
        pids = [int((self.work / ('run.pid-' + side)).read_text()) for side in ('fe', 'be')]
        os.kill(pids[0], signal.SIGUSR1)
        output, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, 0, output + errors)
        self.assertFalse(self.marker().exists())
        for pid in pids:
            self.assert_gone(pid)
        self.assertTrue(any(event['name'] == 'be' and event['signal'] == signal.SIGUSR1
                            for event in self.events()))

    def test_runtime_failure_stops_sibling_and_fails_runner(self):
        runner = self.start('fe-be')
        self.wait_for(lambda: self.marker().exists(), runner)
        pids = [int((self.work / ('run.pid-' + side)).read_text()) for side in ('fe', 'be')]
        (self.work / 'fail-be').touch()
        _, errors = runner.communicate(timeout=3)
        self.assertNotEqual(runner.returncode, 0)
        self.assertIn('42', errors)
        self.assertFalse(self.marker().exists())
        for pid in pids:
            self.assert_gone(pid)
        self.assertTrue(any(event['name'] == 'fe' and event['signal'] == signal.SIGUSR1
                            for event in self.events()))

    def test_startup_failure_never_publishes_readiness(self):
        runner = self.start('fe-be', extra={'SCENARIO_FAIL_START': 'be'})
        _, errors = runner.communicate(timeout=3)
        self.assertNotEqual(runner.returncode, 0)
        self.assertIn('42', errors)
        self.assertIn('run.log-be', errors)
        self.assertNotIn('scenario cleanup', errors)
        self.assertFalse(self.marker().exists())
        self.assertFalse(list(self.work.glob('run.pid*')))
        for event in self.events():
            self.assert_gone(event['pid'])

    def test_readiness_requires_every_admin_cli_to_answer(self):
        runner = self.start('fe-be', extra={'SCENARIO_NO_REPLY': 'be'})
        # The frontend answers at once, so a marker published early shows here.
        published = False
        while (runner.poll() is None):
            published = published or self.marker().exists()
            time.sleep(0.005)
        _, errors = runner.communicate(timeout=3)
        self.assertFalse(published)
        self.assertNotEqual(runner.returncode, 0)
        self.assertIn('show version', errors)
        self.assertIn('be.sock', errors)
        self.assertFalse(self.marker().exists())
        for event in self.events():
            self.assert_gone(event['pid'])

    def test_missing_binary_is_actionable_and_clears_stale_readiness(self):
        self.marker().touch()
        runner = self.start(binary=self.work / 'missing-haproxy')
        _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_NOINPUT)
        self.assertIn('missing-haproxy', errors)
        self.assertIn('first argument', errors)
        self.assertFalse(self.marker().exists())
        self.assertEqual(self.events(), [])

    def test_lock_contention_does_not_touch_running_scenario(self):
        first = self.start(label='first')
        self.wait_for(lambda: self.marker('first').exists(), first)
        second = self.start(label='second')
        _, errors = second.communicate(timeout=3)
        self.assertEqual(second.returncode, os.EX_TEMPFAIL)
        self.assertIn('another scenario or benchmark', errors)
        self.assertFalse(self.marker('second').exists())
        self.assertTrue(self.marker('first').exists())
        self.assertIsNone(first.poll())
        self.finish(first)

    def test_lock_command_survives_nested_runner_exit(self):
        environment = dict(self.environment, OTEL_TEST_READY_FILE=str(self.marker('nested')))
        holder = self.launch([sys.executable, '-c', BOOTSTRAP, '--lock-command',
                              sys.executable, '-c', LOCK_HOLDER], environment)
        self.wait_for(lambda: self.marker('nested').exists(), holder)
        child = int((self.work / 'nested-runner.pid').read_text())
        os.kill(child, signal.SIGUSR1)
        self.wait_for(lambda: (self.work / 'between-runs').exists(), holder)
        self.assert_gone(child)
        contender = self.start(label='contender')
        _, errors = contender.communicate(timeout=3)
        self.assertEqual(contender.returncode, os.EX_TEMPFAIL, errors)
        (self.work / 'release-lock').touch()
        _, errors = holder.communicate(timeout=3)
        self.assertEqual(holder.returncode, 0, errors)
        successor = self.start(label='successor')
        self.wait_for(lambda: self.marker('successor').exists(), successor)
        self.finish(successor)

    def test_foreign_inherited_descriptor_is_rejected(self):
        lockdir = self.work / 'lock'
        lockdir.mkdir(mode=0o700)
        (lockdir / 'scenario.lock').touch(mode=0o600)
        foreign = self.work / 'foreign.lock'
        with foreign.open('w') as handle:
            foreign.chmod(0o600)
            runner = self.start(extra={'OTEL_TEST_LOCK_FD': str(handle.fileno())},
                                pass_fds=(handle.fileno(),))
            _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_CANTCREAT)
        self.assertIn('does not refer to', errors)
        self.assertEqual(self.events(), [])

    def test_nonprivate_lock_directory_is_rejected(self):
        lockdir = self.work / 'lock'
        lockdir.mkdir(mode=0o700)
        lockdir.chmod(0o755)
        runner = self.start()
        _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_CANTCREAT)
        self.assertIn('mode 0700', errors)
        self.assertEqual(self.events(), [])

    def test_empty_executable_argument_uses_default_haproxy(self):
        runner = self.start(binary='')
        self.wait_for(lambda: self.marker().exists(), runner)
        pid = int((self.work / 'run.pid').read_text())
        self.assertTrue(any(event['event'] == 'start' and event['pid'] == pid
                            for event in self.events()))
        self.finish(runner)
        self.assert_gone(pid)

    def test_soft_stop_timeout_kills_only_owned_child_and_fails(self):
        runner = self.start('fe-be', extra={'SCENARIO_IGNORE_USR1': 'fe'})
        self.wait_for(lambda: self.marker().exists(), runner)
        pids = [int((self.work / ('run.pid-' + side)).read_text()) for side in ('fe', 'be')]
        runner.send_signal(signal.SIGUSR1)
        _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_UNAVAILABLE)
        self.assertIn('after USR1', errors)
        self.assertIn('killed its owned PID', errors)
        self.assertFalse(self.marker().exists())
        for pid in pids:
            self.assert_gone(pid)
        self.assertTrue(any(event['name'] == 'fe' and event['signal'] == signal.SIGUSR1
                            for event in self.events()))

    def test_cleanup_failure_preserves_primary_readiness_error(self):
        runner = self.start('fe-be', extra={'SCENARIO_NO_REPLY': 'be',
                                           'SCENARIO_IGNORE_USR1': 'fe'})
        _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_UNAVAILABLE)
        self.assertIn('scenario cleanup:', errors)
        self.assertIn('after USR1', errors)
        self.assertIn('show version', errors.splitlines()[-1])
        self.assertFalse(self.marker().exists())
        for event in self.events():
            self.assert_gone(event['pid'])

    def test_build_probe_timeout_reports_actionable_failure(self):
        runner = self.start('class', extra={'SCENARIO_HANG_PROBE': '1'})
        _, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, os.EX_UNAVAILABLE)
        self.assertIn('-vv did not exit within', errors)
        self.assertIn('runtime libraries', errors)
        self.assertFalse(self.marker().exists())
        self.assertEqual(self.events(), [])

    def test_stop_before_soft_stop_handler_is_a_clean_exit(self):
        runner = self.start('fe-be', extra={'SCENARIO_SLOW_START': 'fe'})
        self.wait_for(lambda: any(event['name'] == 'fe' for event in self.events()), runner)
        runner.send_signal(signal.SIGINT)
        output, errors = runner.communicate(timeout=3)
        self.assertEqual(runner.returncode, 0, errors)
        self.assertEqual(output + errors, '')
        self.assertFalse(list(self.work.glob('run.pid*')))
        for event in self.events():
            self.assert_gone(event['pid'])

    def test_trace_specification_and_log_file_reach_haproxy(self):
        for arguments, expected in (((), 'otel:state:clean'), (('otel:user:clean',), 'otel:user:clean')):
            with self.subTest(arguments=arguments):
                label = 'trace%d' % len(arguments)
                runner = self.start('trace', label, arguments=arguments)
                self.wait_for(lambda: self.marker(label).exists(), runner)
                pid = int((self.work / (label + '.pid')).read_text())
                argv = [event['argv'] for event in self.events() if event['pid'] == pid][0]
                self.assertEqual(argv[argv.index('-dt') + 1], expected)
                self.assertIn('-dt ' + expected, (self.work / (label + '.log')).read_text())
                self.finish(runner)


if (__name__ == '__main__'):
    unittest.main()
