## HAProxy OTel filter -- tests

This directory answers two questions about the filter: does it behave the way
the documentation says, and what does it cost.

The scenario tests run real traffic through real HAProxy instances and export
real telemetry, which you then read yourself; they assert nothing on their own.
The parser test starts no proxy at all.  It feeds generated configuration files
to `haproxy -c` and checks that each one is accepted, or refused with the alert
the case names.  The api test declares the filter through the filter instance
API in every way HAProxy allows and reads the resulting order and state back
through the admin CLI.  The backend test checks runtime creation through the
admin CLI and its startup-only exception to the fork restriction.  The speed
test measures what tracing costs in throughput and latency at every rate-limit
level.

### Layout

A scenario keeps its `haproxy.cfg`, `otel.cfg` and `otel.yml` in `<name>/`, is
started by `run-<name>.sh` and is described by `README-<name>`.  The cascaded
chain is the exception, splitting into [`fe/`](fe/) and [`be/`](be/) under one
runner.  The rest of the directory:

| Path | What it is |
|------|------------|
| [`parser/`](parser/) | The parser test cases, the rule table and the awk generators |
| [`api/`](api/) | The fixture and the OTel configuration of the filter instance API test |
| [`backend/`](backend/) | Configurations for startup and runtime backend creation |
| [`limits/`](limits/) | Trace and log provider limits exported through local OTLP files |
| [`class/`](class/) | Configurations for the declaration through the filter class |
| `_logs/` | Where a run leaves its HAProxy output and its result files |
| [`run-test-config.sh`](run-test-config.sh) | The wrapper every `run-<name>.sh` scenario symlink points to |
| [`run-scenario.py`](run-scenario.py) | Shared lifecycle and run lock |
| [`runner_common.py`](runner_common.py) | CLI readiness and the private run lock shared by the Python runners |
| [`run-fe-be.sh`](run-fe-be.sh) | Starts the frontend on port 10080 and the backend on port 11080 |
| [`run-class.sh`](run-class.sh) | Starts the `class` scenario once the build carries a filter class |
| [`run-parser.sh`](run-parser.sh) | Runs the parser cases and the coverage reports |
| [`run-api.py`](run-api.py) | Checks the filter instance API matrix and the CLI readback |
| [`run-backend.py`](run-backend.py) | Checks the filter class CLI and `add backend` with and without `insecure-fork-wanted` |
| [`run-backend-name.py`](run-backend-name.py) | Checks backend names and callback lifetime with legacy and class declarations |
| [`run-limits.py`](run-limits.py) | Checks exported trace and log limits with single and batch processors |
| [`run-trace.sh`](run-trace.sh) | Runs the `trace` scenario with the native trace source started |
| [`test-speed.sh`](test-speed.sh) | Runs the benchmark for one scenario or for all of them |
| [`test_otlp_http_tools.py`](test_otlp_http_tools.py) | Checks OTLP/HTTP recording, replay and rotation |
| [`test_parser_runner.py`](test_parser_runner.py) | Checks parser case validation and filtering |
| [`test_python_runners.py`](test_python_runners.py) | Checks runner locking, readiness, cleanup and timeouts |
| [`test_scenario_runner.py`](test_scenario_runner.py) | Checks scenario startup, signals and process ownership |
| [`test_speed_runner.py`](test_speed_runner.py) | Checks benchmark failures and configuration restoration |
| [`copy-yml.sh`](copy-yml.sh) | Rewrites a template `otel.yml` for one scenario |
| [`otlp_http-recorder.py`](otlp_http-recorder.py) | Captures the OTLP/HTTP traffic the filter exports |
| [`otlp_http-replay.py`](otlp_http-replay.py) | POSTs a capture back to an OTLP/HTTP endpoint |
| [`haproxy-common.cfg`](haproxy-common.cfg) | The global and defaults sections every scenario includes |
| [`index.html`](index.html) | The static page served by the origin server |
| [`README-parser`](README-parser) | The parser test, its case format and its coverage reports |
| [`README-api`](README-api) | The filter instance API test and its combinations |
| [`README-backend`](README-backend) | The runtime backend test and its expected CLI results |
| [`README-test-speed`](README-test-speed) | The benchmark: method, parameters and full results |
| `README-speed-<name>` | The published result file of one benchmarked scenario |
| [`README-tools`](README-tools) | The OTLP/HTTP recorder and the replayer |

### Scenario tests

