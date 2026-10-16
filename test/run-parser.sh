#!/bin/sh
#
# Copyright 2026 HAProxy Technologies, Miroslav Zagorac <mzagorac@haproxy.com>
#
# Configuration parser test.  Every case is one 'haproxy -c' run over a
# generated OTel configuration file, checking the rules of
# README-implementation section 4.5 "Keyword Definition Rules".
#

SH_EX_USAGE=64
SH_EX_NOINPUT=66
SH_EX_UNAVAILABLE=69
SH_EX_SOFTWARE=70

       SH_NAME="$(basename "${0}" .sh)"
    SH_CONFDIR="${SH_NAME#run-}"
    SH_LOG_DIR="_logs"
SH_ARG_HAPROXY=
SH_ARG_TIMEOUT="10"
 SH_ARG_FILTER=
   SH_OPT_KEEP=
SH_OPT_KEEP_ALL=
SH_OPT_VERBOSE=
    SH_HAS_VARS=
    SH_HAS_YAML=
    SH_HAS_CLASS=
      SH_TMPDIR=
         SH_LOG=
   SH_CHILD_PID=
        SH_PASS=0
        SH_FAIL=0
        SH_SKIP=0

sh_usage ()
{
	echo
	echo "usage: ${SH_NAME}.sh [-k <pattern>] [-t <seconds>] [-x] [-X] [-v] [-h] [<haproxy>]"
	echo
	echo "  -k <pattern>  run cases whose name matches a basic regular expression"
	echo "  -t <seconds>  timeout for every probe and case (default: 10)"
	echo "  -x            keep the configuration file of every failed case"
	echo "  -X            keep the configuration file of every case"
	echo "  -v            show the alert text of every case"
	echo "  -h            show this help and exit"
	echo
}

sh_cleanup ()
{
	if test -n "${SH_CHILD_PID}"; then
		kill -USR1 "${SH_CHILD_PID}" 2>/dev/null || :
		wait "${SH_CHILD_PID}" 2>/dev/null || :
		SH_CHILD_PID=
	fi
	if test -n "${SH_TMPDIR}" -a -d "${SH_TMPDIR}"; then
		rm -rf "${SH_TMPDIR}"
	fi
}

sh_haproxy ()
{
	_arg_output="${1}"
	_arg_cfg="${2}"
	shift 2
	_var_start="$(date +%s)"
	OTEL_PARSER_CFG="${_arg_cfg}" timeout --foreground --signal=USR1 --kill-after=1 "${SH_ARG_TIMEOUT}" \
		"${SH_ARG_HAPROXY}" "${@}" >"${_arg_output}" 2>&1 &
	SH_CHILD_PID="${!}"
	wait "${SH_CHILD_PID}"
	_var_status="${?}"
	SH_CHILD_PID=
	# timeout sends its KILL a second past the limit; a KILL that lands
	# sooner came from elsewhere and stays a crash.
	if test "${_var_status}" -eq 137; then
		if test "$(($(date +%s) - _var_start))" -gt "${SH_ARG_TIMEOUT}"; then
			_var_status=124
		fi
	fi
	if test "${_var_status}" -eq 124; then
		echo "${SH_NAME}: HAProxy timed out after ${SH_ARG_TIMEOUT} seconds" >>"${_arg_output}"
	fi
	return "${_var_status}"
}

sh_probe_vars ()
{
	_var_cfg="${SH_TMPDIR}/_probe-vars.cfg"
	_var_out="${SH_TMPDIR}/_probe-vars.log"

	{
		echo "[parser]"
		echo "    otel-instrumentation parser-instr"
		echo "        config $(realpath -L "${SH_CONFDIR}/otel.yml")"
		echo "        scopes parser-scope"
		echo
		echo "    otel-scope parser-scope"
		echo "        span \"parser-span\" root"
		echo "            inject probectx use-vars"
		echo "        otel-event on-frontend-http-request"
	} >"${_var_cfg}"

	if sh_haproxy "${_var_out}" "${_var_cfg}" -c -f "${SH_CONFDIR}/haproxy.cfg"; then
		SH_HAS_VARS="true"
	elif test "${?}" -eq 124; then
		sed -e 's/^/       /' "${_var_out}" >&2
		return 1
	elif ! grep -q "invalid context storage type" "${_var_out}"; then
		echo "${SH_NAME}: cannot tell whether the executable takes 'use-vars'" >&2
		sed -e 's/^/       /' "${_var_out}" >&2

		return 1
	fi

	return 0
}

