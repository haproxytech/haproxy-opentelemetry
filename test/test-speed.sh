#!/bin/sh -u
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
    SH_ARG_BACKEND=
    SH_ARG_HAPROXY=
        SH_ARG_CFG=
        SH_ARG_DIR=
       SH_ARG_RATE="100.0 75.0 50.0 25.0 10.0 2.5 0.0 disabled off unsampled"
   SH_ARG_DURATION="300"
           SH_NAME="$(basename "${0}")"
        SH_LOG_DIR="_logs"
   SH_BACKEND_PATH=
   SH_BACKEND_TYPE=
    SH_BACKEND_PID=
    SH_HAPROXY_PID=
    SH_HAPROXY_LOG=
        SH_WRK_PID=
        SH_CPU_PID=
  SH_BACKUP_ACTIVE=
  SH_BENCHMARK_PID=
      SH_FIRST_RUN="true"
      SH_RATE_SEEN=
    SH_EXIT_STATUS=0
SH_HAPROXY_PIDFILE="${SH_LOG_DIR}/haproxy-${$}.pid"
SH_BACKEND_PIDFILE="${SH_LOG_DIR}/backend-${$}.pid"
     SH_READY_FILE="${SH_LOG_DIR}/ready-${$}"
      SH_USAGE_MSG="usage: ${SH_NAME} [-b { haterm | thttpd }] [-d duration] [-e haproxy] [-h] [-r rate-limits] cfg [dir]"

       SH_EX_USAGE=64
     SH_EX_NOINPUT=66
 SH_EX_UNAVAILABLE=69
    SH_EX_SOFTWARE=70
   SH_EX_CANTCREAT=73


sh_usage ()
{
	echo "${SH_USAGE_MSG}"
	echo
	echo "  -b backend      origin server, haterm or thttpd, as a name in PATH or as a path"
	echo "  -d duration     seconds of load at every rate-limit level (default: 300)"
	echo "  -e haproxy      HAProxy executable to test (default: ../../haproxy/haproxy)"
	echo "  -h              show this help and exit"
	echo "  -r rate-limits  space-separated levels: percentages from 0 to 100 and the"
	echo "                  words disabled, off and unsampled"
	echo "  cfg             sa, cmp, ctx, fe-be, full, tcp or updown; all runs every one"
	echo "  dir             configuration directory (default: cfg, or fe for fe-be)"
}

sh_backup_check ()
{
	_arg_dir="${1}"

	for _loop_file in haproxy.cfg otel.cfg otel.yml; do
		if test ! -f "${_arg_dir}/${_loop_file}"; then
			echo "${_arg_dir}/${_loop_file}: no such configuration file" >&2
			return 1
		fi
		if test -e "${_arg_dir}/${_loop_file}.orig" -o -L "${_arg_dir}/${_loop_file}.orig"; then
			echo "${_arg_dir}/${_loop_file}.orig: backup already exists; restore it before running" >&2
			return 1
		fi
	done

	if test "${SH_ARG_CFG}" = "fe-be" -a "${_arg_dir}" != "be"; then
		sh_backup_check "be" || return 1
	fi
	return 0
}

sh_backup_make ()
{
	_arg_dir="${1}"

	for _loop_file in haproxy.cfg otel.cfg otel.yml; do
		cp -p "${_arg_dir}/${_loop_file}" "${_arg_dir}/${_loop_file}.orig" || return 1
	done

	if test "${SH_ARG_CFG}" = "fe-be" -a "${_arg_dir}" != "be"; then
		sh_backup_make "be" || return 1
	fi
	return 0
}

sh_backup_clean ()
{
	_arg_dir="${1}"

	for _loop_file in haproxy.cfg otel.cfg otel.yml; do
		if test -e "${_arg_dir}/${_loop_file}.orig"; then
			mv "${_arg_dir}/${_loop_file}.orig" "${_arg_dir}/${_loop_file}" || return 1
		fi
	done

	if test "${SH_ARG_CFG}" = "fe-be" -a "${_arg_dir}" != "be"; then
		sh_backup_clean "be" || return 1
	fi
	return 0
}