| Test | What it exercises | Guide |
|------|-------------------|-------|
| `sa` | Standalone instance covering most filter events with spans, attributes, events, links, baggage, status, metrics, logs and groups | [README-sa](README-sa) |
| `cmp` | Reduced span hierarchy without context propagation, groups or metrics, closer to a production setup | [README-cmp](README-cmp) |
| `ctx` | The same coverage as `sa`, but spans take an extracted context as their parent, so every scope pays an inject and extract cycle | [README-ctx](README-ctx) |
| `fe-be` | Two cascaded instances: the frontend opens the trace and injects the context into HTTP headers, the backend extracts it and continues | [README-fe-be](README-fe-be) |
| `full` | Every filter event except `on-http-tarpit-request`, with all three signal types on every scope | [README-full](README-full) |
| `tcp` | A `mode tcp` proxy: one session span per connection and the forwarded payload counted | [README-tcp](README-tcp) |
| `updown` | Metrics only, an up-down counter recording a signed per-session delta | [README-updown](README-updown) |
| `optctx` | A root span picked from the request: the session span continues the trace the client sent, or opens one of its own when no usable context arrived | [README-optctx](README-optctx) |
| `empty` | The filter loaded with an instrumentation section and no scopes, to prove it starts and stops cleanly | [README-empty](README-empty) |
| `class` | The filter declared as an instance of the `otel` class: an enabled instance exporting one span per request, a disabled one that stays detached, and an instance inherited from a defaults section together with a group action | [README-class](README-class) |
| `err` | The runtime error path: hard-error episodes, swallowed soft errors and the counters that tally them | [README-err](README-err) |
| `lua` | Values computed by a Lua script: a registered fetch, converter and action supply span attributes, a log record and a transaction variable read by a later scope | [README-lua](README-lua) |
| `trace` | The native `otel` trace source: attachment, event, scope, action, span, context and error records at the user and state levels | [README-trace](README-trace) |

The scenarios are manual examples, not automated assertions.  Start an origin
server in one terminal from this directory and leave it running:

```
% python3 -m http.server 8000 --bind 127.0.0.1 --directory .
```

Each single-instance scenario listens on port 10080 and expects the origin on
127.0.0.1:8000.  Its admin CLI socket is `/tmp/haproxy.sock`; most also serve
statistics on port 8001.  The `class` scenario adds port 10081.  The `fe-be`
pair uses the TCP ports 10080 and 11080, statistics ports 8001 and 8002, and
`/tmp/haproxy-fe.sock` and `/tmp/haproxy-be.sock`.  These resources are fixed,
so run only one scenario or benchmark at a time on the host.

The runners require Python 3.  A nonblocking lock in the private run directory
`/tmp/haproxy-otel-scenarios-<uid>/`, owned by the user with mode 0700, rejects
another run by that user before starting HAProxy.  Benchmarks hold the same lock
before changing configuration files.  Do not delete the lock file or directory
while a run is active.  The lock does not reserve ports against other users
or programs, so stop any conflicting service before starting a scenario.

The `ctx` scenario requires an executable built with `OTEL_USE_VARS=1`; without
that option, HAProxy refuses its configuration.  The `lua` scenario requires
`USE_LUA=1`, and `trace` requires HAProxy's native trace subsystem.  Builds
with `USE_TRACE=0` omit that subsystem.

Start one scenario from a second terminal in this directory.  The shell runners
accept `[<haproxy> [<pidfile> [<logfile>]]]`; `class` and `trace` require the
executable path.  Other runners default to `../../haproxy/haproxy`, relative
to this directory.  The `trace` runner accepts a fourth argument for the trace
specification, defaulting to `otel:state:clean`.

Use `--config-dir <dir>` to load `<dir>/haproxy.cfg` instead of the scenario's
own file.  For `fe-be`, this selects the frontend only; the backend stays in
`be/`.  A relative `<dir>` resolves from the directory the runner starts in, as
the other path arguments do.  Paths inside configuration files still resolve
from this directory.

```
% ./run-sa.sh ../../haproxy/haproxy
```

Wait for `Scenario ready`, then send traffic and inspect the exported telemetry
and `_logs/` output yourself:

```
% curl http://127.0.0.1:10080/
% curl http://127.0.0.1:10080/tarpit
```

The default PID file `haproxy.pid` contains the actual foreground HAProxy PID,
not the runner PID.  The `fe-be` runner writes `<pidfile>-fe` and `<pidfile>-be`
and appends the same suffixes to a log file named on the command line.  Its
default logs are `_logs/_log-run-fe-<time>` and `_logs/_log-run-be-<time>`.  A
failed child stops its sibling and makes the runner fail, including failures
before CLI readiness.  Startup errors name the log to read.

