#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check the OTel filter against the filter instance API of HAProxy 3.5 and
# later: declaration in every section, the state directives, the filter orders,
# defaults inheritance, mode mixing and the admin CLI that reports them.
#

import argparse
import collections
import contextlib
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import runner_common


OTEL_CFG = '"${OTEL_API_DIR}/otel.cfg"'
SIDES = ('global', 'request', 'response')
BIND_1 = 'bind "unix@${OTEL_API_RUN}/fe-1.sock"'
BIND_2 = 'bind "unix@${OTEL_API_RUN}/fe-2.sock"'
TIMEOUTS = [
    '    timeout connect 1s',
    '    timeout client  1s',
    '    timeout server  1s',
]

# The proxy that ends up holding the instances of each declaration site.
SITE_PROXY = {
    'frontend': 'px',
    'backend': 'px-be',
    'listen': 'px',
    'defaults-fe': 'px-fe',
    'defaults-be': 'px-be',
}

# An accepted case is started for real, so the header carries what the fixture
# carries: the admin socket and a root that still holds the exporter files.
HEADER = '''\
global
    # The exporter and OTel configuration must stay readable at runtime.
    chroot /
    nbthread 1
    stats socket "${OTEL_API_RUN}/cli.sock" level admin

defaults plain
    mode http
    timeout connect 1s
    timeout client  1s
    timeout server  1s
'''

Case = collections.namedtuple('Case', 'name body orders states')


class CaseFailure(RuntimeError):
    pass


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, '%s: error: %s\n' % (self.prog, message))


def indented(lines):
    return ['    ' + line for line in lines]


def declaration(instance_id, enabled):
    return 'filter-config otel id %s%s config %s api-scope' % (
        instance_id, ' enabled' if enabled else '', OTEL_CFG)


def make_section(section, payload):
    if (section == 'frontend'):
        return (['frontend px', '    ' + BIND_1] +
                indented(payload) +
                ['    http-request return status 200'])
    if (section == 'backend'):
        return (['frontend px-fe', '    ' + BIND_1,
                 '    default_backend px-be', 'backend px-be'] +
                indented(payload) +
                ['    server server-1 127.0.0.1:18082'])
    if (section == 'listen'):
        return (['listen px', '    ' + BIND_1] +
                indented(payload) +
                ['    server server-1 127.0.0.1:18082'])
    if (section == 'defaults-fe'):
        return (['defaults px-def', '    mode http'] + TIMEOUTS +
                indented(payload) +
                ['frontend px-fe from px-def', '    ' + BIND_1,
                 '    http-request return status 200'])
    if (section == 'defaults-be'):
        return (['defaults px-def', '    mode http'] + TIMEOUTS +
                indented(payload) +
                ['backend px-be from px-def',
                 '    server server-1 127.0.0.1:18082',
                 'frontend px-fe from plain', '    ' + BIND_1,
                 '    default_backend px-be'])
    raise ValueError('unknown section %s' % section)


def state_payload(state):
    if (state == 'enabled'):
        return [declaration('g', True)]
    if (state == 'disabled'):
        return [declaration('g', False)]
    if (state == 'disable-id'):
        return [declaration('g', True), 'filter-disable otel/g']
    if (state == 'enable-id'):
        return [declaration('g', False), 'filter-enable otel/g']
    if (state == 'disable-class'):
        return [declaration('g', True), 'filter-disable otel']
    if (state == 'enable-class'):
        return [declaration('g', False), 'filter-enable otel']
    raise ValueError('unknown state %s' % state)


def state_expected(state, section):
    retval = 'enabled' if (state in ('enabled', 'enable-id', 'enable-class')) else 'disabled'
    if (section.startswith('defaults')):
        retval += ', inherited'
    return retval


def order_payload(side, position, target):
    lines = [declaration('o-a', True), declaration('o-b', True),
             declaration('o-c', True), 'filter-config trace id o-t enabled']
    entity = 'trace' if (target == 'class') else 'otel/o-a'
    lines.append('filter-sequence %s otel/o-c:%s(%s)' % (side, position, entity))
    return lines