sh_backend_run ()
{
	if test "${SH_BACKEND_TYPE}" = "haterm"; then
		"${SH_BACKEND_PATH}" -L 127.0.0.1:8000 -G "maxconn 5000" >"${SH_LOG_DIR}/_log-backend-${$}" 2>&1 &
	else
		"${SH_BACKEND_PATH}" -D -p 8000 -d . -nos -nov -l /dev/null >"${SH_LOG_DIR}/_log-backend-${$}" 2>&1 &
	fi
	SH_BACKEND_PID="${!}"
	echo "${SH_BACKEND_PID}" >"${SH_BACKEND_PIDFILE}" || return 1
	_var_attempt=0
	while test "${_var_attempt}" -lt 100; do
		sleep 0.1
		kill -0 "${SH_BACKEND_PID}" 2>/dev/null || return 1
		if python3 -c 'import socket
try:
    with socket.create_connection(("127.0.0.1", 8000), timeout=0.1):
        pass
except OSError:
    raise SystemExit(1)' 2>/dev/null; then
			return 0
		fi
		_var_attempt=$((_var_attempt + 1))
	done
	return 1
}

sh_backend_stop ()
{
	if test -n "${SH_BACKEND_PID}"; then
		kill -TERM "${SH_BACKEND_PID}" 2>/dev/null || :
		wait "${SH_BACKEND_PID}" 2>/dev/null || :
		SH_BACKEND_PID=
		rm -f "${SH_BACKEND_PIDFILE}"
	fi
}

sh_haproxy_run ()
{
	_arg_cfg="${1}"
	_arg_dir="${2}"
	_arg_ratio="${3}"
	_var_sed_haproxy=
	_var_sed_otel=
	_var_sed_yml="s/\(exporters: *exporter_[a-z]*_\).*/\1dev_null/g"
	_var_types="always_on\|parent_based\|trace_id_ratio_based\|composite"
	_var_keys="delegate\|composable\|ratio\|local_[a-z_]*\|remote_[a-z_]*"

	if test "${_arg_ratio}" = "disabled"; then
		_var_sed_otel="s/no \(option disabled\)/\1/"
	elif test "${_arg_ratio}" = "off"; then
		_var_sed_haproxy="s/^\(.* filter opentelemetry .*\)/#\1/g; s/^\(.* otel-group .*\)/#\1/g"
	elif test "${_arg_ratio}" = "unsampled"; then
		# The sampler drops every trace, and the keys of the one
		# it replaces are commented out so that none is left over.
		_var_sed_yml="${_var_sed_yml}; s/^\( *\)type: *\(${_var_types}\) *$/\1type:     always_off/"
		_var_sed_yml="${_var_sed_yml}; s/^\( *\)\(${_var_keys}\):/\1#\2:/"
	else
		_var_sed_otel="s/\(rate-limit\) 100.0/\1 ${_arg_ratio}/"
	fi

	sed "${_var_sed_haproxy}" "${_arg_dir}/haproxy.cfg.orig" >"${_arg_dir}/haproxy.cfg" || return 1
	sed "${_var_sed_otel}" "${_arg_dir}/otel.cfg.orig" >"${_arg_dir}/otel.cfg" || return 1
	sed "${_var_sed_yml}" "${_arg_dir}/otel.yml.orig" >"${_arg_dir}/otel.yml" || return 1

	if test "${_arg_cfg}" = "fe-be"; then
		sed "${_var_sed_yml}" "be/otel.yml.orig" >"be/otel.yml" || return 1
		if test "${_arg_ratio}" = "disabled" -o "${_arg_ratio}" = "off"; then
			sed "${_var_sed_haproxy}" "be/haproxy.cfg.orig" >"be/haproxy.cfg" || return 1
			sed "${_var_sed_otel}" "be/otel.cfg.orig" >"be/otel.cfg" || return 1
		else
			cp -p "be/haproxy.cfg.orig" "be/haproxy.cfg" || return 1
			cp -p "be/otel.cfg.orig" "be/otel.cfg" || return 1
		fi
	fi

	SH_HAPROXY_LOG="${SH_LOG_DIR}/_log-haproxy-${_arg_cfg}-${_arg_ratio}"
	rm -f "${SH_READY_FILE}" || return 1
	OTEL_TEST_READY_FILE="${PWD}/${SH_READY_FILE}"
	export OTEL_TEST_READY_FILE
	# The readiness line of the runner does not belong in the result file.
	"./run-${_arg_cfg}.sh" "${SH_ARG_HAPROXY}" "${SH_HAPROXY_PIDFILE}" "${SH_HAPROXY_LOG}" --config-dir "${_arg_dir}" >/dev/null &
	SH_HAPROXY_PID="${!}"
	_var_attempt=0
	while test "${_var_attempt}" -lt 150; do
		kill -0 "${SH_HAPROXY_PID}" 2>/dev/null || return 1
		test -f "${SH_READY_FILE}" && return 0
		sleep 0.1
		_var_attempt=$((_var_attempt + 1))
	done
	return 1
}

