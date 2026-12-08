#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Own the foreground processes used by the manual scenarios and benchmark.
#

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import time

import runner_common


TESTDIR = Path(__file__).resolve().parent
DEFAULT_HAPROXY = TESTDIR / '../../haproxy/haproxy'
LOCKDIR = Path('/tmp/haproxy-otel-scenarios-%s' % os.getuid())
SCENARIOS = ('sa', 'cmp', 'ctx', 'fe-be', 'full', 'tcp', 'updown',
             'optctx', 'empty', 'class', 'err', 'lua', 'trace')
SOCKETS = {'fe': Path('/tmp/haproxy-fe.sock'),
           'be': Path('/tmp/haproxy-be.sock')}
DEFAULT_SOCKET = Path('/tmp/haproxy.sock')
STARTUP_TIMEOUT = 10
STOP_TIMEOUT = 15
PROBE_TIMEOUT = 10
BUILDS = {'class': 'the OTel filter class', 'trace': 'the native trace subsystem'}
USAGE = '''\
usage: run-scenario.py <scenario> [<haproxy> [<pidfile> [<logfile> [<trace>]]]] [--config-dir DIRECTORY]
       run-scenario.py --lock-command <command> [<argument> ...]
       run-scenario.py -h | --help

Start the HAProxy instances of one manual scenario and soft-stop them on exit,
or run a command while holding the scenario lock.  The run-<scenario>.sh
scripts call it with their own scenario name.

  <scenario>      one of %s
  <haproxy>       HAProxy executable built with the OTel filter
  <pidfile>       PID file, defaults to haproxy.pid
  <logfile>       output log, defaults to a timestamped file under _logs/
  <trace>         trace specification of the trace scenario
  --config-dir DIRECTORY
                  load DIRECTORY/haproxy.cfg instead of the scenario config;
                  for fe-be, override only fe, leaving be/haproxy.cfg unchanged;
                  paths inside the files still resolve from the test directory
  --lock-command  run <command> with the scenario lock held
  -h, --help      show this help and exit
''' % ', '.join(SCENARIOS)


class RunnerError(Exception):
    def __init__(self, message, status=os.EX_UNAVAILABLE):
        super().__init__(message)
        self.status = status


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, '%s: error: %s\n' % (self.prog, message))