The shell runner uses `exec`, so its background PID is the Python supervisor's
PID.  It publishes `OTEL_TEST_READY_FILE`, when set, only after every child's
admin CLI answers `show version`, and removes the marker on exit.  It removes
its PID files after reaping the children.

The Python runners take the HAProxy executable path as an optional argument
and fall back to `../../haproxy/haproxy`, relative to the script.  What they
accept is in [README-backend](README-backend) and [README-api](README-api).

The exporters post to an OTLP/HTTP endpoint on `localhost:4318`, so reading
the telemetry needs a collector there, or the OTLP/HTTP recorder described in
[README-tools](README-tools).  The recorder captures payloads and replays them
without a collector.  The `updown` scenario writes metrics to a file instead.
The `trace` scenario exports to `/dev/null`, since its native trace records are
the intended output.  Press CTRL-C or send USR1, HUP, INT, QUIT or TERM to the
runner PID to stop a scenario.  The supervisor then sends USR1 only to its own
HAProxy children and waits for them to flush and exit.  USR1 sent to the HAProxy
PID from the PID file ends the run the same way, and the runner still exits 0.
Do not use `pkill` or send TERM directly to HAProxy itself, since that can stop
unrelated instances or lose telemetry.  The common configuration gives HAProxy
ten seconds to drain.  After fifteen seconds, the supervisor kills and reaps any
owned child still running, then exits nonzero instead of hanging indefinitely.

### Parser test

The parser test checks the configuration parser against the keyword definition
rules of section 4.5 of [README-implementation](../README-implementation).  One
case is one `haproxy -c` run over a generated file, and the case states whether
the file must be accepted or rejected and, when rejected, the alert text the
rejection has to carry:

```
% ./run-parser.sh
% ./run-parser.sh -k scope-link
```

The cases that write the `use-vars` storage word need an executable built with
the `OTEL_USE_VARS=1` option.  The invalid YAML case needs the wrapper library,
which alone reads that file, and filter-class cases need HAProxy 3.5 or later.
The driver probes these requirements and skips cases that the build cannot run,
counting them on the last output line.

Two coverage reports run after a full pass.  The first reads the keyword tables
of [`include/parser.h`](../include/parser.h), the second reads the entries and
paragraphs of section 4.5 itself.  A keyword or a rule with no case fails the
run, so the written rules cannot drift away from the parser without the test
saying so.  A run filtered with `-k` skips both reports.  More details are in
[README-parser](README-parser).

### Filter instance API test

The api test crosses the declaration sites, instance states, inheritance rules
and the filter orders of the filter instance API.  Every combination the API
allows is started as its own HAProxy instance, whose admin CLI must report the
promised instance order and state.  Every combination it forbids is a single
`haproxy -c` run that must fail with the alert naming the rule.  A hand-written
fixture adds the class order and the CLI lookups:

```
% ./run-api.py ../../haproxy/haproxy
```

The test needs Python 3 and HAProxy 3.5 or later with the OTel filter class.  It
uses private Unix sockets, opens no TCP listener, sends no traffic and needs no
collector or origin server.  More details are in [README-api](README-api).

### Runtime backend test

The backend test runs HAProxy with inherited OTel filter instances, then uses
`add backend` to create another instance from the same named defaults section.
Startup must work without `insecure-fork-wanted`; runtime creation must fail
without that option and succeed with it.  The runner reads the filter classes
and the instances of a proxy back through the CLI, enabled and disabled ones
alike, then checks the rejection's cause and the registered backend names, and
stops its own instances with USR1:

```
% ./run-backend.py ../../haproxy/haproxy
```

This test needs Python 3 and a HAProxy build with the OTel filter class, the
runtime 'add backend' command and a libc that provides RLIMIT_NPROC.  It uses
private Unix sockets, opens no TCP listener and needs no collector or origin
server.  The configuration, the CLI commands, the expected results and saved
logs are in [README-backend](README-backend).

### Backend-name fetch test

The backend-name runner checks callback lifetime and backend identity with HTTP
and TCP traffic, concurrent requests and multiple OTel filters.  It needs a real
wrapper and a HAProxy build with thread support, and returns EX_UNAVAILABLE (69)
for an executable built on the stand-in of [`dummy/`](../dummy/).  It always
exercises legacy declarations and also uses class declarations when available.

```
% ./run-backend-name.py ../../haproxy/haproxy
```

Its 'chroot /' fixture is for testing only, not a deployment recommendation.

### Provider limits test