sh_otel_dump ()
{
	_arg_socket="${1}"
	_arg_logfile="${2}"

	command -v socat >/dev/null 2>&1 || return 0
	test -S "${_arg_socket}" || return 0

	for _loop_cmd in "flt-otel scopes" "flt-otel instruments" "flt-otel status"; do
		echo "--- ${_loop_cmd} --------------------------------------------------" >>"${_arg_logfile}"
		echo "${_loop_cmd}" | socat -T 2 - "UNIX-CONNECT:${_arg_socket}" >>"${_arg_logfile}" 2>&1 || return 1
	done
}

sh_haproxy_stop ()
{
	_arg_ratio="${1}"
	test -z "${SH_HAPROXY_PID}" && return 0

	# The socket paths are set in the global sections of the test
	# haproxy.cfg files.
	#
	if test "${_arg_ratio}" != "off"; then
		if test "${SH_ARG_CFG}" = "fe-be"; then
			sh_otel_dump "/tmp/haproxy-fe.sock" "${SH_HAPROXY_LOG}-fe" || :
			sh_otel_dump "/tmp/haproxy-be.sock" "${SH_HAPROXY_LOG}-be" || :
		else
			sh_otel_dump "/tmp/haproxy.sock" "${SH_HAPROXY_LOG}" || :
		fi
	fi

	kill -USR1 "${SH_HAPROXY_PID}" 2>/dev/null || :
	_var_stop_status=0
	wait "${SH_HAPROXY_PID}" || _var_stop_status="${?}"
	SH_HAPROXY_PID=
	rm -f "${SH_READY_FILE}"
	return "${_var_stop_status}"
}

sh_workers_stop ()
{
	if test -n "${SH_WRK_PID}"; then
		kill -TERM "${SH_WRK_PID}" 2>/dev/null || :
		wait "${SH_WRK_PID}" 2>/dev/null || :
		SH_WRK_PID=
	fi
	if test -n "${SH_CPU_PID}"; then
		kill -TERM "${SH_CPU_PID}" 2>/dev/null || :
		wait "${SH_CPU_PID}" 2>/dev/null || :
		SH_CPU_PID=
	fi
}

sh_exit ()
{
	SH_EXIT_STATUS="${2:-${SH_EX_SOFTWARE}}"
	trap '' HUP INT QUIT TERM
	test -n "${1:-}" && echo "${1}" >&2

	sh_workers_stop
	sh_haproxy_stop "off" || SH_EXIT_STATUS="${SH_EX_SOFTWARE}"
	sh_backend_stop
	if test "${SH_BACKUP_ACTIVE}" = "true"; then
		sh_backup_clean "${SH_ARG_DIR}" || SH_EXIT_STATUS="${SH_EX_SOFTWARE}"
	fi
	if test -n "${SH_BENCHMARK_PID}"; then
		kill -TERM "${SH_BENCHMARK_PID}" 2>/dev/null || :
		wait "${SH_BENCHMARK_PID}" 2>/dev/null || :
		SH_BENCHMARK_PID=
	fi
	exit "${SH_EXIT_STATUS}"
}

sh_wrk_run ()
{
	_arg_ratio="${1}"
	_var_cpulog="${SH_LOG_DIR}/_log-cpu-${SH_ARG_CFG}-${_arg_ratio}"
	_var_wrklog="${SH_LOG_DIR}/_log-wrk-${SH_ARG_CFG}-${_arg_ratio}"
	_var_conn="256"
	_var_thread="8"

	if test "${SH_BACKEND_TYPE}" = "thttpd"; then
		_var_conn="64"
		_var_thread="4"
	fi
	echo "--- rate-limit ${_arg_ratio} --------------------------------------------------"

	if command -v mpstat >/dev/null 2>&1; then
		mpstat -P ALL 1 "${SH_ARG_DURATION}" >"${_var_cpulog}" 2>/dev/null &
		SH_CPU_PID="${!}"
	fi

	set -- -c"${_var_conn}" -d"${SH_ARG_DURATION}" -t"${_var_thread}" --latency "http://localhost:10080/index.html?s=44"
	wrk "${@}" >"${_var_wrklog}" 2>&1 &
	SH_WRK_PID="${!}"
	if ! wait "${SH_WRK_PID}"; then
		SH_WRK_PID=
		cat "${_var_wrklog}"
		return 1
	fi
	SH_WRK_PID=
	cat "${_var_wrklog}"
	awk '
		/Non-2xx or 3xx responses:/ { bad = 1 }
		/^Requests\/sec:/ { if ($2 > 0) seen = 1 }
		END { exit (bad || !seen) }
	' "${_var_wrklog}" || return 1
	# One timeout is enough for wrk to print this line, so it only warns.
	grep -q "Socket errors:" "${_var_wrklog}" && \
		echo "${SH_NAME}: ${SH_ARG_CFG}/${_arg_ratio}: wrk reported socket errors; see ${_var_wrklog}" >&2
	kill -0 "${SH_HAPROXY_PID}" 2>/dev/null || return 1
	kill -0 "${SH_BACKEND_PID}" 2>/dev/null || return 1

	if test -n "${SH_CPU_PID}"; then
		wait "${SH_CPU_PID}" && \
			awk '/^Average:/ && $2 == "all" { printf "  system cpu: %.1f%% busy, %.1f%% idle (all cores)\n", 100 - $NF, $NF }' "${_var_cpulog}"
		SH_CPU_PID=
	fi
	echo "----------------------------------------------------------------------"
	echo
	return 0
}


