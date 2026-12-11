#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check provider limits in telemetry exported by a real HAProxy request.
#

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import runner_common


UTF8_VALUE = 'a\u00e9\u20acxyz'
PROVIDERS = ('unlimited', 'limited', 'zero_count', 'zero_length')


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, '%s: error: %s\n' % (self.prog, message))


def exchange(path, data):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(path))
        conn.sendall(data)
        parts = []
        while True:
            part = conn.recv(65536)
            if (part == b''):
                return b''.join(parts)
            parts.append(part)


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


def field(value, name, default=None):
    # OTLP JSON accepts both proto field names and lowerCamelCase names.
    if (name in value):
        return value[name]
    head, *tail = name.split('_')
    return value.get(head + ''.join(word.title() for word in tail), default)


def records(path, signal_name, scope_name, record_name):
    text = path.read_text(encoding='utf-8')
    decoder = json.JSONDecoder()
    offset = 0
    retval = []
    while (offset < len(text)):
        if text[offset].isspace():
            offset += 1
            continue
        document, offset = decoder.raw_decode(text, offset)
        for resource in field(document, signal_name, []):
            for scope in field(resource, scope_name, []):
                retval.extend(field(scope, record_name, []))
    return retval


def attributes(record):
    return {item['key']: field(item['value'], 'string_value') for item in record.get('attributes', [])}


def equal(actual, expected, label):
    if (actual != expected):
        raise RuntimeError('%s: got %r, expected %r' % (label, actual, expected))


def check_exports(logdir, provider):
    spans = records(logdir / 'traces.json', 'resource_spans', 'scope_spans', 'spans')
    equal(sorted(span['name'] for span in spans), ['payload', 'target'], 'exported spans')
    span = next(span for span in spans if (span['name'] == 'payload'))
    target = next(span for span in spans if (span['name'] == 'target'))
    logs = records(logdir / 'logs.json', 'resource_logs', 'scope_logs', 'log_records')
    equal(len(logs), 1, 'exported log records')
    log = logs[0]
    equal(field(log['body'], 'string_value'), 'limits', 'log body')
    equal(field(log, 'span_id'), field(span, 'span_id'), 'log span correlation')
    equal(field(log, 'trace_id'), field(span, 'trace_id'), 'log trace correlation')
    full = {'ascii': 'abcdefghij', 'utf8': UTF8_VALUE, 'overflow': 'drop'}
    if (provider == 'limited'):
        span_attrs = {'ascii': 'abcde', 'utf8': 'a\u00e9'}
        log_attrs = {'ascii': 'abcd', 'utf8': 'a\u00e9'}
        event_attrs = {'first': {'ascii': 'abcde'}}
        link_attrs = {'ascii': 'abcde'}
        event_names = ['first']
        link_count = 1
    elif (provider == 'zero_count'):
        span_attrs = log_attrs = {}
        event_attrs = link_attrs = {}
        event_names = []
        link_count = 0
    elif (provider == 'zero_length'):
        span_attrs = log_attrs = dict.fromkeys(full, '')
        event_attrs = {'first': {}, 'second': {}}
        link_attrs = {}
        event_names = ['first', 'second']
        link_count = 2
    else:
        span_attrs = log_attrs = full
        event_attrs = {'first': {'ascii': 'abcdefghij', 'overflow': 'drop'}, 'second': {'ascii': 'abcdefghij'}}
        link_attrs = {'ascii': 'abcdefghij', 'overflow': 'drop'}
        event_names = ['first', 'second']
        link_count = 2
    equal(attributes(span), span_attrs, 'span attributes')
    equal(attributes(log), log_attrs, 'log attributes')
    events = span.get('events', [])
    equal([event['name'] for event in events], event_names, 'span events')
    for event in events:
        equal(attributes(event), event_attrs[event['name']], '%s event attributes' % event['name'])
    links = span.get('links', [])
    equal(len(links), link_count, 'span links')
    for link in links:
        equal(attributes(link), link_attrs, 'link attributes')
        equal(field(link, 'span_id'), field(target, 'span_id'), 'link target')
        equal(field(link, 'trace_id'), field(target, 'trace_id'), 'link trace')