def on_sides(proxy, order, moved=None):
    retval = {}
    for side in SIDES:
        retval[(proxy, side)] = order
    if (moved is not None):
        for (side, value) in moved.items():
            retval[(proxy, side)] = value
    return retval


def order_expected(proxy, side, position, target):
    (a, b, c, t) = ('otel/o-a', 'otel/o-b', 'otel/o-c', 'trace/o-t')
    # The trace class stands before the otel class, so "after the trace
    # class" and "before the first otel instance" name the same place.
    if ((target == 'class') and (position == 'before')):
        moved = [c, t, a, b]
    elif ((target == 'instance') and (position == 'after')):
        moved = [t, a, c, b]
    else:
        moved = [t, c, a, b]
    return on_sides(proxy, [t, a, b, c], {side: moved})


def check_config(haproxy, testdir, env, casedir, name, body):
    path = casedir / (name + '.cfg')
    path.write_text(HEADER + '\n' + body + '\n')
    try:
        proc = subprocess.run([str(haproxy), '-c', '-f', str(path)],
                              cwd=str(testdir), env=env, capture_output=True, text=True,
                              timeout=10)
    except subprocess.TimeoutExpired as error:
        output = b''.join(part.encode() if isinstance(part, str) else part
                          for part in (error.stdout, error.stderr) if part).decode(errors='replace')
        (casedir / (name + '.log')).write_text(output)
        raise CaseFailure('%s: configuration check timed out after 10 seconds; see %s' %
                          (name, casedir / (name + '.log'))) from error
    output = proc.stdout + proc.stderr
    (casedir / (name + '.log')).write_text(output)
    if (proc.returncode < 0):
        raise CaseFailure('%s: HAProxy terminated by signal %s' % (name, -proc.returncode))
    return (proc.returncode, output)


def run_reject(haproxy, testdir, env, casedir, name, body, match):
    (retval, output) = check_config(haproxy, testdir, env, casedir, name, body)
    if (retval == 0):
        raise CaseFailure('%s: rejected configuration was accepted' % name)
    if (match not in output):
        raise CaseFailure('%s: alert %r is missing' % (name, match))


def probe_version(haproxy):
    try:
        proc = subprocess.run([str(haproxy), '-v'], capture_output=True, text=True, timeout=3)
    except subprocess.TimeoutExpired as error:
        raise CaseFailure('%s: version probe timed out after 3 seconds' % haproxy) from error
    match = re.search(r'^HAProxy version (\d+)\.(\d+)', proc.stdout, re.MULTILINE)
    if ((proc.returncode != 0) or (match is None)):
        print('%s: cannot read HAProxy version' % haproxy, file=sys.stderr)
        return False
    if (tuple(map(int, match.groups())) < (3, 5)):
        print('%s: HAProxy 3.5 or newer is required for the filter instance API' % haproxy, file=sys.stderr)
        return False
    return True


def probe_classes(haproxy, testdir, env, casedir):
    # Class registration may happen too late for 'haproxy -vv' to list it.
    body = '\n'.join(make_section('frontend', [
        declaration('probe-otel', True), 'filter-config trace id probe-trace enabled']))
    (retval, output) = check_config(haproxy, testdir, env, casedir, 'filter-classes', body)
    if (retval == 0):
        return True
    if ("unknown keyword 'filter-config'" in output):
        print('%s: the executable carries no filter instance API' % haproxy, file=sys.stderr)
        return False
    for name in ('otel', 'trace'):
        if ("'filter-config' : unknown filter class '%s'" % name in output):
            print('%s: the executable carries no %s filter class' % (haproxy, name), file=sys.stderr)
            return False
    raise CaseFailure('filter class registration: configuration check failed')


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


def list_line(reply, side):
    for line in reply.splitlines():
        if (line.startswith(side + ':')):
            text = line.split(':', 1)[1].strip()
            if (text == '<none>'):
                return []
            return [entry.strip() for entry in text.split('>')]
    raise CaseFailure('no %s order line in the reply: %s' % (side, reply.strip()))