while getopts b:d:e:hr: c; do
	case "${c}" in
	  b)	SH_ARG_BACKEND="${OPTARG}" ;;
	  d)	SH_ARG_DURATION="${OPTARG}" ;;
	  e)	SH_ARG_HAPROXY="${OPTARG}" ;;
	  h)	sh_usage; exit 0 ;;
	  r)	SH_ARG_RATE="${OPTARG}" ;;
	  \?)	sh_usage >&2; exit "${SH_EX_USAGE}" ;;
	esac
done
shift $((OPTIND - 1))
SH_ARG_CFG="${1:-}"
SH_ARG_DIR="${2:-}"
if test "${#}" -lt 1 -o "${#}" -gt 2; then
	sh_usage >&2
	exit "${SH_EX_USAGE}"
fi
if test -z "${SH_ARG_DIR}"; then
	test "${SH_ARG_CFG}" = "fe-be" && SH_ARG_DIR="fe" || SH_ARG_DIR="${SH_ARG_CFG}"
fi
# The backend of fe-be always runs from be, however that path is spelled.
if test "${SH_ARG_CFG}" = "fe-be" -a "${SH_ARG_DIR}" -ef "be"; then
	echo "${SH_NAME}: fe-be: dir names the frontend configuration, the backend always runs from be" >&2
	exit "${SH_EX_USAGE}"
fi
if ! awk -v duration="${SH_ARG_DURATION}" 'BEGIN { exit !(duration ~ /^[1-9][0-9]*$/) }'; then
	echo "${SH_NAME}: duration must be a positive integer" >&2
	exit "${SH_EX_USAGE}"
fi
for _loop_rate in ${SH_ARG_RATE}; do
	SH_RATE_SEEN="true"
	if ! awk -v rate="${_loop_rate}" '
		BEGIN {
			valid = (rate == "disabled" || rate == "off" || rate == "unsampled")
			numeric = (rate ~ /^[0-9]+([.][0-9]+)?$/ && rate >= 0 && rate <= 100)
			exit !(valid || numeric)
		}'; then
		echo "${SH_NAME}: invalid rate-limit ${_loop_rate}" >&2
		exit "${SH_EX_USAGE}"
	fi
done
if test "${SH_RATE_SEEN}" != "true"; then
	echo "${SH_NAME}: rate-limit list must not be empty" >&2
	exit "${SH_EX_USAGE}"
fi

if test ! -f "./run-scenario.py"; then
	echo "${SH_NAME}: run this script from the test directory" >&2
	exit "${SH_EX_USAGE}"
fi
command -v python3 >/dev/null 2>&1 || {
	echo "${SH_NAME}: python3: command not found" >&2
	exit "${SH_EX_UNAVAILABLE}"
}
test -z "${SH_ARG_HAPROXY}" && \
	SH_ARG_HAPROXY="../../haproxy/haproxy"
if test ! -f "${SH_ARG_HAPROXY}" -o ! -x "${SH_ARG_HAPROXY}"; then
	echo "${SH_NAME}: ${SH_ARG_HAPROXY}: HAProxy executable not found; build it or name it with -e" >&2
	exit "${SH_EX_NOINPUT}"
fi
if test -z "${OTEL_TEST_LOCK_FD:-}"; then
	set -- -b "${SH_ARG_BACKEND}" -d "${SH_ARG_DURATION}" -e "${SH_ARG_HAPROXY}" -r "${SH_ARG_RATE}" "${@}"
	exec python3 ./run-scenario.py --lock-command /bin/sh -u "${0}" "${@}"
