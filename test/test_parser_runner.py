#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Check parser runner diagnostics without an HAProxy build.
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


class ParserRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with runner_common.private_directory(WORKROOT):
            pass
        cls.test_lock = (WORKROOT / 'parser-runner.lock').open('w')
        cls.addClassCleanup(cls.test_lock.close)
        fcntl.flock(cls.test_lock, fcntl.LOCK_EX)

    def setUp(self):
        self.work = WORKROOT / 'parser-runner' / self._testMethodName
        # An interrupted run skips its cleanups and leaves the directory.
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.parser = self.work / 'parser'
        (self.parser / 'cases').mkdir(parents=True)
        shutil.copy2(TESTDIR / 'run-parser.sh', self.work)
        for name in ('gen.awk', 'build.awk'):
            shutil.copy2(TESTDIR / 'parser' / name, self.parser)
        for name in ('otel.yml', 'otel-invalid.yml', 'haproxy.cfg'):
            (self.parser / name).write_text('')
        self.rules = self.parser / 'rules.tab'
        self.rules.write_text('')
        self.cases = self.parser / 'cases' / 'fixture.cases'
        self.cases.write_text('@case ordinary\n@body\n@end\n')
        self.calls = self.work / 'calls'
        self.executable = self.work / 'haproxy-fixture'
        self.executable.write_text('#!%s\n' % sys.executable + '''\
import json
import os
from pathlib import Path
import signal
import sys

calls = Path(os.environ['FIXTURE_CALLS'])
with calls.open('a') as output:
    output.write(' '.join(sys.argv[1:]) + '\\n')
config = os.environ.get('OTEL_PARSER_CFG', '')
if '-vv' in sys.argv:
    stage = 'yaml' if calls.read_text().splitlines().count('-vv') == 1 else 'class'
    if os.environ.get('FIXTURE_NO_OTEL') != 'true':
        print('OpenTelemetry support', flush=True)
        print('C++ version none', flush=True)
else:
    stage = 'vars' if Path(config).name == '_probe-vars.cfg' else 'case'
if ((stage == 'vars') and (os.environ.get('FIXTURE_NO_VARS') == 'true')):
    print('invalid context storage type', flush=True)
    sys.exit(1)
if os.environ.get('FIXTURE_KILL') == stage:
    os.kill(os.getpid(), signal.SIGKILL)
if os.environ.get('FIXTURE_HANG') == stage:
    if os.environ.get('FIXTURE_IGNORE_USR1') == 'true':
        signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    else:
        signal.signal(signal.SIGUSR1, lambda signum, frame: sys.exit(0))
    marker = Path(str(calls) + '.hung')
    pending = Path(str(marker) + '.pending')
    pending.write_text(json.dumps({'pid': os.getpid(), 'config': config}))
    pending.replace(marker)
    print('[ALERT] partial parser output', flush=True)
    while True:
        signal.pause()
''')
        self.executable.chmod(0o755)

    def run_parser(self, pattern='^ordinary$', missing_filter=False, surplus=(), options=(), extra_env=None):
        env = os.environ.copy()
        env['FIXTURE_CALLS'] = str(self.calls)
        env['FIXTURE_NO_OTEL'] = 'true' if missing_filter else ''
        env.update(extra_env or {})
        return subprocess.run(['/bin/sh', './run-parser.sh', '-k', pattern] + list(options) +
                              [str(self.executable)] + list(surplus), cwd=self.work, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)

    def assert_generation_failure(self, diagnostic):
        result = self.run_parser()
        self.assertEqual(result.returncode, 70, result.stdout + result.stderr)
        self.assertIn(diagnostic, result.stdout + result.stderr)
        self.assertNotIn('PASS [', result.stdout)
        self.assertFalse(self.calls.exists(), 'generation must precede probes')

    def test_malformed_filter(self):
        result = self.run_parser('[')
        self.assertEqual(result.returncode, 64)
        self.assertIn('invalid -k regular expression', result.stderr)
        self.assertIn('usage:', result.stderr)
        self.assertFalse(self.calls.exists())

    def test_filter_matches_no_case(self):
        result = self.run_parser('^absent$')
        self.assertEqual(result.returncode, 64)
        self.assertIn('no cases match -k', result.stderr)
        self.assertIn('usage:', result.stderr)
        self.assertFalse(self.calls.exists())

    def test_unterminated_last_case(self):
        self.cases.write_text('@case ordinary\n@body\n')
        self.assert_generation_failure("missing '@end' at end of input")

    def test_unterminated_middle_case(self):
        self.cases.write_text('@case unfinished\n@body\n@case ordinary\n@body\n@end\n')
        self.assert_generation_failure("missing '@end' before next '@case'")

    def test_unknown_shape_with_ok_verdict(self):
        self.rules.write_text('span|scope|-|-|span @KEY@|one|two|-|-|unknown:ok\n')
        self.assert_generation_failure("unknown shape 'unknown'")

    def test_invalid_shape_verdict(self):
        self.rules.write_text('span|scope|-|-|span @KEY@|one|two|-|-|bare:maybe\n')
        self.assert_generation_failure("invalid verdict override 'bare:maybe'")

    def test_invalid_case_verdict(self):
        self.cases.write_text('@case ordinary\n@want maybe\n@body\n@end\n')
        self.assert_generation_failure("invalid '@want' verdict 'maybe'")

    def test_invalid_case_metadata(self):
        for field, values in (('eol', ('clrf', '', 'lf ', 'crlf\t', 'nolf ')),
                              ('tmpl', ('scpoe', '', 'scope ', 'instr ', 'group\t', 'whole ')),
                              ('need', ('var', 'vars ', 'yaml\t', 'class ', ' '))):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.cases.write_text('@case ordinary\n@%s %s\n@body\n@end\n' % (field, value))
                    self.assert_generation_failure("case 'ordinary' has invalid '@%s' value '%s'" %
                                                   (field, value))

    def test_valid_templates_and_line_endings(self):
        self.cases.write_text(
            '@case scope\n@tmpl scope\n@body\n        span example root\n@end\n'
            '@case instr\n@tmpl instr\n@eol crlf\n@body\n        span example root\n@end\n'
            '@case group\n@tmpl group\n@eol nolf\n@body\n        span example root\n@end\n'
            '@case whole\n@tmpl whole\n@eol lf\n@body\n[custom]\n@end\n')
        result = self.run_parser('scope\\|instr\\|group\\|whole', options=['-X'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS 4, FAIL 0, SKIP 0', result.stdout)
        prefix = ('[parser]\n    otel-instrumentation parser-instr\n'
                  '        config %s\n' % (self.parser / 'otel.yml'))
        scope = ('    otel-scope parser-scope\n'
                 '        span example root\n        otel-event on-frontend-http-request\n')
        expected = {
            'scope': prefix + '        scopes parser-scope\n\n' + scope,
            'instr': (prefix + '        scopes parser-scope\n        span example root\n\n'
                      '    otel-scope parser-scope\n        otel-event on-frontend-http-request\n'
                      ).replace('\n', '\r\n'),
            'group': (prefix + '        groups parser-group\n\n    otel-group parser-group\n'
                      '        span example root\n\n    otel-scope parser-scope\n'
                      '        otel-event on-frontend-http-request'),
            'whole': '[custom]\n',
        }
        for name, text in expected.items():
            with self.subTest(template=name):
                self.assertEqual((self.work / '_logs' / ('_case-%s.cfg' % name)).read_bytes(),
                                 text.encode())

    def test_valid_prerequisites_select_skips(self):
        self.cases.write_text(
            '@case explicit-vars\n@need vars\n@body\n@YMLBAD@\n@end\n'
            '@case explicit-yaml\n@need yaml\n@body\n@end\n'
            '@case explicit-class\n@need class\n@body\n@end\n'
            '@case inferred-vars\n@need \n@body\nuse-vars\n@end\n'
            '@case inferred-yaml\n@body\n@YMLBAD@\n@end\n')
        for no_vars in ('true', ''):
            with self.subTest(no_vars=no_vars):
                self.calls.unlink(missing_ok=True)
                result = self.run_parser('explicit-\\|inferred-',
                                         extra_env={'FIXTURE_NO_VARS': no_vars})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for name in ('explicit-vars', 'inferred-vars'):
                    verdict = 'SKIP' if no_vars else 'PASS'
                    self.assertIn('%s [%s]' % (verdict, name), result.stdout)
                for name in ('explicit-yaml', 'explicit-class', 'inferred-yaml'):
                    self.assertIn('SKIP [%s]' % name, result.stdout)
                self.assertEqual(len(self.calls.read_text().splitlines()), 3 if no_vars else 5)

    def test_missing_filter_precedes_storage_probe(self):
        result = self.run_parser(missing_filter=True)
        self.assertEqual(result.returncode, 70)
        self.assertIn('the executable carries no OTel filter', result.stderr)
        self.assertNotIn('use-vars', result.stderr)
        self.assertEqual(self.calls.read_text(), '-vv\n')

    def test_selected_case_succeeds(self):
        result = self.run_parser('^ord.*ary$')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS [ordinary]', result.stdout)
        self.assertIn('PASS 1, FAIL 0, SKIP 0', result.stdout)

    def test_surplus_argument(self):
        result = self.run_parser(surplus=['surplus'])
        self.assertEqual(result.returncode, 64)
        self.assertIn('too many arguments', result.stderr)
        self.assertIn('usage:', result.stderr)
        self.assertFalse(self.calls.exists())

    def test_invalid_timeout(self):
        for value in ('0', '-1', 'invalid', '1.5'):
            with self.subTest(timeout=value):
                result = self.run_parser(options=['-t', value])
                self.assertEqual(result.returncode, os.EX_USAGE)
                self.assertIn('-t requires a positive integer', result.stderr)
                self.assertFalse(self.calls.exists())

    def assert_child_reaped(self):
        child = json.loads(Path(str(self.calls) + '.hung').read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(child['pid'], 0)
        if (child['config'] != ''):
            self.assertFalse(Path(child['config']).exists())

    def test_hung_probes_and_case_time_out(self):
        for stage in ('yaml', 'vars', 'class', 'case'):
            with self.subTest(stage=stage):
                self.calls.unlink(missing_ok=True)
                Path(str(self.calls) + '.hung').unlink(missing_ok=True)
                result = self.run_parser(options=['-t', '1'], extra_env={'FIXTURE_HANG': stage})
                self.assertEqual(result.returncode, os.EX_SOFTWARE, result.stdout + result.stderr)
                self.assertIn('timed out after 1 seconds', result.stdout + result.stderr)
                self.assertNotIn('PASS [ordinary]', result.stdout)
                self.assert_child_reaped()

    def test_kill_inside_the_limit_is_a_crash(self):
        result = self.run_parser(extra_env={'FIXTURE_KILL': 'case'})
        self.assertEqual(result.returncode, os.EX_SOFTWARE, result.stdout + result.stderr)
        self.assertIn('crashed, exit status 137', result.stdout)
        self.assertNotIn('timed out', result.stdout + result.stderr)

    def test_timeout_without_the_gnu_options(self):
        tools = self.work / 'tools'
        tools.mkdir()
        (tools / 'timeout').write_text('#!/bin/sh\nexit 1\n')
        (tools / 'timeout').chmod(0o755)
        result = self.run_parser(extra_env={'PATH': '%s:%s' %(tools, os.environ['PATH'])})
        self.assertEqual(result.returncode, os.EX_UNAVAILABLE)
        self.assertIn('timeout command', result.stderr)
        self.assertFalse(self.calls.exists())

    def test_timeout_does_not_pass_an_expected_rejection(self):
        self.cases.write_text('@case ordinary\n@want err\n@match partial parser output\n@body\n@end\n')
        result = self.run_parser(options=['-t', '1'], extra_env={'FIXTURE_HANG': 'case'})
        self.assertEqual(result.returncode, os.EX_SOFTWARE, result.stdout + result.stderr)
        self.assertIn('FAIL [ordinary]', result.stdout)
        self.assertIn('timed out after 1 seconds', result.stdout)
        self.assert_child_reaped()

    def test_timeout_escalates_when_soft_stop_is_ignored(self):
        result = self.run_parser(options=['-t', '1'],
                                 extra_env={'FIXTURE_HANG': 'case', 'FIXTURE_IGNORE_USR1': 'true'})
        self.assertEqual(result.returncode, os.EX_SOFTWARE, result.stdout + result.stderr)
        self.assertIn('timed out after 1 seconds', result.stdout)
        self.assert_child_reaped()

    def test_signals_to_driver_reap_child(self):
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                self.interrupt_run(signum, group=False)

    def test_interrupt_ends_the_run(self):
        self.interrupt_run(signal.SIGINT, group=True)

    def interrupt_run(self, signum, group):
        marker = Path(str(self.calls) + '.hung')
        marker.unlink(missing_ok=True)
        env = dict(os.environ, FIXTURE_CALLS=str(self.calls), FIXTURE_NO_OTEL='', FIXTURE_HANG='case')
        process = subprocess.Popen(['/bin/sh', './run-parser.sh', '-k', '^ordinary$', str(self.executable)], cwd=self.work,
                                   env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while not marker.exists():
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline, 'the case did not start')
                time.sleep(0.01)
            if group:
                os.killpg(process.pid, signum)
            else:
                process.send_signal(signum)
            output, errors = process.communicate(timeout=4)
            self.assert_child_reaped()
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
        self.assertEqual(process.returncode, 70, output + errors)
        self.assertIn('interrupted', errors)
        self.assertNotIn('[ordinary]', output)
        self.assertNotIn('PASS ', output)


if (__name__ == '__main__'):
    unittest.main()