def field(reply, name):
    for line in reply.splitlines():
        if (line.startswith(name + ':')):
            return line.split(':', 1)[1].strip()
    raise CaseFailure('no %s line in the reply: %s' % (name, reply.strip()))


def expect(actual, expected, label):
    if (actual != expected):
        raise CaseFailure('%s: expected %r, got %r' % (label, expected, actual))


def stop(proc):
    if (proc.poll() is None):
        proc.send_signal(signal.SIGUSR1)
    try:
        retval = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise CaseFailure('HAProxy did not stop after USR1')
    if (retval != 0):
        raise CaseFailure('HAProxy exited with status %s' % retval)


def clear_sockets(rundir):
    for path in rundir.glob('*.sock*'):
        path.unlink()


@contextlib.contextmanager
def running(haproxy, testdir, env, rundir, config, log):
    # A socket left by an earlier instance would pass for a ready CLI.
    clear_sockets(rundir)
    proc = subprocess.Popen([str(haproxy), '-db', '-f', str(config)],
                            cwd=str(testdir), env=env, stdout=log, stderr=log)
    try:
        yield proc
    except BaseException:
        if (proc.poll() is None):
            try:
                stop(proc)
            except (OSError, CaseFailure) as error:
                print('cleanup failed: %s' % error, file=sys.stderr)
        raise
    else:
        stop(proc)


def wait_cli(proc, sockpath, transcript):
    runner_common.wait_cli(proc, sockpath, lambda: cli(sockpath, 'show version', transcript), 10, 0.02, CaseFailure)


def run_accept(haproxy, testdir, env, casedir, rundir, case):
    path = casedir / (case.name + '.cfg')
    path.write_text(HEADER + '\n' + case.body + '\n')
    logpath = casedir / (case.name + '.log')
    sockpath = rundir / 'cli.sock'
    try:
        with logpath.open('w') as log, (casedir / (case.name + '.cli')).open('w') as transcript:
            with running(haproxy, testdir, env, rundir, path, log) as proc:
                wait_cli(proc, sockpath, transcript)
                # Read now: the soft stop adds warnings of its own later.
                startup = logpath.read_text()
                if (('[ALERT]' in startup) or ('[WARNING]' in startup)):
                    raise CaseFailure('accepted configuration printed an alert or a warning')
                for ((proxy, side), expected) in case.orders.items():
                    reply = cli(sockpath, 'show filter instances %s %s' % (proxy, side), transcript)
                    expect(list_line(reply, side), expected, '%s %s instance order' % (proxy, side))
                for ((proxy, instance), expected) in case.states.items():
                    reply = cli(sockpath, 'show filter instance %s %s' % (proxy, instance), transcript)
                    expect(field(reply, 'state'), expected, '%s state' % instance)
    except InterruptedError:
        raise
    except (OSError, CaseFailure) as error:
        raise CaseFailure('%s: %s' % (case.name, error))