sh_probe_yaml ()
{
	_var_out="${SH_TMPDIR}/_probe-yaml.log"

	if ! sh_haproxy "${_var_out}" "" -vv; then
		echo "${SH_NAME}: cannot read the build options of the executable" >&2
		sed -e 's/^/       /' "${_var_out}" >&2

		return 1
	fi

	if ! grep -q "OpenTelemetry support" "${_var_out}"; then
		echo "${SH_NAME}: the executable carries no OTel filter" >&2

		return 1
	fi

	# The stand-in of dummy/ reports this C++ version and reads no YAML.
	grep -q "C++ version none" "${_var_out}" || SH_HAS_YAML="true"

	return 0
}

sh_probe_class ()
{
	_var_out="${SH_TMPDIR}/_probe-class.log"

	# HAProxy 3.4 and earlier declare their filters with the "filter"
	# keyword alone; the class list exists from 3.5 on, where the addon
	# registers the "otel" class and 'filter-config' declares an
	# instance of it.
	if ! sh_haproxy "${_var_out}" "" -vv; then
		echo "${SH_NAME}: cannot read the build options of the executable" >&2
		sed -e 's/^/       /' "${_var_out}" >&2

		return 1
	fi

	grep -q "Available filter classes" "${_var_out}" && SH_HAS_CLASS="true"

	return 0
}

sh_case_run ()
{
	_arg_name="${1}"
	_arg_want="${2}"
	_arg_match="${3}"
	_arg_mode="${4}"
	_arg_warn="${5}"
	_arg_nowarn="${6}"
	_arg_noalert="${7}"

	_var_cfg="${SH_TMPDIR}/cases/_case-${_arg_name}.cfg"
	_var_out="${SH_TMPDIR}/out.log"

	# The mode names the proxy configuration the case runs against.
	if test "${_arg_mode}" = "http"; then
		_var_proxy="${SH_CONFDIR}/haproxy.cfg"
	else
		_var_proxy="${SH_CONFDIR}/haproxy-${_arg_mode}.cfg"
	fi

	sh_haproxy "${_var_out}" "${_var_cfg}" -c -f "${_var_proxy}"
	_var_rc="${?}"

	grep '^\[ALERT\]' "${_var_out}" | grep -v \
		-e "error encountered while processing" \
		-e "Error(s) found in configuration file" \
		-e "Fatal errors found in configuration" >"${_var_out}.alert"
	grep '^\[WARNING\]' "${_var_out}" >"${_var_out}.warn"

	_var_mark="PASS"
	_var_note=

	# A timeout or crash fails the case whatever it expects.
	if test "${_var_rc}" -eq 124; then
		_var_mark="FAIL"
		_var_note="timed out after ${SH_ARG_TIMEOUT} seconds"
	elif test "${_var_rc}" -ge 128; then
		_var_mark="FAIL"
		_var_note="crashed, exit status ${_var_rc}"
	elif test "${_arg_want}" = "ok"; then
		if test "${_var_rc}" -ne 0; then
			_var_mark="FAIL"
			_var_note="rejected, want accepted"
		elif test -s "${_var_out}.alert"; then
			_var_mark="FAIL"
			_var_note="accepted with an alert"
		fi
	else
		if test "${_var_rc}" -eq 0; then
			_var_mark="FAIL"
			_var_note="accepted, want rejected"
		elif ! grep -q -e "${_arg_match}" "${_var_out}.alert"; then
			_var_mark="FAIL"
			_var_note="rejected, but not by '${_arg_match}'"
		fi
	fi

	# A case may also state which warning the run has to print, or not print.
	if test "${_var_mark}" = "PASS" -a -n "${_arg_warn}"; then
		if ! grep -q -e "${_arg_warn}" "${_var_out}.warn"; then
			_var_mark="FAIL"
			_var_note="no warning '${_arg_warn}'"
		fi
	fi
	if test "${_var_mark}" = "PASS" -a -n "${_arg_nowarn}"; then
		if grep -q -e "${_arg_nowarn}" "${_var_out}.warn"; then
			_var_mark="FAIL"
			_var_note="warned with '${_arg_nowarn}'"
		fi
	fi

	# A case may also name an alert that the run must not print.
	if test "${_var_mark}" = "PASS" -a -n "${_arg_noalert}"; then
		if grep -q -e "${_arg_noalert}" "${_var_out}.alert"; then
			_var_mark="FAIL"
			_var_note="alerted with '${_arg_noalert}'"
		fi
	fi

	# A mode of its own with no proxy configuration is a fault of the case:
	# without this the run would fall back to another proxy and pass.
	if test ! -f "${_var_proxy}"; then
		_var_mark="FAIL"
		_var_note="no proxy configuration '${_var_proxy}'"
	fi

	if test "${_var_mark}" = "PASS"; then
		SH_PASS=$((SH_PASS + 1))
	else
		SH_FAIL=$((SH_FAIL + 1))
	fi

	{
		echo "${_var_mark} [${_arg_name}] want ${_arg_want} ${_var_note}"
		sed -e 's/^/       /' "${_var_out}.alert" "${_var_out}.warn"
	} >>"${SH_LOG}"

	if test "${_var_mark}" = "FAIL" -o "${SH_OPT_VERBOSE}" = "true"; then
		echo "${_var_mark} [${_arg_name}] want ${_arg_want} ${_var_note}"
		sed -e 's/^/       /' "${_var_out}.alert" "${_var_out}.warn"
	else
		echo "${_var_mark} [${_arg_name}]"
	fi

	if test "${_var_mark}" = "FAIL" -a "${SH_OPT_KEEP}" = "true" -o "${SH_OPT_KEEP_ALL}" = "true"; then
		cp "${_var_cfg}" "${SH_LOG_DIR}/_case-${_arg_name}.cfg"

		if test "${_var_mark}" = "FAIL"; then
			echo "       kept ${SH_LOG_DIR}/_case-${_arg_name}.cfg"
		fi
	fi
}