def run_case(haproxy, fixture, rundir, logdir, processor, provider):
    logdir.mkdir(parents=True, exist_ok=True)
    for name in ('traces.json', 'logs.json'):
        (logdir / name).unlink(missing_ok=True)
    yaml = (fixture / 'otel.yml').read_text()
    for key, value in (('TRACES', logdir / 'traces.json'), ('LOGS', logdir / 'logs.json'),
                       ('PROCESSOR', processor), ('PROVIDER', provider)):
        yaml = yaml.replace('@%s@' % key, str(value))
    (rundir / 'otel.yml').write_text(yaml)
    env = dict(os.environ, OTEL_LIMITS_RUN=str(rundir), OTEL_LIMITS_DIR=str(fixture))
    proc = None
    try:
        with (logdir / 'haproxy.log').open('w') as output:
            proc = subprocess.Popen([str(haproxy), '-db', '-f', str(fixture / 'haproxy.cfg')],
                                    stdout=output, stderr=output, env=env)
        runner_common.wait_cli(proc, rundir / 'admin.sock',
                               lambda: exchange(rundir / 'admin.sock', b'show info\n').decode(), 3, 0.01)
        request = ('GET / HTTP/1.1\r\nHost: localhost\r\nX-Value: %s\r\nConnection: close\r\n\r\n' % UTF8_VALUE).encode()
        response = exchange(rundir / 'http.sock', request)
        if (not response.startswith((b'HTTP/1.0 200 ', b'HTTP/1.1 200 '))):
            raise RuntimeError('unexpected HTTP response: %r' % response)
        stop(proc)
        check_exports(logdir, provider)
        print('PASS %s/%s: exported span, event, link and log limits' % (processor, provider))
    finally:
        primary = sys.exc_info()[1]
        try:
            if ((proc is not None) and (proc.poll() is None)):
                stop(proc)
        except (OSError, RuntimeError) as error:
            if (primary is None):
                raise
            print('cleanup failed: %s' % error, file=sys.stderr)
        finally:
            for name in ('admin.sock', 'http.sock', 'otel.yml'):
                (rundir / name).unlink(missing_ok=True)


def interrupted(signum, frame):
    raise InterruptedError('interrupted by signal %s' % signum)


def main():
    testdir = Path(__file__).resolve().parent
    parser = UsageParser(description='Check trace and log provider limits through HAProxy and local OTLP files.')
    parser.add_argument('haproxy', type=Path, nargs='?', default=testdir / '../../haproxy/haproxy',
                        help='HAProxy executable linked against wrapper 3.5.0 or newer '
                             '(default: ../../haproxy/haproxy, relative to this script)')
    args = parser.parse_args()
    haproxy = args.haproxy.resolve()
    if (not haproxy.is_file()):
        print('%s: executable not found' % haproxy, file=sys.stderr)
        return os.EX_NOINPUT
    if (not os.access(haproxy, os.X_OK)):
        print('%s: file is not executable' % haproxy, file=sys.stderr)
        return os.EX_UNAVAILABLE
    logdir = testdir / '_logs' / ('_log-run-limits-%s' % os.geteuid())
    rundir = Path(tempfile.gettempdir()) / ('haproxy-otel-limits-%s' % os.geteuid())
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        result = subprocess.run([str(haproxy), '-vv'], capture_output=True, text=True, check=True, timeout=3)
        if ('C++ version none' in result.stdout):
            print('the stand-in wrapper exports no telemetry; use a real wrapper build', file=sys.stderr)
            return os.EX_UNAVAILABLE
        with runner_common.locked_rundir(rundir):
            for processor in ('single', 'batch'):
                for provider in PROVIDERS:
                    case = '%s/%s' % (processor, provider)
                    try:
                        run_case(haproxy, testdir / 'limits', rundir, logdir / processor / provider, processor, provider)
                    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
                        raise RuntimeError('%s: %s' % (case, error)) from error
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print('FAIL %s' % error, file=sys.stderr)
        return os.EX_SOFTWARE
    finally:
        print('Logs: %s' % logdir)
    return 0


if (__name__ == '__main__'):
    sys.exit(main())