The provider limits runner sends HTTP requests through HAProxy and checks the
exported OTLP files.  It exercises span attributes, events, links and log record
attributes with single and batch processors.  Separate providers leave limits
unset, set small caps, drop all counted items, or set value lengths and nested
attribute counts to zero.  The checks include UTF-8 truncation, unchanged log
bodies and span correlation, so a configuration that ignores the limits fails.

```
% ./run-limits.py
```

Use Python 3 and a HAProxy build linked against the real wrapper 3.5.0 or newer
with OTel C++ SDK 1.28.0 or newer and the OTLP file exporter.  The runner uses
private Unix sockets and needs no collector or origin server.  It stops only
its own HAProxy processes with USR1 before reading the exports.  Its 'chroot /'
fixture is for testing only, not a suggested production security setting.

Without a HAProxy argument, the runner uses `../../haproxy/haproxy`, resolved
relative to this script rather than the current directory.  Pass an explicit
executable path to override this default.  Explicit help exits 0 and writes to
stdout; invalid arguments return EX_USAGE (64).

A missing executable returns EX_NOINPUT (66), a non-executable file or the dummy
wrapper returns EX_UNAVAILABLE (69), and a failed check returns EX_SOFTWARE
(70).  Logs and OTLP files remain under `_logs/_log-run-limits-<uid>/`, grouped
by processor and provider.  A new run overwrites the files for each case.

### Runner self-tests

The runner and tool self-tests check option handling, cleanup, signals, the run
lock and failure reporting.  Stub programs stand in for HAProxy, `wrk` and the
origin server, so these tests need Python 3 only and no HAProxy build.  Run them
from this directory:

```
% python3 -m unittest
```

The self-tests keep fixtures and locks in a private per-user directory named
`haproxy-otel-usability-checks-<uid>` under the system temporary directory, so
users do not share fixtures or lock files.  A test class fails at once when the
directory is a link, belongs to another user or has a mode other than 0700.

### What tracing costs

The speed test drives the proxy with `wrk` at a series of rate-limit levels,
from full tracing down to the filter removed from the configuration, and reports
the request rate, the average latency and the loss relative to the filterless
baseline.  It needs `wrk` in PATH and starts its own origin server on port 8000,
`haterm` where that is available and `thttpd` otherwise, so stop the origin of
the manual scenarios first.  It tests `../../haproxy/haproxy` unless the `-e`
option selects another executable.  The exporters are rewired to `/dev/null`
during the runs, so the figures are the filter's own processing cost and not the
cost of shipping the data.

```
% ./test-speed.sh all
% ./test-speed.sh sa
```

Overhead of each benchmarked configuration at selected rate-limit levels, as
measured on a saturated 8-core, 16-thread Ryzen with the `haterm` backend and
`wrk -t8 -c256` over 5-minute runs:

| rate-limit | sa | cmp | ctx | fe-be | full | tcp | updown |
|-----------:|------:|------:|------:|------:|------:|-----:|-------:|
| 100% | 77.3% | 53.0% | 83.6% | 62.9% | 82.8% | 5.1% | 13.8% |
| 25% | 50.4% | 24.6% | 59.4% | 38.4% | 58.0% | ~0 | 5.2% |
| 10% | 32.1% | 14.1% | 39.1% | 25.0% | 39.4% | ~0 | 3.2% |
| 2.5% | 11.9% | 4.4% | 15.2% | 14.6% | 17.5% | ~0 | 1.1% |

Full tracing is expensive under saturation: at a 100% rate-limit the benchmarked
HTTP configurations give up between 53% and 84% of their peak request rate,
`cmp` the least, `ctx` and `full` the most.  The cost falls with the rate-limit
but more slowly than the rate itself, so `sa` still loses 32% of its peak at a
10% rate-limit: the rate-limit budgets the tracing work, it does not scale it.
The `tcp` session span is amortized over a keep-alive connection and stays well
inside the measurement scatter, and a single instance whose filter has nothing
left to do costs at most 1.7%.  The `fe-be` pair keeps a 9% residual even there,
because its backend still attempts a context extract on every stream.

These are saturation figures from a fully loaded machine.  A proxy running below
its capacity ceiling pays in latency instead, 0.87 ms against 3.73 ms for `sa`
at a 100% rate-limit.  The benchmarked configurations are signal-heavy stress
tests rather than deployment templates: a production configuration records far
less telemetry per stream and, with a modest rate-limit, stays well under these
figures.

The per-configuration tables, the rate-limit levels, the load parameters and the
reference machine are in [README-test-speed](README-test-speed).