def run_runtime(haproxy, testdir, logdir, rundir, env):
    sockpath = rundir / 'cli.sock'
    logpath = logdir / 'haproxy.log'
    transcript_path = logdir / 'cli.log'
    with logpath.open('w') as log, transcript_path.open('w') as transcript:
        with running(haproxy, testdir, env, rundir, testdir / 'api/haproxy.cfg', log) as proc:
            wait_cli(proc, sockpath, transcript)

            for side in ('global', 'request', 'response'):
                order = list_line(cli(sockpath, 'show filter classes ' + side, transcript), side)
                for name in ('trace', 'otel'):
                    if (name not in order):
                        raise CaseFailure('the %s class order does not name %s: %s' % (side, name, order))
                if (order.index('otel') != order.index('trace') + 1):
                    raise CaseFailure('otel is not right after trace in the %s order: %s' % (side, order))

            orders = {
                ('api-inherited', 'global'): ['otel/api-inh-on', 'otel/api-inh-off'],
                ('api-inherited', 'request'): ['otel/api-inh-on', 'otel/api-inh-off'],
                ('api-inherited', 'response'): ['otel/api-inh-on', 'otel/api-inh-off'],
                ('api-override', 'global'): ['otel/api-ov-on'],
                ('api-override', 'request'): ['otel/api-ov-on'],
                ('api-override', 'response'): ['otel/api-ov-on'],
                ('api-ordered', 'global'): ['trace/api-ord-t', 'otel/api-ord-b',
                                            'otel/api-ord-c', 'otel/api-ord-a'],
                ('api-ordered', 'request'): ['trace/api-ord-t', 'otel/api-ord-c',
                                             'otel/api-ord-a', 'otel/api-ord-b'],
                ('api-ordered', 'response'): ['trace/api-ord-t', 'otel/api-ord-a',
                                              'otel/api-ord-c', 'otel/api-ord-b'],
                ('api-mixed', 'global'): ['trace/api-mix-t', 'otel/api-mix'],
                ('api-mixed', 'request'): ['otel/api-mix', 'trace/api-mix-t'],
                ('api-mixed', 'response'): ['trace/api-mix-t', 'otel/api-mix'],
                ('api-toggle', 'global'): ['otel/api-tg-early', 'otel/api-tg-on', 'otel/api-tg-off'],
                ('api-toggle', 'request'): ['otel/api-tg-early', 'otel/api-tg-on', 'otel/api-tg-off'],
                ('api-toggle', 'response'): ['otel/api-tg-early', 'otel/api-tg-on', 'otel/api-tg-off'],
                ('api-toggle-class', 'global'): ['otel/api-tc-id-last', 'otel/api-tc-class-last',
                                                 'otel/api-tc-plain'],
                ('api-toggle-class', 'request'): ['otel/api-tc-id-last', 'otel/api-tc-class-last',
                                                  'otel/api-tc-plain'],
                ('api-toggle-class', 'response'): ['otel/api-tc-id-last', 'otel/api-tc-class-last',
                                                   'otel/api-tc-plain'],
                ('api-single', 'global'): ['otel/api-only'],
                ('api-single', 'request'): ['otel/api-only'],
                ('api-single', 'response'): ['otel/api-only'],
            }
            for ((proxy, side), expected) in orders.items():
                reply = cli(sockpath, 'show filter instances %s %s' % (proxy, side), transcript)
                expect(list_line(reply, side), expected, '%s %s instance order' % (proxy, side))

            for side in ('global', 'request', 'response'):
                reply = cli(sockpath, 'show filter instances api-legacy ' + side, transcript)
                expect(list_line(reply, side), [], 'legacy proxy %s instance list' % side)

            states = {
                'api-inh-on': 'enabled, inherited',
                'api-inh-off': 'disabled, inherited',
                'api-ov-on': 'enabled',
                'api-tg-early': 'enabled',
                'api-tg-on': 'enabled',
                'api-tg-off': 'disabled',
                'api-tc-id-last': 'enabled',
                'api-tc-class-last': 'disabled',
                'api-tc-plain': 'disabled',
                'api-only': 'enabled',
            }
            for (instance_id, expected) in states.items():
                proxy = 'api-toggle' if (instance_id.startswith('api-tg-')) else 'api-inherited'
                if (instance_id == 'api-ov-on'):
                    proxy = 'api-override'
                elif (instance_id.startswith('api-tc-')):
                    proxy = 'api-toggle-class'
                elif (instance_id == 'api-only'):
                    proxy = 'api-single'
                reply = cli(sockpath, 'show filter instance %s otel/%s' % (proxy, instance_id), transcript)
                expect(field(reply, 'state'), expected, '%s state' % instance_id)
                if ('api-scope' not in field(reply, 'args')):
                    raise CaseFailure('%s does not report its api-scope argument' % instance_id)
                if ('api/haproxy.cfg:' not in field(reply, 'defined at')):
                    raise CaseFailure('%s does not report its declaration site' % instance_id)

            reply = cli(sockpath, 'show filter instance api-single otel', transcript)
            expect(field(reply, 'id'), 'api-only', 'class-only instance lookup')

            expect(cli(sockpath, 'show filter instance api-single otel/nope', transcript).strip(),
                   'unknown instance', 'unknown instance lookup')
            expect(cli(sockpath, 'show filter instance api-single nope/only', transcript).strip(),
                   'unknown filter class', 'unknown class lookup')
            expect(cli(sockpath, 'show filter instance nosuch otel/only', transcript).strip(),
                   'unknown proxy', 'unknown proxy lookup')