while getopts hk:t:vxX c; do
	case "${c}" in
		h)  sh_usage
		    exit 0
		    ;;
		k)  SH_ARG_FILTER="${OPTARG}"
		    ;;
		t)  SH_ARG_TIMEOUT="${OPTARG}"
		    ;;
		v)  SH_OPT_VERBOSE="true"
		    ;;
		x)  SH_OPT_KEEP="true"
		    ;;
		X)  SH_OPT_KEEP_ALL="true"
		    ;;
		\?) sh_usage >&2
		    exit "${SH_EX_USAGE}"
		    ;;
	esac
done
shift $((OPTIND - 1))

if test "${#}" -gt 1; then
	echo "${SH_NAME}: too many arguments" >&2
	sh_usage >&2
	exit "${SH_EX_USAGE}"
fi

# grep keeps the basic regular expression semantics used to select cases.
if test -n "${SH_ARG_FILTER}"; then
	grep -e "${SH_ARG_FILTER}" /dev/null >/dev/null 2>&1
	if test "${?}" -gt 1; then
		echo "${SH_NAME}: invalid -k regular expression '${SH_ARG_FILTER}'" >&2
		sh_usage >&2
		exit "${SH_EX_USAGE}"
	fi
fi

if ! test "${SH_ARG_TIMEOUT}" -gt 0 2>/dev/null; then
	echo "${SH_NAME}: -t requires a positive integer number of seconds" >&2
	sh_usage >&2
	exit "${SH_EX_USAGE}"
fi

if ! timeout --foreground --signal=USR1 --kill-after=1 1 true >/dev/null 2>&1; then
	echo "${SH_NAME}: a timeout command that takes the GNU options is required" >&2
	exit "${SH_EX_UNAVAILABLE}"
fi

SH_ARG_HAPROXY="${1:-${PWD}/../../haproxy/haproxy}"

test -d "${SH_CONFDIR}" || {
	echo "${SH_NAME}: run this script from the test directory" >&2

	exit "${SH_EX_USAGE}"
}
test -x "${SH_ARG_HAPROXY}" || {
	echo "${SH_NAME}: ${SH_ARG_HAPROXY}: not an executable" >&2

	exit "${SH_EX_NOINPUT}"
}
SH_ARG_HAPROXY="$(realpath -L "${SH_ARG_HAPROXY}")"
mkdir -p "${SH_LOG_DIR}" || exit "${SH_EX_SOFTWARE}"

SH_TMPDIR="$(mktemp -d)" || exit "${SH_EX_SOFTWARE}"
SH_LOG="${SH_LOG_DIR}/_log-${SH_NAME}-$(date +%s)-${$}"

# A signal has to end the run: going on without the temporary directory would
# only fail every case that is left.
trap sh_cleanup EXIT
trap 'echo "${SH_NAME}: interrupted" >&2; exit "${SH_EX_SOFTWARE}"' HUP INT TERM

mkdir -p "${SH_TMPDIR}/cases" || exit "${SH_EX_SOFTWARE}"

