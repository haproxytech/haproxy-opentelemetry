/* SPDX-License-Identifier: GPL-2.0-or-later */

#ifndef _OTEL_FILTER_H_
#define _OTEL_FILTER_H_

#define FLT_OTEL_FMT_PFX            "'" FLT_OTEL_CLASS_NAME "' : "
#define FLT_OTEL_VAR_UUID           "sess", "otel", "uuid"
/* The prefix names the filter class; a message quotes the items it reports. */
#define FLT_OTEL_ALERT(f, ...)      ha_alert(FLT_OTEL_FMT_PFX f "\n", ##__VA_ARGS__)
#define FLT_OTEL_WARNING(f, ...)    ha_warning(FLT_OTEL_FMT_PFX f "\n", ##__VA_ARGS__)

#define FLT_OTEL_CONDITION_IF       "if"
#define FLT_OTEL_CONDITION_UNLESS   "unless"

/* The request analysers that run before a backend filter is attached. */
#define FLT_OTEL_AN_REQ_FE          (AN_REQ_INSPECT_FE | AN_REQ_WAIT_HTTP | AN_REQ_HTTP_BODY | \
                                     AN_REQ_HTTP_PROCESS_FE | AN_REQ_SWITCHING_RULES)

/* The request analysers HAProxy skips when the frontend is the backend. */
#define FLT_OTEL_AN_REQ_SAME_BE     (AN_REQ_INSPECT_BE | AN_REQ_HTTP_PROCESS_BE)

/* The frontend-phase analysers whose events never fire for a backend filter. */
#define FLT_OTEL_AN_REQ_FE_ONLY     (FLT_OTEL_AN_REQ_FE & ~AN_REQ_HTTP_BODY)

/* Whether the backend asks for the body itself, by option or by balance. */
#define FLT_OTEL_PROXY_WANTS_BODY(p) (((p)->options & PR_O_WREQ_BODY) || (((p)->lbprm.algo & BE_LB_ALGO) == BE_LB_ALGO_PH))

/* Return codes for OTel filter operations. */
enum FLT_OTEL_RET_enum {
	FLT_OTEL_RET_ERROR  = -1,
	FLT_OTEL_RET_WAIT   = 0,
	FLT_OTEL_RET_IGNORE = 0,
	FLT_OTEL_RET_OK     = 1,
};

/* The context name state leaves the signal with a usable configuration. */
#define FLT_OTEL_NSTATE_USABLE(s)   ((s) != OTELC_CTX_NAME_ABSENT)

/* Dump or iterate a named configuration list for debugging. */
#define FLT_OTEL_DBG_LIST(d,m,p,t,v,f)                               \
	do {                                                         \
		if (LIST_ISEMPTY(&((d)->m##s))) {                    \
			OTELC_DBG(DEBUG, p "- no " #m "s " t);       \
		} else {                                             \
			const struct flt_otel_conf_##m *v;           \
			                                             \
			OTELC_DBG(DEBUG, p "- " t " " #m "s: %s",    \
			          flt_otel_list_dump(&((d)->m##s))); \
			list_for_each_entry(v, &((d)->m##s), list)   \
				do { f; } while (0);                 \
		}                                                    \
	} while (0)


extern const char     *otel_flt_id;
extern uint64_t        flt_otel_drop_cnt;
extern struct flt_ops  flt_otel_ops;


/* Check whether the OTel filter is disabled for a stream. */
bool flt_otel_is_disabled(const struct filter *f FLT_OTEL_DBG_ARGS(, int event));

/* Handle a callback error and apply the instance's soft/hard error mode. */
int  flt_otel_return_int(const struct filter *f, char **err, int retval);

/* Validate a scope's fetches and conditions against a processing point. */
int  flt_otel_check_scope_loc(const struct flt_otel_conf *conf, const struct flt_otel_conf_scope *conf_scope, const struct proxy *p, uint where, const char *trigger);

#endif /* _OTEL_FILTER_H_ */

/*
 * Local variables:
 *  c-indent-level: 8
 *  c-basic-offset: 8
 * End:
 *
 * vi: noexpandtab shiftwidth=8 tabstop=8
 */