def interrupted(signum, frame):
    raise InterruptedError('interrupted by signal %s' % signum)


def run(haproxy, testdir, rundir):
    logroot = testdir / '_logs'
    logroot.mkdir(exist_ok=True)
    logdir = Path(tempfile.mkdtemp(prefix='_log-run-api-%d-' % time.time(), dir=logroot))
    casedir = logdir / 'cases'
    casedir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ, OTEL_API_DIR=str(testdir / 'api'), OTEL_API_RUN=str(rundir))

    sections = ('frontend', 'backend', 'listen', 'defaults-fe', 'defaults-be')
    failures = {}

    try:
        if not probe_classes(haproxy, testdir, env, casedir):
            return os.EX_UNAVAILABLE
        print('PASS filter class registration')

        before = len(failures)
        for section in sections:
            for state in ('enabled', 'disabled', 'disable-id', 'enable-id',
                          'disable-class', 'enable-class'):
                name = 'decl-%s-%s' % (section, state)
                body = '\n'.join(make_section(section, state_payload(state)))
                proxy = SITE_PROXY[section]
                case = Case(name, body, on_sides(proxy, ['otel/g']),
                            {(proxy, 'otel/g'): state_expected(state, section)})
                try:
                    run_accept(haproxy, testdir, env, casedir, rundir, case)
                except CaseFailure as error:
                    failures[name] = str(error)
        if (len(failures) == before):
            print('PASS declaration and state cases: %d' % (len(sections) * 6))

        before = len(failures)
        for section in sections:
            for side in SIDES:
                for position in ('before', 'after'):
                    for target in ('class', 'instance'):
                        name = 'order-%s-%s-%s-%s' % (section, side, position, target)
                        body = '\n'.join(make_section(section,
                                                      order_payload(side, position, target)))
                        case = Case(name, body,
                                    order_expected(SITE_PROXY[section], side, position, target), {})
                        try:
                            run_accept(haproxy, testdir, env, casedir, rundir, case)
                        except CaseFailure as error:
                            failures[name] = str(error)
        if (len(failures) == before):
            print('PASS sequence cases: %d' % (len(sections) * 12))

        extras = [
            Case('seq-self-class',
                 '\n'.join(make_section('frontend', [
                     declaration('o-a', True), declaration('o-b', True),
                     'filter-sequence request otel/o-b:before(otel)'])),
                 on_sides('px', ['otel/o-a', 'otel/o-b'], {'request': ['otel/o-b', 'otel/o-a']}),
                 {}),
            Case('seq-missing-instance',
                 '\n'.join(make_section('frontend', [
                     declaration('o-a', True),
                     'filter-sequence request otel/nope:before(trace)'])),
                 on_sides('px', ['otel/o-a']),
                 {}),
            Case('seq-multiple',
                 '\n'.join(make_section('frontend', [
                     declaration('o-a', True), declaration('o-b', True),
                     declaration('o-c', True),
                     'filter-sequence request otel/o-c:before(otel/o-a) otel/o-b:after(otel/o-c)'])),
                 on_sides('px', ['otel/o-a', 'otel/o-b', 'otel/o-c'],
                          {'request': ['otel/o-c', 'otel/o-b', 'otel/o-a']}),
                 {}),
            Case('seq-defaults',
                 '\n'.join(make_section('defaults-fe', [
                     declaration('o-a', True), declaration('o-b', True),
                     'filter-sequence request otel/o-b:before(otel/o-a)'])),
                 on_sides('px-fe', ['otel/o-a', 'otel/o-b'], {'request': ['otel/o-b', 'otel/o-a']}),
                 {('px-fe', 'otel/o-a'): 'enabled, inherited',
                  ('px-fe', 'otel/o-b'): 'enabled, inherited'}),
            Case('enable-before-declaration',
                 '\n'.join(make_section('frontend', [
                     'filter-enable otel/g', declaration('g', False)])),
                 on_sides('px', ['otel/g']),
                 {('px', 'otel/g'): 'enabled'}),
            Case('legacy-other-proxy',
                 ('frontend legacy\n'
                  '    ' + BIND_1 + '\n'
                  '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                  '    http-request return status 200\n'
                  'frontend modern\n'
                  '    ' + BIND_2 + '\n'
                  '    ' + declaration('new', True) + '\n'
                  '    http-request return status 200'),
                 {**on_sides('legacy', []), **on_sides('modern', ['otel/new'])},
                 {('modern', 'otel/new'): 'enabled'}),
            Case('override-one',
                 ('defaults d\n'
                  '    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                  '    ' + declaration('x', True) + '\n'
                  'frontend fe from d\n'
                  '    ' + BIND_1 + '\n'
                  '    ' + declaration('x', True) + '\n'
                  '    http-request return status 200'),
                 on_sides('fe', ['otel/x']),
                 {('fe', 'otel/x'): 'enabled'}),
            Case('inherit-two',
                 ('defaults d\n'
                  '    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                  '    ' + declaration('x', True) + '\n'
                  'frontend a from d\n'
                  '    ' + BIND_1 + '\n'
                  '    http-request return status 200\n'
                  'frontend b from d\n'
                  '    ' + BIND_2 + '\n'
                  '    http-request return status 200'),
                 {**on_sides('a', ['otel/x']), **on_sides('b', ['otel/x'])},
                 {('a', 'otel/x'): 'enabled, inherited',
                  ('b', 'otel/x'): 'enabled, inherited'}),
        ]
        before = len(failures)
        for case in extras:
            try:
                run_accept(haproxy, testdir, env, casedir, rundir, case)
            except CaseFailure as error:
                failures[case.name] = str(error)
        if (len(failures) == before):
            print('PASS extra accepted cases: %d' % len(extras))

        rejects = {
            'anon-defaults': ('defaults\n    ' + declaration('x', True) + '\n'
                              'frontend fe\n    bind 127.0.0.1:18081\n'
                              '    http-request return status 200',
                              "'filter-config' not allowed in anonymous 'defaults' section"),
            'listen-inherit': ('defaults d\n    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                               '    ' + declaration('x', True) + '\n'
                               'listen li from d\n    bind 127.0.0.1:18081',
                               'a listen section cannot inherit from a defaults section defining filter directives'),
            'defaults-inherit': ('defaults d\n    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                                 '    ' + declaration('x', True) + '\n'
                                 'defaults d2 from d\n'
                                 'frontend fe from d2\n    bind 127.0.0.1:18081\n'
                                 '    http-request return status 200',
                                 'a defaults section cannot inherit from a defaults section defining filter directives'),
            'fe-be-mix': ('defaults d\n    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                          '    ' + declaration('x', True) + '\n'
                          'frontend fe from d\n    bind 127.0.0.1:18081\n'
                          '    http-request return status 200\n'
                          'backend be from d\n    server s 127.0.0.1:18082',
                          'frontends and backends cannot inherit from the same defaults section'),
            'mix-same': ('frontend fe\n    bind 127.0.0.1:18081\n'
                        '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                        '    ' + declaration('new', True) + '\n'
                        '    http-request return status 200',
                        "'filter' and 'filter-*' directives cannot be used together"),
            'mix-inherited': ('defaults d\n    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                              '    ' + declaration('x', True) + '\n'
                              'frontend fe from d\n    bind 127.0.0.1:18081\n'
                              '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                              '    http-request return status 200',
                              "'filter' and 'filter-*' directives cannot be used together"),
            'mix-same-backend': ('frontend fe\n    bind 127.0.0.1:18081\n'
                                 '    default_backend be\n'
                                 'backend be\n    server s 127.0.0.1:18082\n'
                                 '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                                 '    ' + declaration('new', True),
                                 "'filter' and 'filter-*' directives cannot be used together"),
            'mix-reversed': ('frontend fe\n    bind 127.0.0.1:18081\n'
                             '    ' + declaration('new', True) + '\n'
                             '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                             '    http-request return status 200',
                             "'filter' and 'filter-*' directives cannot be used together"),
            'mix-enable': ('frontend fe\n    bind 127.0.0.1:18081\n'
                           '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                           '    filter-enable otel\n'
                           '    http-request return status 200',
                           "'filter' and 'filter-*' directives cannot be used together"),
            'mix-disable': ('frontend fe\n    bind 127.0.0.1:18081\n'
                            '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                            '    filter-disable otel\n'
                            '    http-request return status 200',
                            "'filter' and 'filter-*' directives cannot be used together"),
            'mix-sequence': ('frontend fe\n    bind 127.0.0.1:18081\n'
                             '    filter opentelemetry id old config ' + OTEL_CFG + ' api-scope\n'
                             '    filter-sequence request otel/old:before(trace)\n'
                             '    http-request return status 200',
                             "'filter' and 'filter-*' directives cannot be used together"),
            'no-id': ('frontend fe\n    bind 127.0.0.1:18081\n'
                      '    filter-config otel enabled config ' + OTEL_CFG + ' api-scope\n'
                      '    http-request return status 200',
                      'missing filter instance id'),
            'enabled-before-id': ('frontend fe\n    bind 127.0.0.1:18081\n'
                                  '    filter-config otel enabled id g config ' + OTEL_CFG + ' api-scope\n'
                                  '    http-request return status 200',
                                  'missing filter instance id'),
            'bad-id': ('frontend fe\n    bind 127.0.0.1:18081\n'
                       '    filter-config otel id bad/name enabled config ' + OTEL_CFG + ' api-scope\n'
                       '    http-request return status 200',
                       "invalid character '/' in filter instance id"),
            'dup-same-proxy': ('frontend fe\n    bind 127.0.0.1:18081\n'
                               '    ' + declaration('x', True) + '\n'
                               '    ' + declaration('x', True) + '\n'
                               '    http-request return status 200',
                               'duplicate filter instance, already declared'),
            'dup-proxies': ('frontend a\n    bind 127.0.0.1:18081\n'
                            '    ' + declaration('x', True) + '\n'
                            '    http-request return status 200\n'
                            'frontend b\n    bind 127.0.0.1:18082\n'
                            '    ' + declaration('x', True) + '\n'
                            '    http-request return status 200',
                            'duplicated filter ID'),
            'override-partial': ('defaults d\n    mode http\n' + '\n'.join(TIMEOUTS) + '\n'
                                 '    ' + declaration('x', True) + '\n'
                                 'frontend a from d\n    bind 127.0.0.1:18081\n'
                                 '    ' + declaration('x', True) + '\n'
                                 '    http-request return status 200\n'
                                 'frontend b from d\n    bind 127.0.0.1:18082\n'
                                 '    http-request return status 200',
                                 'duplicated filter ID'),
            'seq-loop': ('\n'.join(make_section('frontend', [
                declaration('x', True), declaration('y', True),
                'filter-sequence request otel/x:before(otel/y) otel/y:before(otel/x)'])),
                'a loop is detected around instance'),
            'seq-bad-side': ('\n'.join(make_section('frontend', [
                declaration('x', True),
                'filter-sequence both otel/x:before(trace)'])),
                "'global', 'request' or 'response' expected"),
            'seq-unknown-class': ('\n'.join(make_section('frontend', [
                declaration('x', True),
                'filter-sequence request otel/x:before(nope)'])),
                "unknown filter class 'nope'"),
            'seq-empty': ('\n'.join(make_section('frontend', [
                declaration('x', True), 'filter-sequence request'])),
                'missing sequence'),
            'seq-bad-pos': ('\n'.join(make_section('frontend', [
                declaration('x', True),
                'filter-sequence request otel/x:inside(trace)'])),
                "invalid sequence 'otel/x:inside(trace)'"),
            'enable-missing-id': ('\n'.join(make_section('frontend', [
                declaration('x', True), 'filter-enable otel/nope'])),
                "no instance of filter class 'otel' with id 'nope'"),
            'enable-unknown-class': ('\n'.join(make_section('frontend', [
                declaration('x', True), 'filter-enable nope'])),
                "'filter-enable' : unknown filter class 'nope'"),
            'disable-unknown-class': ('\n'.join(make_section('frontend', [
                declaration('x', True), 'filter-disable nope'])),
                "'filter-disable' : unknown filter class 'nope'"),
            'seq-missing-ref': ('\n'.join(make_section('frontend', [
                declaration('x', True),
                'filter-sequence request otel/x:before(otel/nope)'])),
                "'filter-sequence' : no instance of filter class 'otel' with id 'nope'"),
            'seq-no-id': ('\n'.join(make_section('frontend', [
                declaration('x', True), declaration('y', True),
                'filter-config trace id t enabled',
                'filter-sequence request otel:before(trace)'])),
                "several instances of filter class 'otel', an id is required"),
            'seq-no-side': ('\n'.join(make_section('frontend', [
                declaration('x', True),
                'filter-sequence request otel/x:before(cache-store)'])),
                "filter class 'cache-store' has no request side"),
            'disable-missing-id': ('\n'.join(make_section('frontend', [
                declaration('x', True), 'filter-disable otel/nope'])),
                "'filter-disable' : no instance of filter class 'otel' with id 'nope'"),
            'enable-no-instance': ('\n'.join(make_section('frontend', [
                'filter-enable otel'])),
                "'filter-enable' : no instance of filter class 'otel' (from"),
            'config-unknown-class': ('frontend fe\n    bind 127.0.0.1:18081\n'
                                     '    filter-config nope id x enabled\n'
                                     '    http-request return status 200',
                                     "'filter-config' : unknown filter class 'nope'"),
        }
        before = len(failures)
        for (name, (body, match)) in rejects.items():
            try:
                run_reject(haproxy, testdir, env, casedir, name, body, match)
            except CaseFailure as error:
                failures[name] = str(error)
        if (len(failures) == before):
            print('PASS rejection cases: %d' % len(rejects))

        if failures:
            raise CaseFailure('%d configuration cases failed' % len(failures))

        run_runtime(haproxy, testdir, logdir, rundir, env)
        print('PASS filter class order')
        print('PASS filter instance order')
        print('PASS filter instance state and lookup')
    except (OSError, CaseFailure, InterruptedError) as error:
        print('FAIL %s' % error, file=sys.stderr)
        for (name, message) in failures.items():
            print('FAIL %s' % message, file=sys.stderr)
        return os.EX_SOFTWARE
    finally:
        clear_sockets(rundir)
        print('Logs: %s' % logdir)
    return 0