{
	awk -f "${SH_CONFDIR}/gen.awk" "${SH_CONFDIR}/rules.tab" || exit "${SH_EX_SOFTWARE}"
	cat "${SH_CONFDIR}"/cases/*.cases
} >"${SH_TMPDIR}/records" || exit "${SH_EX_SOFTWARE}"

awk -f "${SH_CONFDIR}/build.awk" \
	-v yml="$(realpath -L "${SH_CONFDIR}/otel.yml")" \
	-v ymlbad="$(realpath -L "${SH_CONFDIR}/otel-invalid.yml")" \
	-v dir="${SH_TMPDIR}/cases" \
	-v idxfile="${SH_TMPDIR}/index" \
	"${SH_TMPDIR}/records" || exit "${SH_EX_SOFTWARE}"

if test -n "${SH_ARG_FILTER}"; then
	_var_count="$(cut -d'|' -f1 <"${SH_TMPDIR}/index" | grep -c -- "${SH_ARG_FILTER}")"
	if test "${_var_count}" -eq 0; then
		echo "${SH_NAME}: no cases match -k '${SH_ARG_FILTER}'" >&2
		sh_usage >&2
		exit "${SH_EX_USAGE}"
	fi
else
	_var_count="$(wc -l <"${SH_TMPDIR}/index")"
fi

#
# The 'use-vars' context storage exists only in an executable built with
# OTEL_USE_VARS=1, and the OTel configuration file is read only by one linked
# against the wrapper library, so the cases needing either are held against the
# build at hand.  The filter probe comes first, because without the filter the
# storage probe cannot tell what the executable takes.
#
sh_probe_yaml || exit "${SH_EX_SOFTWARE}"
sh_probe_vars || exit "${SH_EX_SOFTWARE}"
sh_probe_class || exit "${SH_EX_SOFTWARE}"

echo "executing: ${SH_ARG_HAPROXY}, ${_var_count} case(s)" >"${SH_LOG}"

while IFS='|' read -r _var_name _var_want _var_match _var_mode _var_kw _var_rule _var_warn _var_nowarn _var_noalert _var_need; do
	if test -n "${SH_ARG_FILTER}"; then
		echo "${_var_name}" | grep -q -- "${SH_ARG_FILTER}" || continue
	fi

	echo "${_var_kw}" >>"${SH_TMPDIR}/covered"

	# A case may name the rules.tab shapes it stands in for.
	if test "${_var_rule}" != "-"; then
		for _loop_rule in $(echo "${_var_rule}" | tr ',' ' '); do
			echo "${_var_kw}:${_loop_rule}" >>"${SH_TMPDIR}/covered"
		done
	fi

	# A case may ask for a build the executable at hand is not.
	_var_skip=
	if test "${_var_need}" = "vars" -a "${SH_HAS_VARS}" != "true"; then
		_var_skip="the executable does not take 'use-vars'"
	elif test "${_var_need}" = "yaml" -a "${SH_HAS_YAML}" != "true"; then
		_var_skip="the executable does not read the OTel configuration file"
	elif test "${_var_need}" = "class" -a "${SH_HAS_CLASS}" != "true"; then
		_var_skip="the executable declares no filter class"
	fi

	# The coverage reports count a skipped case, only its run is left out.
	if test -n "${_var_skip}"; then
		SH_SKIP=$((SH_SKIP + 1))

		echo "SKIP [${_var_name}] ${_var_skip}" >>"${SH_LOG}"
		echo "SKIP [${_var_name}]"

		continue
	fi

	sh_case_run "${_var_name}" "${_var_want}" "${_var_match}" "${_var_mode}" "${_var_warn}" "${_var_nowarn}" "${_var_noalert}"
done <"${SH_TMPDIR}/index"

echo
echo "keyword coverage:"

if test -n "${SH_ARG_FILTER}"; then
	echo "  skipped, the case set is filtered"
elif awk -f "${SH_CONFDIR}/cover.awk" ../include/parser.h "${SH_TMPDIR}/covered"; then
	echo "  every keyword of include/parser.h is covered"
else
	SH_FAIL=$((SH_FAIL + 1))
fi

echo
echo "rule coverage:"

if test -n "${SH_ARG_FILTER}"; then
	echo "  skipped, the case set is filtered"
elif awk -f "${SH_CONFDIR}/rules.awk" ../README-implementation "${SH_CONFDIR}/rules.tab" "${SH_TMPDIR}/covered"; then
	echo "  every keyword entry of section 4.5 is covered"
else
	SH_FAIL=$((SH_FAIL + 1))
fi

echo
echo "PASS ${SH_PASS}, FAIL ${SH_FAIL}, SKIP ${SH_SKIP}, log ${SH_LOG}"

test "${SH_FAIL}" -eq 0 || exit "${SH_EX_SOFTWARE}"

exit 0