fi

if test -n "${SH_ARG_BACKEND}" -a "${SH_ARG_BACKEND#*/}" = "${SH_ARG_BACKEND}"; then
	SH_ARG_BACKEND="$(command -v "${SH_ARG_BACKEND}" || echo "${SH_ARG_BACKEND}")"
fi
test -z "${SH_ARG_BACKEND}" && \
	SH_ARG_BACKEND="$(command -v haterm || :)"
test -z "${SH_ARG_BACKEND}" -a -x "../../haproxy/haterm" && \
	SH_ARG_BACKEND="$(realpath -L "../../haproxy/haterm")"
test -z "${SH_ARG_BACKEND}" && \
	SH_ARG_BACKEND="$(command -v thttpd || :)"
if test -z "${SH_ARG_BACKEND}" -o ! -x "${SH_ARG_BACKEND}"; then
	echo "${SH_NAME}: haterm/thttpd: executable not found (${SH_ARG_BACKEND})" >&2
	exit "${SH_EX_UNAVAILABLE}"
fi
command -v wrk >/dev/null 2>&1 || {
	echo "${SH_NAME}: wrk: command not found" >&2
	exit "${SH_EX_UNAVAILABLE}"
}
SH_BACKEND_PATH="${SH_ARG_BACKEND}"
SH_BACKEND_TYPE="${SH_ARG_BACKEND##*/}"
if test "${SH_BACKEND_TYPE}" != "haterm" -a "${SH_BACKEND_TYPE}" != "thttpd"; then
	echo "${SH_NAME}: ${SH_ARG_BACKEND}: the backend must be haterm or thttpd" >&2
	exit "${SH_EX_USAGE}"
fi
mkdir -p "${SH_LOG_DIR}" || exit "${SH_EX_CANTCREAT}"
trap 'sh_exit "Interrupted" "${SH_EX_SOFTWARE}"' HUP INT QUIT TERM

if test "${SH_ARG_CFG}" = "all"; then
	for _loop_cfg in sa cmp ctx fe-be full tcp updown; do
		/bin/sh -u "${0}" -b "${SH_ARG_BACKEND}" -d "${SH_ARG_DURATION}" -e "${SH_ARG_HAPROXY}" -r "${SH_ARG_RATE}" "${_loop_cfg}" &
		SH_BENCHMARK_PID="${!}"
		wait "${SH_BENCHMARK_PID}" || sh_exit "${_loop_cfg}: benchmark failed" "${SH_EX_SOFTWARE}"
		SH_BENCHMARK_PID=
	done
	sh_exit "" 0
fi

test -x "run-${SH_ARG_CFG}.sh" || sh_exit "run-${SH_ARG_CFG}.sh: executable not found" "${SH_EX_NOINPUT}"
sh_backup_check "${SH_ARG_DIR}" || sh_exit "Cannot back up configuration" "${SH_EX_NOINPUT}"
SH_BACKUP_ACTIVE="true"
sh_backup_make "${SH_ARG_DIR}" || sh_exit "Configuration backup failed" "${SH_EX_SOFTWARE}"

echo "Running speed test ${SH_ARG_CFG} (backend ${SH_BACKEND_TYPE}), start at $(date +"%F %T")"
exec 1>"${SH_LOG_DIR}/README-speed-${SH_ARG_CFG}"
echo "backend: ${SH_BACKEND_TYPE}"
echo
sh_backend_run || sh_exit "Origin startup failed; see ${SH_LOG_DIR}/_log-backend-${$}" "${SH_EX_SOFTWARE}"
for _loop_rate in ${SH_ARG_RATE}; do
	test "${SH_FIRST_RUN}" = "true" && SH_FIRST_RUN= || sleep 10
	sh_haproxy_run "${SH_ARG_CFG}" "${SH_ARG_DIR}" "${_loop_rate}" || \
		sh_exit "HAProxy startup failed (${_loop_rate}); see ${SH_HAPROXY_LOG}" "${SH_EX_SOFTWARE}"
	sh_wrk_run "${_loop_rate}" || sh_exit "${SH_ARG_CFG}/${_loop_rate}: load run failed" "${SH_EX_SOFTWARE}"
	sh_haproxy_stop "${_loop_rate}" || sh_exit "${SH_ARG_CFG}/${_loop_rate}: HAProxy failed" "${SH_EX_SOFTWARE}"
done
sh_exit "" 0