def locked_rundir():
    return runner_common.locked_rundir(Path(tempfile.gettempdir()) / ('haproxy-otel-api-%d' % os.geteuid()))


def main():
    testdir = Path(__file__).resolve().parent
    parser = UsageParser(description='Check the OTel filter instance API and its CLI.')
    parser.add_argument('haproxy', type=Path, nargs='?', default=testdir / '../../haproxy/haproxy',
                        help='HAProxy 3.5 or newer with the OTel filter class '
                             '(default: ../../haproxy/haproxy, relative to this script)')
    args = parser.parse_args()
    haproxy = args.haproxy.resolve()
    if not haproxy.is_file():
        print('%s: executable not found' % haproxy, file=sys.stderr)
        return os.EX_NOINPUT
    if not os.access(haproxy, os.X_OK):
        print('%s: file is not executable' % haproxy, file=sys.stderr)
        return os.EX_UNAVAILABLE

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        if not probe_version(haproxy):
            return os.EX_UNAVAILABLE
        with locked_rundir() as rundir:
            return run(haproxy, testdir, rundir)
    except (OSError, CaseFailure, runner_common.LockError) as error:
        print('FAIL %s' % error, file=sys.stderr)
        return os.EX_SOFTWARE


if (__name__ == '__main__'):
    sys.exit(main())