@contextmanager
def scenario_lock():
    lockpath = LOCKDIR / 'scenario.lock'
    try:
        with runner_common.private_directory(LOCKDIR) as dirfd:
            inherited = os.environ.get('OTEL_TEST_LOCK_FD')
            if (inherited is not None):
                try:
                    descriptor = int(inherited)
                    if (descriptor < 3):
                        raise ValueError()
                    os.fstat(descriptor)
                except (ValueError, OSError):
                    raise RunnerError('OTEL_TEST_LOCK_FD must name an open scenario lock descriptor', os.EX_CANTCREAT)
            else:
                descriptor = runner_common.open_lock(dirfd, lockpath.name)
            try:
                info = runner_common.check_lock(descriptor, lockpath)
                named = os.stat(lockpath.name, dir_fd=dirfd, follow_symlinks=False)
                if ((info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
                    raise RunnerError('OTEL_TEST_LOCK_FD does not refer to %s' % lockpath, os.EX_CANTCREAT)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RunnerError('another scenario or benchmark is running; '
                                      'stop it before reusing the fixed ports and '
                                      'admin sockets. Lock: %s' % lockpath, os.EX_TEMPFAIL)
                yield descriptor
            finally:
                os.close(descriptor)
    except runner_common.LockError as error:
        raise RunnerError(str(error), os.EX_CANTCREAT)


def run_locked_command(command):
    with scenario_lock() as descriptor:
        os.set_inheritable(descriptor, True)
        environment = dict(os.environ, OTEL_TEST_LOCK_FD=str(descriptor))
        os.execvpe(command[0], command, environment)


def remove_file(path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def cli_ready(path):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(0.2)
            conn.connect(str(path))
            conn.sendall(b'show version\n')
            conn.shutdown(socket.SHUT_WR)
            response = conn.recv(4096).strip()
            return (bool(response) and not response.startswith(b'Unknown command')
                    and not response.startswith(b'Permission denied'))
    except (OSError, socket.timeout):
        return False


class Instance:
    def __init__(self, name, process, pidfile, logfile):
        self.name = name
        self.process = process
        self.pidfile = pidfile
        self.logfile = logfile
        self.pid_written = False
        self.reported = False
        self.ready = False
        self.socket = SOCKETS.get(name, DEFAULT_SOCKET)


class ScenarioRunner:
    def __init__(self, args):
        self.args = args
        self.children = []
        self.stopping = False
        marker = os.environ.get('OTEL_TEST_READY_FILE')
        self.marker = Path(marker).absolute() if marker else None

    def request_stop(self, signum, frame):
        self.stopping = True

    def start(self, name, pidfile, logfile):
        config_dir = name
        if ((self.args.config_dir is not None) and ((self.args.scenario != 'fe-be') or (name == 'fe'))):
            config_dir = self.args.config_dir
        command = [str(self.args.haproxy), '-db', '-f', 'haproxy-common.cfg',
                   '-f', str(Path(config_dir) / 'haproxy.cfg'), '-p', str(pidfile)]
        if (name == 'trace'):
            command.extend(['-dt', self.args.trace])
        with logfile.open('w') as log:
            log.write('executing: %s\n' %
                      ' '.join(shlex.quote(part) for part in command))
            log.flush()
            process = subprocess.Popen(command, cwd=TESTDIR, stdout=log,
                                       stderr=log, start_new_session=True)
        child = Instance(name, process, pidfile, logfile)
        self.children.append(child)
        # HAProxy does not write -p files in foreground mode.
        pidfile.write_text('%s\n' % process.pid)
        child.pid_written = True

    def check_children(self, starting=False):
        for child in self.children:
            status = child.process.poll()
            if (status is None):
                continue
            # A clean exit after readiness is a soft stop sent to HAProxy by
            # hand, so it ends the run instead of failing it.
            if ((status == 0) and not starting):
                self.stopping = True
            else:
                child.reported = True
                raise RunnerError('%s: HAProxy exited with status %s%s; read %s' %
                                  (child.name, status,
                                   ' before readiness' if starting else '',
                                   child.logfile))

    def wait_ready(self):
        pending = list(self.children)
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while pending and not self.stopping:
            self.check_children(starting=True)
            for child in pending:
                child.ready = cli_ready(child.socket)
            pending = [child for child in pending if not child.ready]
            if (pending and time.monotonic() >= deadline):
                raise RunnerError('HAProxy admin CLI did not answer show version '
                                  'within %ss: %s; read %s' %
                                  (STARTUP_TIMEOUT,
                                   ', '.join(str(child.socket) for child in pending),
                                   ', '.join(str(child.logfile) for child in pending)))
            if pending:
                time.sleep(0.02)
        if not self.stopping:
            self.check_children(starting=True)
            if (self.marker is not None):
                self.marker.touch()
            print('Scenario ready. Press CTRL-C to soft-stop HAProxy.', flush=True)

    def stop(self):
        for child in self.children:
            if (child.process.poll() is None):
                child.process.send_signal(signal.SIGUSR1)
        failed = []
        deadline = time.monotonic() + STOP_TIMEOUT
        for child in self.children:
            try:
                status = child.process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.process.kill()
                child.process.wait()
                failed.append('%s did not stop within %ss after USR1; '
                              'killed its owned PID %s; read %s' %
                              (child.name, STOP_TIMEOUT, child.process.pid,
                               child.logfile))
            else:
                # The exit that ended the run is not a cleanup failure, and
                # neither is USR1 killing a child that had no handler yet.
                early = (status == -signal.SIGUSR1) and not child.ready
                if ((status != 0) and not child.reported and not early):
                    failed.append('%s exited with status %s; read %s' %
                                  (child.name, status, child.logfile))
        for child in self.children:
            if child.pid_written:
                try:
                    if (child.pidfile.read_text().strip() == str(child.process.pid)):
                        remove_file(child.pidfile)
                except FileNotFoundError:
                    pass
        if failed:
            raise RunnerError('; '.join(failed))

    def run(self):
        with scenario_lock():
            if (self.marker is not None):
                remove_file(self.marker)
            try:
                if (not self.args.haproxy.is_file() or
                        not os.access(self.args.haproxy, os.X_OK)):
                    raise RunnerError('%s: HAProxy executable is missing or not '
                                      'executable; build HAProxy with the OTel '
                                      'filter and pass its path as the first '
                                      'argument' % self.args.haproxy,
                                      os.EX_NOINPUT)
                if self.args.default_log:
                    (TESTDIR / '_logs').mkdir(exist_ok=True)
                self.check_build()
                names = ('be', 'fe') if self.args.scenario == 'fe-be' else (self.args.scenario,)
                for name in names:
                    if self.stopping:
                        break
                    suffix = '-' + name if self.args.scenario == 'fe-be' else ''
                    logfile = Path(str(self.args.logfile) + suffix)
                    if (suffix and self.args.default_log):
                        logfile = TESTDIR / '_logs' / ('_log-run-%s-%s' % (name, self.args.timestamp))
                    self.start(name, Path(str(self.args.pidfile) + suffix), logfile)
                self.wait_ready()
                while not self.stopping:
                    self.check_children()
                    time.sleep(0.05)
            finally:
                primary_error = sys.exc_info()[0] is not None
                try:
                    # Remove readiness before draining existing connections.
                    try:
                        if (self.marker is not None):
                            remove_file(self.marker)
                    finally:
                        self.stop()
                except (RunnerError, OSError) as error:
                    if not primary_error:
                        raise
                    print('scenario cleanup: %s' % error, file=sys.stderr)

    def check_build(self):
        if (self.args.scenario not in ('class', 'trace')):
            return
        try:
            result = subprocess.run([str(self.args.haproxy), '-vv'], cwd=TESTDIR,
                                    capture_output=True, text=True,
                                    start_new_session=True, timeout=PROBE_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RunnerError('%s -vv did not exit within %ss; check the '
                              'HAProxy executable and its runtime libraries' %
                              (self.args.haproxy, PROBE_TIMEOUT))
        output = result.stdout + result.stderr
        if (result.returncode != 0):
            raise RunnerError('cannot read the build options of %s: %s' %
                              (self.args.haproxy, output.strip()))
        # The list header is checked rather than the class itself: a tree that
        # registers its filter classes at the register stage does it too late
        # for 'haproxy -vv' to name the class, while the class works the same.
        if (self.args.scenario == 'class' and 'Available filter classes' not in output):
            raise RunnerError('%s carries no filter class, so it cannot run '
                              'class/haproxy.cfg' % self.args.haproxy)
        if (self.args.scenario == 'trace' and ' -TRACE ' in output):
            raise RunnerError('%s carries no native trace subsystem' % self.args.haproxy)


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        print(USAGE, end='', file=sys.stderr)
        return os.EX_USAGE
    if (arguments[0] in ('-h', '--help')):
        print(USAGE, end='')
        return os.EX_OK
    if (arguments[0] == '--lock-command'):
        parser = UsageParser(prog='run-scenario.py --lock-command')
        parser.add_argument('command', nargs=argparse.REMAINDER)
        args = parser.parse_args(arguments[1:])
        if not args.command:
            parser.error('a command and its arguments are required')
        try:
            run_locked_command(args.command)
        except RunnerError as error:
            print('%s: %s' % (parser.prog, error), file=sys.stderr)
            return error.status
        except OSError as error:
            print('%s: %s' % (parser.prog, error), file=sys.stderr)
            return os.EX_OSERR
    scenario = arguments.pop(0)
    if (scenario not in SCENARIOS):
        print('run-scenario.py: error: unknown scenario %r; invoke a run-<scenario>.sh runner' % scenario, file=sys.stderr)
        return os.EX_USAGE
    required = scenario in ('class', 'trace')
    parser = UsageParser(prog='run-%s.sh' % scenario,
                         description='Run a manual scenario, without traffic assertions.')
    parser.add_argument('haproxy', nargs=None if required else '?', default=str(DEFAULT_HAPROXY),
                        help='HAProxy executable built with %s%s' %
                             (BUILDS.get(scenario, 'the OTel filter'), '' if required else ', defaults to ../../haproxy/haproxy'))
    parser.add_argument('pidfile', nargs='?', default='haproxy.pid', help='PID file, defaults to haproxy.pid')
    parser.add_argument('logfile', nargs='?', default='', help='output log, defaults to a timestamped file under _logs/')
    parser.add_argument('--config-dir', metavar='DIRECTORY',
                        help='load DIRECTORY/haproxy.cfg, defaults to the scenario '
                             'directory; fe-be overrides only fe, not be; paths '
                             'inside the files resolve from the test directory')
    if (scenario == 'trace'):
        parser.add_argument('trace', nargs='?', default='otel:state:clean',
                            help='trace specification, defaults to otel:state:clean')
    if (required and not arguments):
        parser.print_help(sys.stderr)
        return os.EX_USAGE
    args = parser.parse_intermixed_args(arguments)
    args.scenario = scenario
    if (scenario in ('class', 'trace') and not args.haproxy):
        parser.error('the HAProxy executable path must not be empty')
    args.haproxy = Path(args.haproxy or DEFAULT_HAPROXY).absolute()
    args.pidfile = Path(args.pidfile or 'haproxy.pid').absolute()
    args.config_dir = Path(args.config_dir).absolute() if args.config_dir else None
    if (scenario == 'trace'):
        args.trace = args.trace or 'otel:state:clean'
    args.default_log = not args.logfile
    args.timestamp = int(time.time())
    if args.default_log:
        args.logfile = TESTDIR / '_logs' / ('_log-run-%s-%s' % (scenario, args.timestamp))
    else:
        args.logfile = Path(args.logfile).absolute()
    runner = ScenarioRunner(args)
    for signum in (signal.SIGUSR1, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        signal.signal(signum, runner.request_stop)
    try:
        runner.run()
    except RunnerError as error:
        print('%s: %s' % (parser.prog, error), file=sys.stderr)
        return error.status
    except OSError as error:
        print('%s: %s' % (parser.prog, error), file=sys.stderr)
        return os.EX_OSERR
    return os.EX_OK


if (__name__ == '__main__'):
    sys.exit(main())
