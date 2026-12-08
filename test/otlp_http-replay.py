#!/usr/bin/env python3
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Replay OTLP/HTTP requests previously captured by otlp_http-recorder.py.
#
# Reads one or more recorded files and POSTs each captured request to the
# target OTLP/HTTP base URL.  Headers managed by the HTTP client library (Host,
# Content-Length, Connection, Accept-Encoding) are stripped before sending.
# Content-Encoding is stripped for plaintext bodies and for older base64
# captures whose decoder note says that the recorder decompressed the body.
# Otherwise base64 records preserve the original bytes and content encoding.
#
import argparse
import base64
import http.client
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


SEP_RE = re.compile(r'^=== (?:\S+ )?(\S+) (/\S+) from \S+ ===\s*$')
B64_RE = re.compile(r'^# body-base64\b(?: \((\d+) bytes\))?')


def parse_records(text):
    """Yield (method, path, headers, body, body_was_base64) for each record.
       The body is None when a base64 body is damaged or cut short."""
    chunks  = []
    current = None
    for line in text.splitlines():
        if (SEP_RE.match(line) is not None):
            if (current is not None):
                chunks.append(current)
            current = [line]
        elif (current is not None):
            current.append(line)
    if (current is not None):
        chunks.append(current)

    for chunk in chunks:
        m = SEP_RE.match(chunk[0])
        if (m is None):
            continue
        method = m.group(1)
        path   = m.group(2)

        # Headers: lines until first blank line.
        i       = 1
        headers = {}
        while (i < len(chunk) and chunk[i].strip() != ''):
            line = chunk[i]
            ci   = line.find(':')
            if (ci > 0):
                headers[line[:ci].strip()] = line[ci+1:].strip()
            i += 1

        while (i < len(chunk) and chunk[i].strip() == ''):
            i += 1

        body_section = list(chunk[i:])
        while (len(body_section) > 0 and body_section[-1].strip() == ''):
            body_section.pop()

        base64_idx   = -1
        base64_count = None
        for j, line in enumerate(body_section):
            marker = B64_RE.match(line)
            if (marker is not None):
                base64_idx = j
                if (marker.group(1) is not None):
                    base64_count = int(marker.group(1))
                break

        # Older recorders decompressed gzip protobuf before base64 encoding.
        # Their decoder note, not the base64 marker, identifies identity bytes.
        notes = body_section[:base64_idx] if (base64_idx >= 0) else body_section
        if (any(line.startswith('# body decoded from Content-Encoding: gzip (') for line in notes)):
            headers = {key: value for key, value in headers.items() if (key.lower() != 'content-encoding')}

        if (base64_idx >= 0):
            b64 = []
            for line in body_section[base64_idx + 1:]:
                if (line.startswith('#') == False):
                    b64.append(line.strip())
            try:
                body = base64.b64decode(''.join(b64))
            except ValueError:
                body = None
            # A capture cut short decodes to fewer bytes than its marker says.
            if ((body is not None) and (base64_count is not None) and (len(body) != base64_count)):
                body = None
            was_base64 = True
        else:
            text_lines = [l for l in body_section if (l.startswith('#') == False)]
            body       = ('\n'.join(text_lines)).encode()
            was_base64 = False

        yield method, path, headers, body, was_base64


def build_request_headers(headers, was_base64):
    skip = {'host', 'content-length', 'connection', 'accept-encoding'}
    if (was_base64 == False):
        # Body was stored as plaintext (possibly after gzip decoding by the
        # recorder); strip any Content-Encoding so the collector treats the
        # body as identity-encoded.
        skip = skip | {'content-encoding'}
    result = {}
    for key, value in headers.items():
        if (key.lower() not in skip):
            result[key] = value
    return result


def replay_one(target, path, headers, body, timeout):
    url = target.rstrip('/') + path
    req = urllib.request.Request(url, data=body, headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(os.EX_USAGE, "%s: error: %s\n" %(self.prog, message))


def target_url(value):
    try:
        parts = urllib.parse.urlsplit(value)
        # Reading the port is what checks it.
        parts.port
    except ValueError as e:
        raise argparse.ArgumentTypeError("invalid target URL '%s': %s" %(value, e))
    if ((parts.scheme not in ('http', 'https')) or (parts.hostname is None)):
        raise argparse.ArgumentTypeError("target '%s' is not an http:// or https:// URL with a host" % value)
    return value


def main():
    parser = UsageParser(description="Replay OTLP/HTTP requests captured by otlp_http-recorder.py.")
    parser.add_argument('--delay', '-d', type=float, default=0.0, help="seconds to sleep between requests (default: 0)")
    parser.add_argument('--dry-run', '-n', action='store_true', help="parse and report records without sending them")
    parser.add_argument('--quiet', '-q', action='store_true', help="suppress per-request status lines on stderr (default: no)")
    parser.add_argument('--target', '-T', type=target_url, default='http://localhost:4318', help="OTLP/HTTP base URL of the target collector (default: http://localhost:4318)")
    parser.add_argument('--timeout', '-t', type=float, default=10.0, help="HTTP timeout in seconds for each request (default: 10)")
    parser.add_argument('files', nargs='+', help="recorded files to replay")
    if (len(sys.argv) < 2):
        parser.print_help(sys.stderr)
        return os.EX_USAGE
    args = parser.parse_args()

    total  = 0
    ok     = 0
    err    = 0
    retval = os.EX_OK
    for fpath in args.files:
        try:
            with open(fpath, 'r', encoding='utf-8', errors='replace') as f:
                text = f.read()
        except OSError as e:
            sys.stderr.write("Cannot read %s: %s\n" %(fpath, e))
            err += 1
            # A failed request outranks an unreadable file.
            if (retval == os.EX_OK):
                retval = os.EX_NOINPUT
            continue

        for method, path, headers, body, was_base64 in parse_records(text):
            total += 1
            if (body is None):
                sys.stderr.write("[ERR] %s %s from %s: base64 body is damaged or cut short\n" %(method, path, fpath))
                err += 1
                # A failed request outranks a damaged record.
                if (retval != os.EX_SOFTWARE):
                    retval = os.EX_DATAERR
                continue
            kind   = "base64" if (was_base64 == True) else "text"
            descr  = "%s %s (%d bytes, %s)" %(method, path, len(body), kind)
            if (args.dry_run == True):
                sys.stderr.write("[dry] %s from %s\n" %(descr, fpath))
                continue
            req_headers = build_request_headers(headers, was_base64)
            try:
                status, _ = replay_one(args.target, path, req_headers, body, args.timeout)
                if (args.quiet == False):
                    sys.stderr.write("[%3d] %s -> %s%s\n" %(status, descr, args.target, path))
                ok += 1
            except (urllib.error.URLError, OSError, TimeoutError, ValueError, http.client.HTTPException) as e:
                sys.stderr.write("[ERR] %s -> %s: %s\n" %(descr, args.target, e))
                err   += 1
                retval = os.EX_SOFTWARE
            if (args.delay > 0):
                time.sleep(args.delay)

    sys.stderr.write("Replayed %d records (ok=%d, err=%d).\n" %(total, ok, err))
    return retval


if (__name__ == '__main__'):
    sys.exit(main())
