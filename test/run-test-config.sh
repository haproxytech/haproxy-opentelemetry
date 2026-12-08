#!/bin/sh
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
SH_EX_UNAVAILABLE=69
SH_NAME="${0##*/}"
SH_NAME="${SH_NAME%.sh}"
SH_CONFDIR="${SH_NAME#run-}"
SH_SCRIPT_DIR="$(dirname "${0}")"

if ! command -v python3 >/dev/null 2>&1; then
	echo "${SH_NAME}: python3 is required; install Python 3 to run scenarios" >&2
	exit "${SH_EX_UNAVAILABLE}"
fi

exec python3 "${SH_SCRIPT_DIR}/run-scenario.py" "${SH_CONFDIR}" "${@}"
