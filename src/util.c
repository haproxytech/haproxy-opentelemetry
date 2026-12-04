/* SPDX-License-Identifier: GPL-2.0-or-later */

#include "../include/include.h"


/***
 * NAME
 *   flt_otel_conf_first - first filter configuration of a proxy
 *
 * SYNOPSIS
 *   struct flt_conf *flt_otel_conf_first(const struct proxy *px)
 *
 * ARGUMENTS
 *   px - proxy whose filter configurations are walked
 *
 * DESCRIPTION
 *   Returns the first filter configuration of the proxy <px>, whatever its
 *   filter class.  In the new filter mode, configurations belong to the proxy's
 *   filter instances; in legacy mode, they belong to its filter list.  Reads
 *   only the list for the proxy's active filter mode, leaving the caller to
 *   select the filter it needs.
 *
 * RETURN VALUE
 *   Returns the first filter configuration of <px>, or NULL when the proxy
 *   holds no filter.
 */
struct flt_conf *flt_otel_conf_first(const struct proxy *px)
{
#ifdef USE_OTEL_FILTER_CLASS
	struct filter_instance *inst;
#endif
	struct flt_conf        *retptr = NULL;

	OTELC_FUNC("%p", px);

#ifdef USE_OTEL_FILTER_CLASS
	if (flt_use_legacy_filter(px) != 0) {
		if (!LIST_ISEMPTY(&(px->filter_configs)))
			retptr = LIST_ELEM(px->filter_configs.n, struct flt_conf *, list);
	} else {
		list_for_each_entry(inst, &(px->filter_instances), global.list)
			if (inst->fconf != NULL) {
				retptr = inst->fconf;

				break;
			}
	}
#else
	if (!LIST_ISEMPTY(&(px->filter_configs)))
		retptr = LIST_ELEM(px->filter_configs.n, struct flt_conf *, list);
#endif

	OTELC_RETURN_PTR(retptr);
}


/***
 * NAME
 *   flt_otel_conf_next - next filter configuration of a proxy
 *
 * SYNOPSIS
 *   struct flt_conf *flt_otel_conf_next(const struct proxy *px, const struct flt_conf *fconf)
 *
 * ARGUMENTS
 *   px    - proxy whose filter configurations are walked
 *   fconf - filter configuration of <px> to step from, never NULL
 *
 * DESCRIPTION
 *   Returns the filter configuration following <fconf> in the proxy <px>,
 *   whatever the filter class, from the list flt_otel_conf_first() reads.
 *   A filter instance that produced no configuration is skipped.
 *
 * RETURN VALUE
 *   Returns the following filter configuration of <px>, or NULL when the end
 *   of the list is reached.
 */
struct flt_conf *flt_otel_conf_next(const struct proxy *px, const struct flt_conf *fconf)
{
#ifdef USE_OTEL_FILTER_CLASS
	struct filter_instance *inst;
	bool                    flag_found = false;
#endif
	struct flt_conf        *retptr = NULL;

	OTELC_FUNC("%p, %p", px, fconf);

#ifdef USE_OTEL_FILTER_CLASS
	if (flt_use_legacy_filter(px) != 0) {
		if (fconf->list.n != &(px->filter_configs))
			retptr = LIST_ELEM(fconf->list.n, struct flt_conf *, list);
	} else {
		list_for_each_entry(inst, &(px->filter_instances), global.list) {
			if (inst->fconf == fconf) {
				flag_found = true;
			}
			else if (flag_found && (inst->fconf != NULL)) {
				retptr = inst->fconf;

				break;
			}
		}
	}
#else
	if (fconf->list.n != &(px->filter_configs))
		retptr = LIST_ELEM(fconf->list.n, struct flt_conf *, list);
#endif

	OTELC_RETURN_PTR(retptr);
}


#ifdef DEBUG_OTEL

/***
 * NAME
 *   flt_otel_args_dump - debug configuration arguments dump
 *
 * SYNOPSIS
 *   void flt_otel_args_dump(const char **args)
 *
 * ARGUMENTS
 *   args - configuration line arguments array
 *
 * DESCRIPTION
 *   Dumps all configuration arguments to stderr.  Counts the number of valid
 *   arguments via flt_otel_args_count() and prints each one surrounded by
 *   single quotes.
 *
 * RETURN VALUE
 *   This function does not return a value.
 */
void flt_otel_args_dump(const char **args)
{
	int i, argc;

	argc = flt_otel_args_count(args);

	(void)fprintf(stderr, OTELC_DBG_FMT("args[%d]: { '%s' "), argc, args[0]);

	for (i = 1; i < argc; i++)
		(void)fprintf(stderr, "'%s' ", args[i]);

	(void)fprintf(stderr, "}\n");
}


/***
 * NAME
 *   flt_otel_filters_dump - debug OTel filter instances dump
 *
 * SYNOPSIS
 *   void flt_otel_filters_dump(void)
 *
 * ARGUMENTS
 *   This function takes no arguments.
 *
 * DESCRIPTION
 *   Dumps all OTel filter instances across all proxies.  Iterates the global
 *   proxy list, logging each proxy name and its associated OTel filter IDs.
 *
 * RETURN VALUE
 *   This function does not return a value.
 */
void flt_otel_filters_dump(void)
{
	struct flt_conf *fconf;
	struct proxy    *px;

	OTELC_FUNC("");

	FLT_OTEL_PROXIES_LIST_FOREACH(px) {
		OTELC_DBG(DEBUG, "proxy '%s'", px->id);

		FLT_OTEL_CONF_FOREACH(fconf, px)
			if (fconf->id == otel_flt_id) {
				struct flt_otel_conf *conf = fconf->conf;

				OTELC_DBG(DEBUG, "  OTEL filter '%s'", conf->id);
			}
	}

	OTELC_RETURN();
}


/***
 * NAME
 *   flt_otel_chn_label - channel direction label
 *
 * SYNOPSIS
 *   const char *flt_otel_chn_label(const struct channel *chn)
 *
 * ARGUMENTS
 *   chn - channel to identify
 *
 * DESCRIPTION
 *   Returns a human-readable label indicating the channel direction based on
 *   the CF_ISRESP flag.
 *
 * RETURN VALUE
 *   Returns "RESponse" for response channels, or "REQuest" for request
 *   channels.
 */
const char *flt_otel_chn_label(const struct channel *chn)
{
	return (chn == NULL) ? "-" : ((chn->flags & CF_ISRESP) ? "RESponse" : "REQuest");
}


/***
 * NAME
 *   flt_otel_pr_mode - proxy mode label
 *
 * SYNOPSIS
 *   const char *flt_otel_pr_mode(const struct stream *s)
 *
 * ARGUMENTS
 *   s - stream to check
 *
 * DESCRIPTION
 *   Returns a human-readable label indicating the proxy mode.  Uses the
 *   backend proxy if a backend is assigned, otherwise the frontend proxy.
 *
 * RETURN VALUE
 *   Returns "HTTP" for HTTP mode proxies, or "TCP" for TCP mode proxies.
 */
const char *flt_otel_pr_mode(const struct stream *s)
{
	struct proxy *px = (s->flags & SF_BE_ASSIGNED) ? s->be : strm_fe(s);

	return (px->mode == PR_MODE_HTTP) ? "HTTP" : "TCP";
}


/***
 * NAME
 *   flt_otel_stream_pos - stream position label
 *
 * SYNOPSIS
 *   const char *flt_otel_stream_pos(const struct stream *s)
 *
 * ARGUMENTS
 *   s - stream to check
 *
 * DESCRIPTION
 *   Returns a human-readable label indicating the stream position based on the
 *   SF_BE_ASSIGNED flag.
 *
 * RETURN VALUE
 *   Returns "backend" if a backend is assigned, or "frontend" otherwise.
 */
const char *flt_otel_stream_pos(const struct stream *s)
{
	return (s->flags & SF_BE_ASSIGNED) ? "backend" : "frontend";
}


/***
 * NAME
 *   flt_otel_type - filter type label
 *
 * SYNOPSIS
 *   const char *flt_otel_type(const struct filter *f)
 *
 * ARGUMENTS
 *   f - filter instance to check
 *
 * DESCRIPTION
 *   Returns a human-readable label indicating the filter type based on the
 *   FLT_FL_IS_BACKEND_FILTER flag.
 *
 * RETURN VALUE
 *   Returns "backend" for backend filters, or "frontend" for frontend filters.
 */
const char *flt_otel_type(const struct filter *f)
{
	return (f->flags & FLT_FL_IS_BACKEND_FILTER) ? "backend" : "frontend";
}


/***
 * NAME
 *   flt_otel_analyzer - analyzer bit name lookup
 *
 * SYNOPSIS
 *   const char *flt_otel_analyzer(uint an_bit)
 *
 * ARGUMENTS
 *   an_bit - the analyzer identifier bit
 *
 * DESCRIPTION
 *   Looks up the human-readable analyzer name for the given <an_bit> value from
 *   the flt_otel_event_data table.  If the bit is not found, a formatted error
 *   string is returned from a thread-local buffer.
 *
 * RETURN VALUE
 *   Returns the analyzer name string, or a formatted error message if the bit
 *   is invalid.
 */
const char *flt_otel_analyzer(uint an_bit)
{
	static THREAD_LOCAL char  retbuf[32];
	const char               *retptr = NULL;
	int                       i;

	for (i = 0; i < OTELC_TABLESIZE(flt_otel_event_data); i++)
		if (flt_otel_event_data[i].an_bit == an_bit) {
			retptr = flt_otel_event_data[i].an_name;

			break;
		}

	if (retptr == NULL)
		(void)snprintf(retbuf, sizeof(retbuf), "invalid an_bit: 0x%08x", an_bit);

	return (retptr == NULL) ? retbuf : retptr;
}


/***
 * NAME
 *   flt_otel_list_dump - debug list summary
 *
 * SYNOPSIS
 *   const char *flt_otel_list_dump(const struct list *head)
 *
 * ARGUMENTS
 *   head - list head to summarize
 *
 * DESCRIPTION
 *   Returns a concise summary string describing the state of a linked list.
 *   For NULL or empty lists, returns a descriptive label.  For single-element
 *   lists, returns the element pointer.  For multi-element lists, returns the
 *   first and last pointers along with the element count.  Uses a rotating
 *   thread-local buffer for the return value.
 *
 * RETURN VALUE
 *   Returns a pointer to a thread-local string describing the list.
 */
const char *flt_otel_list_dump(const struct list *head)
{
	FLT_OTEL_BUFFER_THR(retbuf, 16, 64, retptr);

	if ((head == NULL) || LIST_ISEMPTY(head)) {
		(void)strncpy(retptr, (head == NULL) ? "{ null list }" : "{ empty list }", sizeof(retbuf[0]));
	}
	else if (head->p == head->n) {
		(void)snprintf(retptr, sizeof(retbuf[0]), "{ %p * 1 }", head->p);
	}
	else {
		const struct list *ptr;
		size_t             count = 0;

		for (ptr = head->n; ptr != head; ptr = ptr->n, count++);

		(void)snprintf(retptr, sizeof(retbuf[0]), "{ %p %p %zu }", head->p, head->n, count);
	}

	return (retptr);
}

#endif /* DEBUG_OTEL */


/***
 * NAME
 *   flt_otel_args_count - argument count
 *
 * SYNOPSIS
 *   int flt_otel_args_count(const char **args)
 *
 * ARGUMENTS
 *   args - configuration line arguments array
 *
 * DESCRIPTION
 *   Counts the number of valid (non-NULL) arguments in <args>.  Scans up to
 *   MAX_LINE_ARGS entries, handling gaps from blank arguments by returning the
 *   index of the last valid argument incremented by one.
 *
 * RETURN VALUE
 *   Returns the number of valid arguments.
 */
int flt_otel_args_count(const char **args)
{
	int i, retval = 0;

	OTELC_FUNC("%p", args);

	if (args == NULL)
		OTELC_RETURN_INT(retval);

	/*
	 * It is possible that some arguments within the configuration line
	 * are not specified; that is, they are set to a blank string.
	 *
	 * For example:
	 *   keyword '' arg_2
	 *
	 * In that case the content of the args field will be like this:
	 *   args[0]:                  'keyword'
	 *   args[1]:                  NULL pointer
	 *   args[2]:                  'arg_2'
	 *   args[3 .. MAX_LINE_ARGS): NULL pointers
	 *
	 * The total number of arguments is the index of the last argument
	 * (increased by 1) that is not a NULL pointer.
	 */
	for (i = 0; i < MAX_LINE_ARGS; i++)
		if (FLT_OTEL_ARG_ISVALID(i))
			retval = i + 1;

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_args_concat - argument concatenation
 *
 * SYNOPSIS
 *   int flt_otel_args_concat(const char **args, int idx, int n, char **str)
 *
 * ARGUMENTS
 *   args - configuration line arguments array
 *   idx  - starting index for concatenation
 *   n    - maximum number of arguments to concatenate (0 means all)
 *   str  - indirect pointer to the result string
 *
 * DESCRIPTION
 *   Concatenates arguments starting from index <idx> into a single
 *   space-separated string.  The result is built via memprintf() into <*str>.
 *   NULL arguments within the range are treated as empty strings.
 *
 * RETURN VALUE
 *   Returns the number of concatenated arguments, or FLT_OTEL_RET_ERROR on
 *   failure.
 */
int flt_otel_args_concat(const char **args, int idx, int n, char **str)
{
	int i, argc;

	OTELC_FUNC("%p, %d, %d, %p:%p", args, idx, n, OTELC_DPTR_ARGS(str));

	if ((args == NULL) || (str == NULL))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	else if ((idx < 0) || (n < 0))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

	argc = (n == 0) ? flt_otel_args_count(args) : OTELC_MIN(flt_otel_args_count(args), idx + n);

	for (i = idx; i < argc; i++)
		(void)memprintf(str, "%s%s%s", (*str == NULL) ? "" : *str, (i == idx) ? "" : " ", (args[i] == NULL) ? "" : args[i]);

	OTELC_DBG(DEBUG, "args[%d, %d]: '%s'", idx, argc, (*str == NULL) ? "" : *str);

	OTELC_RETURN_INT((*str == NULL) ? FLT_OTEL_RET_ERROR : (i - idx));
}


/***
 * NAME
 *   flt_otel_flush_budget - remaining time of a telemetry flush budget
 *
 * SYNOPSIS
 *   int flt_otel_flush_budget(const struct timespec *deadline, struct timespec *timeout)
 *
 * ARGUMENTS
 *   deadline - the monotonic time at which the budget ends
 *   timeout  - the timeout to fill with the time left until <deadline>
 *
 * DESCRIPTION
 *   Sets <timeout> to the time remaining until <deadline>.  The flush that
 *   follows must be skipped once that moment has passed, because the SDK
 *   reads a non-positive timeout as no timeout at all and would then wait
 *   without limit.  This keeps a series of flushes within one budget however
 *   many signals and filter instances it visits.
 *
 * RETURN VALUE
 *   Returns 1 if at least one microsecond is left, 0 otherwise.
 */
int flt_otel_flush_budget(const struct timespec *deadline, struct timespec *timeout)
{
	struct timespec ts_now;

	OTELC_FUNC("%p, %p", deadline, timeout);

	(void)clock_gettime(CLOCK_MONOTONIC, &ts_now);

	timeout->tv_sec  = deadline->tv_sec - ts_now.tv_sec;
	timeout->tv_nsec = deadline->tv_nsec - ts_now.tv_nsec;

	if (timeout->tv_nsec < 0) {
		timeout->tv_sec--;
		timeout->tv_nsec += 1000000000L;
	}

	if (timeout->tv_sec < 0)
		OTELC_RETURN_INT(0);

	/* The wrapper truncates to microseconds and treats zero as no timeout. */
	OTELC_RETURN_INT(((timeout->tv_sec > 0) || (timeout->tv_nsec >= 1000)) ? 1 : 0);
}


/***
 * NAME
 *   flt_otel_str_escape - escapes the non-printable characters of a string
 *
 * SYNOPSIS
 *   const char *flt_otel_str_escape(char *dst, size_t size, const char *src)
 *
 * ARGUMENTS
 *   dst  - buffer that receives the escaped string
 *   size - size of the destination buffer, including the terminator
 *   src  - the string to escape
 *
 * DESCRIPTION
 *   Copies <src> to <dst>, replacing every byte outside the printable ASCII
 *   range with the HAProxy log form '#XX'.  A runtime error message may quote
 *   a sample value, and such a value carries whatever bytes the peer sent, so
 *   escaping keeps terminal control sequences and 8-bit data out of the logs.
 *   The result is always terminated and is truncated when it does not fit;
 *   an escape sequence is never split.
 *
 * RETURN VALUE
 *   Returns <dst>, or <src> if <dst> is unusable.
 */
const char *flt_otel_str_escape(char *dst, size_t size, const char *src)
{
	static const char hex[] = "0123456789ABCDEF";
	size_t            i;

	OTELC_FUNC("%p, %zu, \"%s\"", dst, size, OTELC_STR_ARG(src));

	if ((dst == NULL) || (size == 0))
		OTELC_RETURN_EX(src, const char *, "%p");
	else if (src == NULL)
		src = "";

	for (i = 0; *src != '\0'; src++)
		if ((*src >= 0x20) && (*src < 0x7f)) {
			if ((i + 1) >= size)
				break;

			dst[i++] = *src;
		} else {
			if ((i + 3) >= size)
				break;

			dst[i++] = '#';
			dst[i++] = hex[(uint8_t)(*src) >> 4];
			dst[i++] = hex[(uint8_t)(*src) & 0x0f];
		}

	dst[i] = '\0';

	OTELC_RETURN_EX(dst, const char *, "%p");
}


/*
 * Comparator for qsort: ascending order of doubles.  The strict ordering
 * keeps the comparison transitive, as qsort() requires; near-equal values
 * are handled separately by the boundary duplicate check.
 */
int flt_otel_qsort_compar_double(const void *p1, const void *p2)
{
	double a = *(const double *)p1;
	double b = *(const double *)p2;

	OTELC_FUNC("%p, %p", p1, p2);

	OTELC_RETURN_INT((a < b) ? -1 : ((a > b) ? 1 : 0));
}


/***
 * NAME
 *   flt_otel_strtod - string to double conversion with range check
 *
 * SYNOPSIS
 *   bool flt_otel_strtod(const char *nptr, double *value, double limit_min, double limit_max, char **err)
 *
 * ARGUMENTS
 *   nptr      - string to parse
 *   value     - pointer to store the parsed double result
 *   limit_min - minimum allowed value
 *   limit_max - maximum allowed value
 *   err       - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Parses the string <nptr> as a double-precision floating-point number.
 *   Validates that the entire string is consumed and that the result falls
 *   within the range [<limit_min>, <limit_max>].  On parse error or range
 *   violation, an error message is stored via <err>.
 *
 * RETURN VALUE
 *   Returns true on success, false on failure.
 */
bool flt_otel_strtod(const char *nptr, double *value, double limit_min, double limit_max, char **err)
{
	char *endptr = NULL;
	bool  retval = false;

	OTELC_FUNC("\"%s\", %p, %.2f, %.2f, %p:%p", OTELC_STR_ARG(nptr), value, limit_min, limit_max, OTELC_DPTR_ARGS(err));

	if (value == NULL)
		OTELC_RETURN_EX(retval, bool, "%hhu");

	errno = 0;

	*value = strtod(nptr, &endptr);
	if ((errno != 0) || OTELC_STR_IS_VALID(endptr))
		FLT_OTEL_ERR("'%s' : invalid value", nptr);
	else if (!OTELC_IN_RANGE(*value, limit_min, limit_max))
		FLT_OTEL_ERR("'%s' : value out of range [%.2f, %.2f]", nptr, limit_min, limit_max);
	else
		retval = true;

	OTELC_RETURN_EX(retval, bool, "%hhu");
}


/***
 * NAME
 *   flt_otel_strtoll - string to int64_t conversion with range check
 *
 * SYNOPSIS
 *   bool flt_otel_strtoll(const char *nptr, int64_t *value, int64_t limit_min, int64_t limit_max, char **err)
 *
 * ARGUMENTS
 *   nptr      - string to parse
 *   value     - pointer to store the parsed int64_t result
 *   limit_min - minimum allowed value
 *   limit_max - maximum allowed value
 *   err       - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Parses the string <nptr> as a 64-bit integer using base auto-detection.
 *   Validates that the entire string is consumed and that the result falls
 *   within the range [<limit_min>, <limit_max>].  On parse error or range
 *   violation, an error message is stored via <err>.
 *
 * RETURN VALUE
 *   Returns true on success, false on failure.
 */
bool flt_otel_strtoll(const char *nptr, int64_t *value, int64_t limit_min, int64_t limit_max, char **err)
{
	char *endptr = NULL;
	bool  retval = false;

	OTELC_FUNC("\"%s\", %p, %" PRId64 ", %" PRId64 ", %p:%p", OTELC_STR_ARG(nptr), value, limit_min, limit_max, OTELC_DPTR_ARGS(err));

	if (value == NULL)
		OTELC_RETURN_EX(retval, bool, "%hhu");

	errno = 0;

	*value = strtoll(nptr, &endptr, 0);
	if ((errno != 0) || OTELC_STR_IS_VALID(endptr))
		FLT_OTEL_ERR("'%s' : invalid value", nptr);
	else if (!OTELC_IN_RANGE(*value, limit_min, limit_max))
		FLT_OTEL_ERR("'%s' : value out of range [%" PRId64 ", %" PRId64 "]", nptr, limit_min, limit_max);
	else
		retval = true;

	OTELC_RETURN_EX(retval, bool, "%hhu");
}


/***
 * NAME
 *   flt_otel_sample_to_str - sample data to string conversion
 *
 * SYNOPSIS
 *   int flt_otel_sample_to_str(const struct sample_data *data, char *value, size_t size, char **err)
 *
 * ARGUMENTS
 *   data  - sample data to convert
 *   value - output buffer for the string representation
 *   size  - output buffer size
 *   err   - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Converts sample data to its string representation.  Handles bool, sint,
 *   IPv4, IPv6, str, and HTTP method types.  Boolean values are written as
 *   "0" or "1".  Integer values use snprintf().  IP addresses are converted
 *   via inet_ntop().  String values are copied directly.  HTTP methods are
 *   resolved to their standard string names; the HTTP_METH_OTHER type uses
 *   the method's raw string data.  Binary and unknown types produce an error.
 *
 * RETURN VALUE
 *   Returns the number of characters written to <value>,
 *   or FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_to_str(const struct sample_data *data, char *value, size_t size, char **err)
{
	int retval = FLT_OTEL_RET_ERROR;

	OTELC_FUNC("%p, %p, %zu, %p:%p", data, value, size, OTELC_DPTR_ARGS(err));

	if ((data == NULL) || (value == NULL) || (size == 0))
		OTELC_RETURN_INT(retval);

	*value = '\0';

	/* Convert the sample value to a string based on its type. */
	if (data->type == SMP_T_ANY) {
		FLT_OTEL_ERR_SMP_TYPE(data->type);
	}
	else if (data->type == SMP_T_BOOL) {
		if (size < 2) {
			FLT_OTEL_ERR_SMP_SIZE();
		} else {
			value[0] = data->u.sint ? '1' : '0';
			value[1] = '\0';

			retval = 1;
		}
	}
	else if (data->type == SMP_T_SINT) {
		retval = snprintf(value, size, "%lld", data->u.sint);
		if ((retval < 0) || ((size_t)retval >= size)) {
			FLT_OTEL_ERR_SMP_SIZE();

			retval = FLT_OTEL_RET_ERROR;
		}
	}
	else if (data->type == SMP_T_ADDR) {
		/* This type is never used to qualify a sample. */
	}
	else if (data->type == SMP_T_IPV4) {
		if (INET_ADDRSTRLEN > size)
			FLT_OTEL_ERR_SMP_SIZE();
		else if (inet_ntop(AF_INET, &(data->u.ipv4), value, INET_ADDRSTRLEN) == NULL)
			FLT_OTEL_ERR("invalid IPv4 address");
		else
			retval = strlen(value);
	}
	else if (data->type == SMP_T_IPV6) {
		if (INET6_ADDRSTRLEN > size)
			FLT_OTEL_ERR_SMP_SIZE();
		else if (inet_ntop(AF_INET6, &(data->u.ipv6), value, INET6_ADDRSTRLEN) == NULL)
			FLT_OTEL_ERR("invalid IPv6 address");
		else
			retval = strlen(value);
	}
	else if (data->type == SMP_T_STR) {
		if (data->u.str.data >= size) {
			FLT_OTEL_ERR_SMP_SIZE();
		}
		else if (data->u.str.data > 0) {
			retval = data->u.str.data;
			(void)memcpy(value, data->u.str.area, retval);
			value[retval] = '\0';
		}
		else {
			/*
			 * There is no content to add but we will still return
			 * the correct status.
			 */
			retval = 0;
		}
	}
	else if (data->type == SMP_T_BIN) {
		FLT_OTEL_ERR_SMP_TYPE(data->type);
	}
	else if (data->type != SMP_T_METH) {
		FLT_OTEL_ERR_SMP_TYPE(data->type);
	}
	else if (OTELC_IN_RANGE(data->u.meth.meth, HTTP_METH_OPTIONS, HTTP_METH_CONNECT)) {
#define FLT_OTEL_HTTP_METH_DEF(a)   { #a, FLT_OTEL_STR_SIZE(#a) },
		static const struct {
			const char *str;
			size_t      len;
		} http_meth_str[] = { FLT_OTEL_HTTP_METH_DEFINES };
#undef FLT_OTEL_HTTP_METH_DEF

		if (http_meth_str[data->u.meth.meth].len >= size) {
			FLT_OTEL_ERR_SMP_SIZE();
		} else {
			retval = http_meth_str[data->u.meth.meth].len;
			(void)memcpy(value, http_meth_str[data->u.meth.meth].str, retval + 1);
		}
	}
	else if (data->u.meth.meth == HTTP_METH_OTHER) {
		if (data->u.meth.str.data >= size) {
			FLT_OTEL_ERR_SMP_SIZE();
		} else {
			retval = data->u.meth.str.data;
			(void)memcpy(value, data->u.meth.str.area, retval);
			value[retval] = '\0';
		}
	}
	else {
		FLT_OTEL_ERR("invalid HTTP method");
	}

	if (retval != FLT_OTEL_RET_ERROR)
		OTELC_DBG(DEBUG, "sample value (%d): '%.*s' %d", data->type, retval, value, retval);

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_to_value - sample data to OTel value conversion
 *
 * SYNOPSIS
 *   int flt_otel_sample_to_value(const char *key, const struct sample_data *data, struct otelc_value *value, char **err)
 *
 * ARGUMENTS
 *   key   - sample key name (for debug output)
 *   data  - sample data to convert
 *   value - output OTel value structure
 *   err   - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Converts sample data to an otelc_value structure.  Boolean samples are
 *   stored as OTELC_VALUE_BOOL, integer samples as OTELC_VALUE_INT64.  All
 *   other types are converted to a string via flt_otel_sample_to_str() and
 *   stored as OTELC_VALUE_DATA with heap-allocated storage.  The <value>
 *   structure is cleared first, so its type tag is valid on every return.
 *
 * RETURN VALUE
 *   Returns the size of the converted value, or FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_to_value(const char *key, const struct sample_data *data, struct otelc_value *value, char **err)
{
	struct buffer *buffer;
	int            retval = FLT_OTEL_RET_ERROR;

	OTELC_FUNC("\"%s\", %p, %p, %p:%p", OTELC_STR_ARG(key), data, value, OTELC_DPTR_ARGS(err));

	if (value == NULL)
		OTELC_RETURN_INT(retval);

	/* Cleared here so that the type tag is valid on every return. */
	(void)memset(value, 0, sizeof(*value));

	if (data == NULL)
		OTELC_RETURN_INT(retval);

	/* Convert the sample value to an otelc_value based on its type. */
	if (data->type == SMP_T_BOOL) {
		value->u_type       = OTELC_VALUE_BOOL;
		value->u.value_bool = data->u.sint ? 1 : 0;

		retval = sizeof(value->u.value_bool);
	}
	else if (data->type == SMP_T_SINT) {
		value->u_type        = OTELC_VALUE_INT64;
		value->u.value_int64 = data->u.sint;

		retval = sizeof(value->u.value_int64);
	}
	else {
		buffer = flt_otel_trash_alloc(0, err);
		if (buffer != NULL) {
			retval = flt_otel_sample_to_str(data, buffer->area, buffer->size, err);
			if (retval != FLT_OTEL_RET_ERROR) {
				value->u.value_data = OTELC_STRNDUP(buffer->area, retval);
				if (value->u.value_data == NULL) {
					FLT_OTEL_ERR_NOMEM();

					retval = FLT_OTEL_RET_ERROR;
				} else {
					value->u_type = OTELC_VALUE_DATA;
				}
			}

			flt_otel_trash_free(&buffer);
		}
	}

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_add_event - span event attribute addition
 *
 * SYNOPSIS
 *   int flt_otel_sample_add_event(struct stream *s, struct filter *f, uint dir, struct list *events, struct flt_otel_conf_sample *sample, const struct otelc_value *value, char **err)
 *
 * ARGUMENTS
 *   s      - current stream
 *   f      - the filter instance
 *   dir    - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   events - list of span events (flt_otel_scope_data_event)
 *   sample - configured sample with event name and key
 *   value  - OTel value to add as an attribute, or NULL to hold the event
 *   err    - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Adds a sample value as a span event attribute.  Searches the existing
 *   events list for an event with a matching name; if not found, creates a new
 *   event entry with an initial attribute array of FLT_OTEL_ATTR_INIT_SIZE
 *   elements.  If the attribute array is full, it is grown by
 *   FLT_OTEL_ATTR_INC_SIZE elements.  The key-value pair is appended to the
 *   event's attribute array.  When the sample carries a 'time' expression it
 *   is evaluated, once per event, into the event's timestamp.  A 'time' that
 *   is not available yet marks the event as held back.  A NULL <value> holds
 *   the event back as well; it stands for a sample that is not available yet
 *   or for a line whose condition still misses data.
 *
 * RETURN VALUE
 *   Returns the attribute count for the event, or FLT_OTEL_RET_ERROR on
 *   failure.
 */
int flt_otel_sample_add_event(struct stream *s, struct filter *f, uint dir, struct list *events, struct flt_otel_conf_sample *sample, const struct otelc_value *value, char **err)
{
	struct flt_otel_scope_data_event *ptr, *event = NULL;
	struct otelc_kv                  *attr = NULL;
	bool                              flag_list_insert = 0;

	OTELC_FUNC("%p, %p, %u, %p, %p, %p, %p:%p", s, f, dir, events, sample, value, OTELC_DPTR_ARGS(err));

	if ((events == NULL) || (sample == NULL))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

	/*
	 * First try to find an event with the same name in the list of events,
	 * if it succeeds, new data is added to the event found.
	 */
	if (!LIST_ISEMPTY(events))
		list_for_each_entry(ptr, events, list)
			if (strcmp(ptr->name, OTELC_VALUE_STR(&(sample->extra))) == 0) {
				event = ptr;

				break;
			}

	/*
	 * If an event with the required name is not found, a new event is added
	 * to the list.  Initially, the number of attributes for the new event
	 * is set to FLT_OTEL_ATTR_INIT_SIZE.
	 */
	if (event == NULL) {
		event = OTELC_CALLOC(1, sizeof(*event));
		if (event == NULL)
			OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

		event->name = OTELC_STRDUP(OTELC_VALUE_STR(&(sample->extra)));
		event->attr = OTELC_CALLOC(FLT_OTEL_ATTR_INIT_SIZE, sizeof(*(event->attr)));
		event->cnt  = 0;
		event->size = FLT_OTEL_ATTR_INIT_SIZE;
		if ((event->name == NULL) || (event->attr == NULL)) {
			OTELC_SFREE(event->name);
			OTELC_SFREE(event->attr);
			OTELC_SFREE(event);

			OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
		}

		flag_list_insert = 1;

		OTELC_DBG(DEBUG, "scope event data initialized");
	}

	/* Without a value the event misses data and is held back whole. */
	if (value == NULL) {
		event->hold = true;

		if (flag_list_insert) {
			if (LIST_ISEMPTY(events))
				LIST_INIT(events);

			LIST_INSERT(events, &(event->list));
		}

		FLT_OTEL_DBG_SCOPE_DATA_EVENT("scope event ", *event);

		OTELC_RETURN_INT(event->cnt);
	}

	/*
	 * Evaluate the optional per-event timestamp the first time the event is
	 * seen; later attributes for the same event keep that timestamp.  A
	 * time that is not available yet holds the whole event back.
	 */
	if (!LIST_ISEMPTY(&(sample->time)) && !event->ts_set) {
		struct flt_otel_conf_sample *time_sample;
		int                          rc;

		time_sample = LIST_NEXT(&(sample->time), typeof(time_sample), list);

		rc = flt_otel_sample_eval_time(s, f, dir, time_sample, &(event->ts), err);
		if (rc == FLT_OTEL_RET_OK)
			event->ts_set = true;
		else if (rc == FLT_OTEL_RET_IGNORE)
			event->hold = true;
	}

	/*
	 * In case event attributes are added to an already existing event in
	 * the list, it is checked whether the number of attributes should be
	 * increased.  If necessary, it will be increased by the amount
	 * FLT_OTEL_ATTR_INC_SIZE.
	 */
	if (event->cnt == event->size) {
		typeof(event->attr) ptr = OTELC_REALLOC(event->attr, sizeof(*ptr) * (event->size + FLT_OTEL_ATTR_INC_SIZE));
		if (ptr == NULL)
			OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

		event->attr  = ptr;
		event->size += FLT_OTEL_ATTR_INC_SIZE;

		OTELC_DBG(DEBUG, "scope event data reallocated");
	}

	attr                 = event->attr + event->cnt++;
	attr->key            = sample->key;
	attr->key_is_dynamic = false;
	(void)memcpy(&(attr->value), value, sizeof(attr->value));

	if (flag_list_insert) {
		if (LIST_ISEMPTY(events))
			LIST_INIT(events);

		LIST_INSERT(events, &(event->list));
	}

	FLT_OTEL_DBG_SCOPE_DATA_EVENT("scope event ", *event);

	OTELC_RETURN_INT(event->cnt);
}


/***
 * NAME
 *   flt_otel_sample_set_status - span status setter
 *
 * SYNOPSIS
 *   static int flt_otel_sample_set_status(struct flt_otel_scope_data_status *status, struct flt_otel_conf_sample *sample, const struct otelc_value *value, char **err)
 *
 * ARGUMENTS
 *   status - span status structure to populate
 *   sample - configured sample with status code in extra data
 *   value  - OTel value for the status description
 *   err    - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Sets the span status code and description from sample data.  The status
 *   code is taken from the sample's extra field (an int32 value) and the
 *   description from <value>, which must be a string type.  A NULL-typed
 *   <value> denotes a status without a description and yields an empty
 *   description string, so a status may carry only its code.  A span
 *   holds a single status, so the caller applies only the first status
 *   whose condition holds; a repeated set here is refused as a safeguard.
 *
 * RETURN VALUE
 *   Returns 1 on success, or FLT_OTEL_RET_ERROR on failure.
 */
static int flt_otel_sample_set_status(struct flt_otel_scope_data_status *status, struct flt_otel_conf_sample *sample, const struct otelc_value *value, char **err)
{
	OTELC_FUNC("%p, %p, %p, %p:%p", status, sample, value, OTELC_DPTR_ARGS(err));

	if ((status == NULL) || (sample == NULL) || (value == NULL))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

	/*
	 * NOTE: the status structure is built afresh per span per scope run
	 * and only the first status whose condition holds is applied, so this
	 * is never reached twice; the guard is kept as a safeguard.
	 */
	if (status->description != NULL) {
		FLT_OTEL_ERR("'%s' : span status already set", sample->key);

		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	}
	else if ((value->u_type != OTELC_VALUE_STRING) && (value->u_type != OTELC_VALUE_DATA) && (value->u_type != OTELC_VALUE_NULL)) {
		FLT_OTEL_ERR("'%s' : status description must be a string value", sample->key);

		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	}

	status->code        = sample->extra.u.value_int32;
	status->description = OTELC_STRDUP((value->u_type == OTELC_VALUE_NULL) ? "" : OTELC_VALUE_STR(value));
	if (status->description == NULL) {
		FLT_OTEL_ERR_NOMEM();

		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	}

	OTELC_RETURN_INT(1);
}


/***
 * NAME
 *   flt_otel_sample_add_kv - key-value attribute addition
 *
 * SYNOPSIS
 *   int flt_otel_sample_add_kv(struct flt_otel_scope_data_kv *kv, const char *key, const struct otelc_value *value)
 *
 * ARGUMENTS
 *   kv    - key-value storage (attributes or baggage)
 *   key   - attribute or baggage key name
 *   value - OTel value to add
 *
 * DESCRIPTION
 *   Adds a sample value as a key-value attribute or baggage entry.  If the
 *   key-value array is not yet allocated, it is created with
 *   FLT_OTEL_ATTR_INIT_SIZE elements via otelc_kv_new().  When the array is
 *   full, it is grown by FLT_OTEL_ATTR_INC_SIZE elements.  The key-value pair
 *   is appended to the array.
 *
 * RETURN VALUE
 *   Returns the current element count, or FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_add_kv(struct flt_otel_scope_data_kv *kv, const char *key, const struct otelc_value *value)
{
	struct otelc_kv *attr = NULL;

	OTELC_FUNC("%p, \"%s\", %p", kv, OTELC_STR_ARG(key), value);

	if ((kv == NULL) || (key == NULL) || (value == NULL))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

	if (kv->attr == NULL) {
		kv->attr = otelc_kv_new(FLT_OTEL_ATTR_INIT_SIZE);
		if (kv->attr == NULL)
			OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

		kv->cnt  = 0;
		kv->size = FLT_OTEL_ATTR_INIT_SIZE;

		OTELC_DBG(DEBUG, "scope kv data initialized");
	}

	if (kv->cnt == kv->size) {
		typeof(kv->attr) ptr = OTELC_REALLOC(kv->attr, sizeof(*ptr) * (kv->size + FLT_OTEL_ATTR_INC_SIZE));
		if (ptr == NULL)
			OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

		kv->attr  = ptr;
		kv->size += FLT_OTEL_ATTR_INC_SIZE;

		OTELC_DBG(DEBUG, "scope kv data reallocated");
	}

	attr                 = kv->attr + kv->cnt++;
	attr->key            = (typeof(attr->key))key;
	attr->key_is_dynamic = false;
	(void)memcpy(&(attr->value), value, sizeof(attr->value));

	OTELC_RETURN_INT(kv->cnt);
}


/***
 * NAME
 *   flt_otel_sample_fetch - sample expression fetch
 *
 * SYNOPSIS
 *   int flt_otel_sample_fetch(struct stream *s, struct filter *f, uint dir, struct sample_expr *expr, struct sample *smp)
 *
 * ARGUMENTS
 *   s    - current stream
 *   f    - the filter instance
 *   dir  - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   expr - the sample expression to process
 *   smp  - the sample to fill, zeroed by the caller
 *
 * DESCRIPTION
 *   Processes <expr> into <smp> via sample_process(), as a final fetch unless
 *   <f> runs a partial 'otel-group' pass.  In such a pass a sample flagged
 *   SMP_F_MAY_CHANGE is not available yet when its fetch failed, or when it
 *   reads the channel data, which may still be incomplete.  A fetch such as
 *   date() or rand() carries that flag on every call and is used as it is.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_OK on success, FLT_OTEL_RET_IGNORE when the sample is
 *   not available yet, FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_fetch(struct stream *s, struct filter *f, uint dir, struct sample_expr *expr, struct sample *smp)
{
	int retval = FLT_OTEL_RET_OK;

	OTELC_FUNC("%p, %p, %u, %p, %p", s, f, dir, expr, smp);

	if (sample_process(s->be, s->sess, s, FLT_OTEL_SMP_OPT(f, dir), expr, smp) == NULL)
		retval = FLT_OTEL_RET_ERROR;

	/* Only a failed fetch or one reading channel data waits for more. */
	if (FLT_OTEL_RT_CTX(f->ctx)->flag_partial && ((smp->flags & SMP_F_MAY_CHANGE) != 0))
		if ((retval == FLT_OTEL_RET_ERROR) || ((expr->fetch->use & FLT_OTEL_SMP_USE_DATA) != 0))
			retval = FLT_OTEL_RET_IGNORE;

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_eval - sample expression evaluation
 *
 * SYNOPSIS
 *   int flt_otel_sample_eval(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, bool flag_native, struct otelc_value *value, char **err)
 *
 * ARGUMENTS
 *   s           - current stream
 *   f           - the filter instance
 *   dir         - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   sample      - configured sample definition
 *   flag_native - preserve native types for single-expression samples
 *   value       - evaluated result (caller-owned)
 *   err         - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Evaluates all sample expressions for a configured sample definition and
 *   stores the result in <value>.  Two evaluation paths are supported:
 *   log-format expressions (sample->lf_used) are evaluated via build_logline();
 *   bare sample expressions are fetched via flt_otel_sample_fetch().  A sample
 *   that is not available yet ends the evaluation and leaves <value> empty.
 *
 *   When <flag_native> is true and the sample has exactly one expression, the
 *   native HAProxy sample type is preserved via flt_otel_sample_to_value()
 *   (e.g. bool, int64).  Otherwise, all expression results are concatenated
 *   into a string (OTELC_VALUE_DATA), built in a trash buffer and then copied
 *   into an allocation of its own size.
 *
 *   On success, ownership of any dynamically allocated data within <value>
 *   (value->u.value_data for OTELC_VALUE_DATA) is transferred to the caller.
 *   On error, or when a sample is not available yet, no cleanup is required.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_OK on success, FLT_OTEL_RET_IGNORE when a sample is
 *   not available yet, FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_eval(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, bool flag_native, struct otelc_value *value, char **err)
{
	const struct flt_otel_conf_sample_expr *expr;
	struct sample                           smp;
	struct buffer                          *buffer = NULL;
	int                                     rc, retval = FLT_OTEL_RET_OK;

	OTELC_FUNC("%p, %p, %u, %p, %hhu, %p, %p:%p", s, f, dir, sample, flag_native, value, OTELC_DPTR_ARGS(err));

	FLT_OTEL_DBG_CONF_SAMPLE("sample ", sample);

	(void)memset(value, 0, sizeof(*value));

	/* Evaluate the sample: log-format path or expression list path. */
	if (sample->lf_used) {
		/*
		 * Log-format path: evaluate the log-format expression into a
		 * trash buffer.
		 */
		buffer = flt_otel_trash_alloc(0, err);
		if (buffer == NULL)
			retval = FLT_OTEL_RET_ERROR;
		else
			buffer->data = build_logline(s, buffer->area, buffer->size, &(sample->lf_expr));
	} else {
		list_for_each_entry(expr, &(sample->exprs), list) {
			FLT_OTEL_DBG_CONF_SAMPLE_EXPR("sample expression ", expr);

			(void)memset(&smp, 0, sizeof(smp));

			rc = flt_otel_sample_fetch(s, f, dir, expr->expr, &smp);

			/* A sample not available yet ends the evaluation. */
			if (rc == FLT_OTEL_RET_IGNORE) {
				OTELC_DBG(NOTICE, "sample '%s' not available yet", expr->fmt_expr);

				retval = FLT_OTEL_RET_IGNORE;

				break;
			}

			if (rc == FLT_OTEL_RET_OK) {
				OTELC_DBG(DEBUG, "data type %d: '%s'", smp.data.type, expr->fmt_expr);
			} else {
				OTELC_DBG(WARNING, "WARNING: failed to fetch sample '%s'", expr->fmt_expr);

				/*
				 * In case the fetch failed, we will set the result
				 * (sample) to an empty static string.
				 */
				(void)memset(&(smp.data), 0, sizeof(smp.data));
				smp.data.type       = SMP_T_STR;
				smp.data.u.str.area = "";
			}

			/*
			 * If we have only one expression to process, then the data
			 * type that is the result of the expression is converted to
			 * an equivalent data type (if possible) that is written to
			 * the tracer.
			 *
			 * If conversion is not possible, or if we have multiple
			 * expressions to process, then the result is converted to
			 * a string and as such sent to the tracer.
			 */
			if ((sample->num_exprs == 1) && flag_native) {
				if (flt_otel_sample_to_value(sample->key, &(smp.data), value, err) == FLT_OTEL_RET_ERROR) {
					retval = FLT_OTEL_RET_ERROR;

					break;
				}
			} else {
				if (buffer == NULL) {
					buffer = flt_otel_trash_alloc(0, err);
					if (buffer == NULL) {
						retval = FLT_OTEL_RET_ERROR;

						break;
					}
				}

				rc = flt_otel_sample_to_str(&(smp.data), buffer->area + buffer->data, buffer->size - buffer->data, err);
				if (rc == FLT_OTEL_RET_ERROR) {
					retval = FLT_OTEL_RET_ERROR;

					break;
				}

				buffer->data += rc;
			}
		}
	}

	/* The trash buffer content becomes a value of exactly its size. */
	if ((retval == FLT_OTEL_RET_OK) && (buffer != NULL)) {
		value->u.value_data = OTELC_STRNDUP(buffer->area, buffer->data);
		if (value->u.value_data == NULL) {
			FLT_OTEL_ERR_NOMEM();

			retval = FLT_OTEL_RET_ERROR;
		} else {
			value->u_type = OTELC_VALUE_DATA;
		}
	}

	flt_otel_trash_free(&buffer);

	/* On error, free any dynamically allocated value data. */
	if (retval == FLT_OTEL_RET_ERROR) {
		if (value->u_type == OTELC_VALUE_DATA)
			OTELC_SFREE(value->u.value_data);

		(void)memset(value, 0, sizeof(*value));
	}

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_eval_time - 'time' sample expression evaluation
 *
 * SYNOPSIS
 *   int flt_otel_sample_eval_time(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct timespec *ts, char **err)
 *
 * ARGUMENTS
 *   s      - current stream
 *   f      - the filter instance
 *   dir    - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   sample - configured 'time' sample, with the time unit in its extra data
 *   ts     - destination timestamp, filled only on success
 *   err    - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Evaluates the 'time' <sample> expression and converts the resulting numeric
 *   value into a struct timespec according to the unit stored in the sample's
 *   extra data (FLT_OTEL_TIME_UNIT_S/MS/US/NS).  A value returned as a string
 *   is parsed numerically; a non-numeric or negative value is rejected and
 *   leaves <ts> untouched so the caller keeps its default.  A sample that is
 *   not available yet leaves <ts> untouched as well.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_OK when <ts> was filled with a valid timestamp,
 *   FLT_OTEL_RET_IGNORE when the sample is not available yet,
 *   FLT_OTEL_RET_ERROR otherwise.
 */
int flt_otel_sample_eval_time(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct timespec *ts, char **err)
{
	struct otelc_value value;
	int                rc, retval = FLT_OTEL_RET_ERROR;

	OTELC_FUNC("%p, %p, %u, %p, %p, %p:%p", s, f, dir, sample, ts, OTELC_DPTR_ARGS(err));

	rc = flt_otel_sample_eval(s, f, dir, sample, true, &value, err);

	/* A sample that is not available yet is not a rejected value. */
	if (rc == FLT_OTEL_RET_IGNORE)
		OTELC_RETURN_INT(rc);

	if (rc == FLT_OTEL_RET_OK) {
		/*
		 * Convert the evaluated value to int64.  A failed sample fetch
		 * arrives here as an empty string; that, and any non-numeric
		 * value, is rejected, so the caller keeps the span timestamp.
		 */
		if (value.u_type == OTELC_VALUE_DATA)
			if (!OTELC_STR_IS_VALID((const char *)value.u.value_data) ||
			    (otelc_value_strtonum(&value, OTELC_VALUE_INT64) == OTELC_RET_ERROR)) {
				OTELC_DBG(WARNING, "WARNING: 'time' value not numeric");

				OTELC_SFREE(value.u.value_data);
				value.u_type = OTELC_VALUE_NULL;
			}

		/*
		 * A negative value would produce a malformed timespec (a
		 * sub-second unit yields a negative tv_nsec), so ignore it.
		 */
		if ((value.u_type == OTELC_VALUE_INT64) && (value.u.value_int64 < 0)) {
			OTELC_DBG(WARNING, "WARNING: 'time' value is negative");

			value.u_type = OTELC_VALUE_NULL;
		}

		if (value.u_type == OTELC_VALUE_INT64) {
			int64_t ts_value = value.u.value_int64;
			int32_t ts_unit  = sample->extra.u.value_int32;

			if (ts_unit == FLT_OTEL_TIME_UNIT_MS) {
				ts->tv_sec  = ts_value / 1000;
				ts->tv_nsec = (ts_value % 1000) * 1000000L;
			}
			else if (ts_unit == FLT_OTEL_TIME_UNIT_US) {
				ts->tv_sec  = ts_value / 1000000;
				ts->tv_nsec = (ts_value % 1000000) * 1000L;
			}
			else if (ts_unit == FLT_OTEL_TIME_UNIT_NS) {
				ts->tv_sec  = ts_value / 1000000000;
				ts->tv_nsec = ts_value % 1000000000;
			}
			else {
				ts->tv_sec  = ts_value;
				ts->tv_nsec = 0;
			}

			retval = FLT_OTEL_RET_OK;
		}
	}

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_add - top-level sample evaluator and dispatcher
 *
 * SYNOPSIS
 *   int flt_otel_sample_add(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct flt_otel_scope_data *data, int type, char **err)
 *
 * ARGUMENTS
 *   s      - current stream
 *   f      - the filter instance
 *   dir    - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   sample - configured sample definition
 *   data   - scope data to populate
 *   type   - sample type (FLT_OTEL_EVENT_SAMPLE_*)
 *   err    - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Evaluates all sample expressions for a configured sample definition via
 *   flt_otel_sample_eval(), then dispatches the result to the appropriate
 *   handler: flt_otel_sample_add_kv() for attributes and baggage,
 *   flt_otel_sample_add_event() for events, or flt_otel_sample_set_status()
 *   for status.  A baggage pair whose sample produced an empty value is left
 *   out: the wrapper refuses such a value and drops the pairs of the span it
 *   has already set along with it.  A sample that is not available yet is
 *   left out as well, and the event it belongs to is held back.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_ERROR on failure, FLT_OTEL_RET_IGNORE when the sample
 *   is not available yet, or a non-negative value from the dispatched handler
 *   on success.
 */
int flt_otel_sample_add(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct flt_otel_scope_data *data, int type, char **err)
{
	struct otelc_value value;
	bool               flag_native;
	int                retval;

	OTELC_FUNC("%p, %p, %u, %p, %p, %d, %p:%p", s, f, dir, sample, data, type, OTELC_DPTR_ARGS(err));

	flag_native = ((type == FLT_OTEL_EVENT_SAMPLE_ATTRIBUTE) || (type == FLT_OTEL_EVENT_SAMPLE_EVENT));
	retval = flt_otel_sample_eval(s, f, dir, sample, flag_native, &value, err);

	/* Dispatch the evaluated value to the appropriate collection. */
	if ((retval == FLT_OTEL_RET_IGNORE) && (type == FLT_OTEL_EVENT_SAMPLE_EVENT)) {
		/* A sample that is not available yet holds its event back. */
		if (flt_otel_sample_add_event(s, f, dir, &(data->events), sample, NULL, err) == FLT_OTEL_RET_ERROR) {
			FLT_OTEL_ERR_NOMEM();

			retval = FLT_OTEL_RET_ERROR;
		}
	}
	else if (retval != FLT_OTEL_RET_OK) {
		/* Do nothing. */
	}
	else if (type == FLT_OTEL_EVENT_SAMPLE_ATTRIBUTE) {
		retval = flt_otel_sample_add_kv(&(data->attributes), sample->key, &value);
		if (retval == FLT_OTEL_RET_ERROR)
			FLT_OTEL_ERR_NOMEM();
	}
	else if (type == FLT_OTEL_EVENT_SAMPLE_EVENT) {
		retval = flt_otel_sample_add_event(s, f, dir, &(data->events), sample, &value, err);
		if (retval == FLT_OTEL_RET_ERROR)
			FLT_OTEL_ERR_NOMEM();
	}
	else if (type == FLT_OTEL_EVENT_SAMPLE_BAGGAGE) {
		/*
		 * The wrapper takes the baggage of a span in one call and
		 * stops at the first empty value, losing the pairs it has
		 * already set, so a sample that yielded nothing is left out
		 * here instead.
		 */
		if (!OTELC_STR_IS_VALID(OTELC_VALUE_STR(&value))) {
			OTELC_DBG(WARNING, "WARNING: empty baggage value, key '%s' left out", sample->key);

			OTELC_SFREE(value.u.value_data);
			(void)memset(&value, 0, sizeof(value));

			retval = FLT_OTEL_RET_OK;
		} else {
			retval = flt_otel_sample_add_kv(&(data->baggage), sample->key, &value);
			if (retval == FLT_OTEL_RET_ERROR)
				FLT_OTEL_ERR_NOMEM();
		}
	}
	else if (type == FLT_OTEL_EVENT_SAMPLE_STATUS) {
		retval = flt_otel_sample_set_status(&(data->status), sample, &value, err);
	}
	else {
		FLT_OTEL_ERR("invalid event sample type %d", type);

		retval = FLT_OTEL_RET_ERROR;
	}

	/*
	 * Free dynamically allocated value data that was not transferred to
	 * a key-value array.  For ATTRIBUTE, EVENT, and BAGGAGE, the value
	 * pointer is shallow-copied into the kv array on success and will be
	 * freed by otelc_kv_destroy().  For STATUS, the handler creates its
	 * own copy, so the original must be freed.  On any error, no handler
	 * consumed the value.
	 */
	if ((retval != FLT_OTEL_RET_ERROR) && (type != FLT_OTEL_EVENT_SAMPLE_STATUS))
		/* Do nothing. */;
	else if (value.u_type == OTELC_VALUE_DATA)
		OTELC_SFREE(value.u.value_data);

	flt_otel_scope_data_dump(data);

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_baggage_value - W3C baggage carrier value lookup
 *
 * SYNOPSIS
 *   static int flt_otel_baggage_value(const char *baggage, const char *key, char *value, size_t size)
 *
 * ARGUMENTS
 *   baggage - the raw W3C baggage carrier string
 *   key     - the baggage entry name to look up
 *   value   - output buffer for the matched value
 *   size    - output buffer size
 *
 * DESCRIPTION
 *   Scans the comma-separated W3C <baggage> carrier for an entry whose name
 *   matches <key> and copies its value into <value>.  Surrounding spaces are
 *   trimmed and any ';'-delimited properties are dropped.  The value is copied
 *   as received; the caller is responsible for any percent-decoding.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_OK if the key was found, FLT_OTEL_RET_ERROR otherwise.
 */
static int flt_otel_baggage_value(const char *baggage, const char *key, char *value, size_t size)
{
	const char *p;
	size_t      key_len;

	OTELC_FUNC("\"%s\", \"%s\", %p, %zu", OTELC_STR_ARG(baggage), OTELC_STR_ARG(key), value, size);

	if ((baggage == NULL) || (key == NULL))
		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);

	key_len = strlen(key);

	for (p = baggage; *p != '\0'; ) {
		const char *eq, *end;

		/* Skip the leading spaces of this list member. */
		while ((*p == ' ') || (*p == '\t'))
			p++;

		end = strchr(p, ',');
		if (end == NULL)
			end = p + strlen(p);

		eq = memchr(p, '=', end - p);
		if (eq != NULL) {
			size_t klen = eq - p;

			/* Trim the trailing spaces of the entry name. */
			while ((klen > 0) && ((p[klen - 1] == ' ') || (p[klen - 1] == '\t')))
				klen--;

			if ((klen == key_len) && (strncmp(p, key, key_len) == 0)) {
				const char *vstart = eq + 1, *vend;
				size_t      vlen;

				/* The value ends at the ';' properties or at the ','. */
				vend = memchr(vstart, ';', end - vstart);
				if (vend == NULL)
					vend = end;

				while ((vstart < vend) && ((*vstart == ' ') || (*vstart == '\t')))
					vstart++;
				while ((vend > vstart) && ((vend[-1] == ' ') || (vend[-1] == '\t')))
					vend--;

				vlen = vend - vstart;
				if (vlen >= size)
					vlen = size - 1;
				(void)memcpy(value, vstart, vlen);
				value[vlen] = '\0';

				OTELC_RETURN_INT(FLT_OTEL_RET_OK);
			}
		}

		p = (*end == ',') ? (end + 1) : end;
	}

	OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
}


/***
 * NAME
 *   flt_otel_ctx_field_to_str - OTel span/context field to string
 *
 * SYNOPSIS
 *   int flt_otel_ctx_field_to_str(const struct otelc_span *span, const struct otelc_span_context *context, const char *baggage, int field, const char *field_key, char *value, size_t size, char **err)
 *
 * ARGUMENTS
 *   span      - the referenced span, or NULL
 *   context   - the referenced span context, or NULL
 *   baggage   - the retained inbound baggage carrier, or NULL
 *   field     - the requested field (FLT_OTEL_VAR_FIELD_*)
 *   field_key - the baggage or tracestate key, or NULL
 *   value     - output buffer for the rendered field
 *   size      - output buffer size
 *   err       - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Renders the requested <field> of the referenced <span> or <context> as a
 *   string in <value>.  Exactly one of <span> or <context> is expected.  The
 *   trace and span identifiers are emitted as lowercase hexadecimal and the
 *   'traceparent' field as the W3C '00-<trace>-<span>-<flags>' string.  The
 *   'tracestate' field is only available for a context reference.  A keyed
 *   'baggage' reads one entry (from the span when outbound, or from the
 *   retained <baggage> carrier when inbound); a keyless 'baggage' yields the
 *   whole carrier.  A field that cannot be resolved yields an empty string
 *   rather than an error.
 *
 * RETURN VALUE
 *   Returns FLT_OTEL_RET_OK on success, FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_ctx_field_to_str(const struct otelc_span *span, const struct otelc_span_context *context, const char *baggage, int field, const char *field_key, char *value, size_t size, char **err)
{
	uint8_t span_id[OTELC_SPAN_ID_SIZE], trace_id[OTELC_TRACE_ID_SIZE];
	uint8_t trace_flags = 0;
	int     rc = OTELC_RET_ERROR, retval = FLT_OTEL_RET_OK;

	OTELC_FUNC("%p, %p, \"%s\", %d, \"%s\", %p, %zu, %p:%p", span, context, OTELC_STR_ARG(baggage), field, OTELC_STR_ARG(field_key), value, size, OTELC_DPTR_ARGS(err));

	if (size == 0) {
		FLT_OTEL_ERR("no output buffer");

		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	}

	value[0] = '\0';

	/* Resolve the binary identifiers up front; several fields derive from them. */
	if (context != NULL)
		rc = OTELC_OPS(context, get_id, span_id, sizeof(span_id), trace_id, sizeof(trace_id), &trace_flags);
	else if (span != NULL)
		rc = OTELC_OPS(span, get_id, span_id, sizeof(span_id), trace_id, sizeof(trace_id), &trace_flags);
	else {
		FLT_OTEL_ERR("no span or context reference");

		OTELC_RETURN_INT(FLT_OTEL_RET_ERROR);
	}

	if (field == FLT_OTEL_VAR_FIELD_TRACE_ID) {
		if (rc == OTELC_RET_OK)
			(void)snprintf(value, size, "%s", otelc_strhex(trace_id, sizeof(trace_id)));
	}
	else if (field == FLT_OTEL_VAR_FIELD_SPAN_ID) {
		if (rc == OTELC_RET_OK)
			(void)snprintf(value, size, "%s", otelc_strhex(span_id, sizeof(span_id)));
	}
	else if (field == FLT_OTEL_VAR_FIELD_TRACE_FLAGS) {
		if (rc == OTELC_RET_OK)
			(void)snprintf(value, size, "%s", otelc_strhex(&trace_flags, 1));
	}
	else if (field == FLT_OTEL_VAR_FIELD_TRACEPARENT) {
		if (rc == OTELC_RET_OK) {
			char tid[OTELC_TRACE_ID_SIZE * 2 + 1], sid[OTELC_SPAN_ID_SIZE * 2 + 1], flags[2 + 1];

			/*
			 * otelc_strhex() uses a single thread-local buffer, so
			 * each identifier is copied out before the next call.
			 */
			(void)snprintf(tid, sizeof(tid), "%s", otelc_strhex(trace_id, sizeof(trace_id)));
			(void)snprintf(sid, sizeof(sid), "%s", otelc_strhex(span_id, sizeof(span_id)));
			(void)snprintf(flags, sizeof(flags), "%s", otelc_strhex(&trace_flags, 1));
			(void)snprintf(value, size, "00-%s-%s-%s", tid, sid, flags);
		}
	}
	else if ((field == FLT_OTEL_VAR_FIELD_SAMPLED) || (field == FLT_OTEL_VAR_FIELD_VALID) || (field == FLT_OTEL_VAR_FIELD_REMOTE)) {
		int flag;

		if (field == FLT_OTEL_VAR_FIELD_SAMPLED)
			flag = (context != NULL) ? (OTELC_OPS(context, is_sampled) > 0) : ((trace_flags & 0x01) != 0);
		else if (field == FLT_OTEL_VAR_FIELD_VALID)
			flag = (context != NULL) ? (OTELC_OPS(context, is_valid) > 0) : (rc == OTELC_RET_OK);
		else
			flag = (context != NULL) ? (OTELC_OPS(context, is_remote) > 0) : 0;

		(void)snprintf(value, size, "%s", flag ? "1" : "0");
	}
	else if (field == FLT_OTEL_VAR_FIELD_TRACESTATE) {
		if (context == NULL)
			OTELC_DBG(WARNING, "WARNING: tracestate is only available for a context reference");
		else if (field_key != NULL) {
			if (OTELC_OPS(context, trace_state_get, field_key, value, size) == OTELC_RET_ERROR)
				value[0] = '\0';
		}
		else if (OTELC_OPS(context, trace_state_header, value, size) == OTELC_RET_ERROR)
			value[0] = '\0';
	}
	else if (field == FLT_OTEL_VAR_FIELD_BAGGAGE) {
		if (field_key != NULL) {
			/* A single named baggage entry. */
			if (span != NULL) {
				char *baggage_value = OTELC_OPS(span, get_baggage, field_key);

				if (baggage_value != NULL) {
					(void)snprintf(value, size, "%s", baggage_value);

					OTELC_FREE(baggage_value);
				}
			}
			else if (baggage != NULL) {
				if (flt_otel_baggage_value(baggage, field_key, value, size) == FLT_OTEL_RET_OK)
					(void)url_decode(value, 0);
			}
		}
		else if (baggage != NULL) {
			/* The whole inbound baggage carrier. */
			(void)snprintf(value, size, "%s", baggage);
		}
		else if (span != NULL) {
			/* The whole outbound baggage carrier, serialized via injection. */
			struct otelc_text_map_writer  writer;
			struct otelc_text_map        *text_map = NULL;
			size_t                        i;

			if (flt_otel_inject_text_map(span, &writer) != FLT_OTEL_RET_ERROR) {
				text_map = &(writer.text_map);

				/* The propagator writes a lower case key. */
				for (i = 0; i < text_map->count; i++)
					if (strcmp(text_map->key[i], FLT_OTEL_BAGGAGE_HEADER) == 0) {
						(void)snprintf(value, size, "%s", text_map->value[i]);

						break;
					}

				otelc_text_map_destroy(&text_map);
			}
		}
	}
	else {
		FLT_OTEL_ERR("unknown context field %d", field);

		retval = FLT_OTEL_RET_ERROR;
	}

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_sample_add_attr - sample evaluation into a key-value array
 *
 * SYNOPSIS
 *   int flt_otel_sample_add_attr(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct flt_otel_scope_data_kv *kv, char **err)
 *
 * ARGUMENTS
 *   s      - current stream
 *   f      - the filter instance
 *   dir    - the sample fetch direction (SMP_OPT_DIR_REQ/RES)
 *   sample - configured sample definition to evaluate
 *   kv     - destination key-value array
 *   err    - indirect pointer to error message string
 *
 * DESCRIPTION
 *   Evaluates <sample>, preserving the native type for a single expression,
 *   and appends the result to <kv> under the sample key.  Used for attributes
 *   that are not held in the scope data directly, such as span link
 *   attributes.  On a storage failure the evaluated value is released.  A
 *   sample that is not available yet appends nothing.
 *
 * RETURN VALUE
 *   Returns the key-value count on success, FLT_OTEL_RET_IGNORE when the sample
 *   is not available yet, or FLT_OTEL_RET_ERROR on failure.
 */
int flt_otel_sample_add_attr(struct stream *s, struct filter *f, uint dir, struct flt_otel_conf_sample *sample, struct flt_otel_scope_data_kv *kv, char **err)
{
	struct otelc_value value;
	int                retval;

	OTELC_FUNC("%p, %p, %u, %p, %p, %p:%p", s, f, dir, sample, kv, OTELC_DPTR_ARGS(err));

	retval = flt_otel_sample_eval(s, f, dir, sample, true, &value, err);
	if (retval == FLT_OTEL_RET_OK) {
		retval = flt_otel_sample_add_kv(kv, sample->key, &value);
		if (retval == FLT_OTEL_RET_ERROR) {
			FLT_OTEL_ERR_NOMEM();

			if (value.u_type == OTELC_VALUE_DATA)
				OTELC_SFREE(value.u.value_data);
		}
	}

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_table_init - aligned table allocation
 *
 * SYNOPSIS
 *   struct flt_otel_table *flt_otel_table_init(void)
 *
 * ARGUMENTS
 *   This function takes no arguments.
 *
 * DESCRIPTION
 *   Allocates and initializes an empty table.  Columns are appended one at a
 *   time, each carrying its own cells, and the table is then laid out into
 *   ready-to-print lines; the column array grows on demand and the row count
 *   follows the columns, so no dimensions are fixed in advance.
 *
 * RETURN VALUE
 *   Returns a pointer to the initialized table, or NULL on failure.
 */
struct flt_otel_table *flt_otel_table_init(void)
{
	struct flt_otel_table *retptr = NULL;

	OTELC_FUNC("");

	retptr = OTELC_CALLOC(1, sizeof(*retptr));

	OTELC_RETURN_PTR(retptr);
}


/***
 * NAME
 *   flt_otel_table_add_column_n - append a table column from an array
 *
 * SYNOPSIS
 *   int flt_otel_table_add_column_n(struct flt_otel_table *ptr, const char *title, bool flag_left, const char **data, size_t n)
 *
 * ARGUMENTS
 *   ptr       - the table
 *   title     - column header text
 *   flag_left - whether to left-align the column, else right-align
 *   data      - the array of cell values, one per data row
 *   n         - the number of cell values in the array
 *
 * DESCRIPTION
 *   Appends a column to <ptr>, growing its column array by one and duplicating
 *   <title> and the <n> cell values of <data> so the caller keeps ownership of
 *   its strings.  A NULL entry in <data> is kept as an empty cell, so a column
 *   may carry gaps that the NULL-terminated variadic builder cannot express.
 *   Setting <flag_left> left-aligns the column, otherwise it is right-aligned;
 *   the column width is set when the table is formatted.
 *
 * RETURN VALUE
 *   Returns OTELC_RET_OK on success, OTELC_RET_ERROR on failure.
 */
int flt_otel_table_add_column_n(struct flt_otel_table *ptr, const char *title, bool flag_left, const char **data, size_t n)
{
	struct flt_otel_table_column *col, *ncol;
	size_t                        i;
	int                           retval = OTELC_RET_ERROR;

	OTELC_FUNC("%p, \"%s\", %hhu, %p, %zu", ptr, OTELC_STR_ARG(title), flag_left, data, n);

	if ((ptr == NULL) || (title == NULL) || (data == NULL) || (n == 0))
		OTELC_RETURN_INT(retval);

	/* Grow the column array by one slot. */
	ncol = OTELC_REALLOC(ptr->column, sizeof(*(ptr->column)) * (ptr->columns + 1));
	if (ncol == NULL)
		OTELC_RETURN_INT(retval);
	ptr->column = ncol;

	col        = &(ptr->column[ptr->columns]);
	col->title = OTELC_STRDUP(title);
	col->data  = OTELC_CALLOC(n, sizeof(*(col->data)));
	if ((col->title == NULL) || (col->data == NULL)) {
		OTELC_SFREE(col->title);
		OTELC_SFREE(col->data);

		OTELC_RETURN_INT(retval);
	}

	/* The cells are duplicated, so the caller keeps ownership of its data. */
	for (i = 0; i < n; i++)
		if (data[i] != NULL)
			col->data[i] = OTELC_STRDUP(data[i]);

	col->flag_left = flag_left;
	col->length    = n;
	ptr->columns++;

	retval = OTELC_RET_OK;

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_table_add_column - append a table column
 *
 * SYNOPSIS
 *   int flt_otel_table_add_column(struct flt_otel_table *ptr, const char *title, bool flag_left, const char *data, ...)
 *
 * ARGUMENTS
 *   ptr       - the table
 *   title     - column header text
 *   flag_left - whether to left-align the column, else right-align
 *   data      - the column's first cell value
 *   ...       - the remaining cell values, terminated by a NULL pointer
 *
 * DESCRIPTION
 *   Gathers <data> and the variadic cell values up to the NULL terminator into
 *   an array and forwards them to flt_otel_table_add_column_n, which appends
 *   the column and duplicates the cells.  The cell count becomes the column's
 *   row count, so the caller keeps ownership of its strings.
 *
 * RETURN VALUE
 *   Returns OTELC_RET_OK on success, OTELC_RET_ERROR on failure.
 */
int flt_otel_table_add_column(struct flt_otel_table *ptr, const char *title, bool flag_left, const char *data, ...)
{
	va_list     ap;
	const char *value, **values = NULL;
	size_t      n = 1, i;
	int         retval = OTELC_RET_ERROR;

	OTELC_FUNC("%p, \"%s\", %hhu, \"%s\", ...", ptr, OTELC_STR_ARG(title), flag_left, OTELC_STR_ARG(data));

	if (data == NULL)
		OTELC_RETURN_INT(retval);

	/* Count the cells: <data> plus the variadic arguments up to the NULL. */
	va_start(ap, data);
	for (n = 1; va_arg(ap, const char *) != NULL; n++);
	va_end(ap);

	/* Gather the cells into an array for the array-based builder. */
	values = OTELC_CALLOC(n, sizeof(*values));
	if (values == NULL)
		OTELC_RETURN_INT(retval);

	va_start(ap, data);
	for (i = 0, value = data; value != NULL; i++) {
		values[i] = value;
		value     = va_arg(ap, const char *);
	}
	va_end(ap);

	retval = flt_otel_table_add_column_n(ptr, title, flag_left, values, n);

	OTELC_SFREE(values);

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_table_format - lay out the table into lines
 *
 * SYNOPSIS
 *   int flt_otel_table_format(struct flt_otel_table *ptr)
 *
 * ARGUMENTS
 *   ptr - the table
 *
 * DESCRIPTION
 *   Renders the columns of <ptr> into aligned text lines stored in <ptr>->row:
 *   the first line is the header built from the column titles and the rest
 *   hold the cell data, as many rows as the column with the most cells.  Each
 *   column is sized to the widest of its title and cells and padded to that
 *   width, right-aligned by default or left-aligned when its flag_left is set;
 *   columns are separated by two spaces.  Each line is then right-trimmed, so
 *   the padding of empty trailing cells leaves no trailing blanks while the
 *   populated cells keep their alignment.
 *
 * RETURN VALUE
 *   Returns OTELC_RET_OK on success, OTELC_RET_ERROR on failure.
 */
int flt_otel_table_format(struct flt_otel_table *ptr)
{
	size_t i, j, rows = 0, *width = NULL;
	int    retval = OTELC_RET_ERROR;

	OTELC_FUNC("%p", ptr);

	if ((ptr == NULL) || (ptr->columns == 0))
		OTELC_RETURN_INT(retval);

	/* The data row count is that of the column holding the most cells. */
	for (i = 0; i < ptr->columns; i++)
		if (ptr->column[i].length > rows)
			rows = ptr->column[i].length;

	width    = OTELC_CALLOC(ptr->columns, sizeof(*width));
	ptr->row = OTELC_CALLOC(rows + 1, sizeof(*(ptr->row)));
	if ((width == NULL) || (ptr->row == NULL)) {
		OTELC_SFREE(width);
		OTELC_SFREE_CLEAR(ptr->row);

		OTELC_RETURN_INT(retval);
	}

	/* Size each column to the widest of its title and its cells. */
	for (i = 0; i < ptr->columns; i++) {
		const struct flt_otel_table_column *col = &(ptr->column[i]);

		width[i] = strlen(col->title);
		for (j = 0; j < col->length; j++) {
			size_t len = (col->data[j] == NULL) ? 0 : strlen(col->data[j]);

			if (len > width[i])
				width[i] = len;
		}
	}

	/* Line 0 is the header of titles; the rest hold the cell data. */
	for (j = 0; j <= rows; j++) {
		char  *line = NULL;
		size_t len;

		for (i = 0; i < ptr->columns; i++) {
			const struct flt_otel_table_column *col = &(ptr->column[i]);
			const char                         *cell, *sep = (i == 0) ? "" : "  ";

			cell = (j == 0) ? col->title : (((j - 1) < col->length) ? col->data[j - 1] : NULL);
			if (cell == NULL)
				cell = "";

			/*
			 * flag_left selects left alignment, otherwise the
			 * column is right-aligned.
			 */
			(void)memprintf(&line, col->flag_left ? "%s%s%-*s" : "%s%s%*s", (line == NULL) ? "" : line, sep, (int)width[i], cell);
		}

		/*
		 * Right-trim the padding of empty trailing cells; aligned cells
		 * keep theirs.
		 */
		len = (line == NULL) ? 0 : strlen(line);
		while ((len > 0) && (line[len - 1] == ' '))
			line[--len] = '\0';

		ptr->row[j] = line;
	}

	OTELC_SFREE(width);

	ptr->rows = rows + 1;
	retval    = OTELC_RET_OK;

	OTELC_RETURN_INT(retval);
}


/***
 * NAME
 *   flt_otel_table_free - aligned table deallocation
 *
 * SYNOPSIS
 *   void flt_otel_table_free(struct flt_otel_table **ptr)
 *
 * ARGUMENTS
 *   ptr - a pointer to the address of a table
 *
 * DESCRIPTION
 *   Releases the table <ptr> points to and everything it owns: the duplicated
 *   titles and cell values, the column array, and the formatted output lines.
 *   The table pointer is cleared on return.
 *
 * RETURN VALUE
 *   This function does not return a value.
 */
void flt_otel_table_free(struct flt_otel_table **ptr)
{
	size_t i, j;

	OTELC_FUNC("%p:%p", OTELC_DPTR_ARGS(ptr));

	if ((ptr == NULL) || (*ptr == NULL))
		OTELC_RETURN();

	for (i = 0; i < (*ptr)->columns; i++) {
		struct flt_otel_table_column *col = &((*ptr)->column[i]);

		OTELC_SFREE(col->title);
		for (j = 0; j < col->length; j++)
			OTELC_SFREE(col->data[j]);
		OTELC_SFREE(col->data);
	}
	OTELC_SFREE((*ptr)->column);

	for (i = 0; i < (*ptr)->rows; i++)
		OTELC_SFREE((*ptr)->row[i]);
	OTELC_SFREE((*ptr)->row);

	OTELC_SFREE_CLEAR(*ptr);

	OTELC_RETURN();
}

/*
 * Local variables:
 *  c-indent-level: 8
 *  c-basic-offset: 8
 * End:
 *
 * vi: noexpandtab shiftwidth=8 tabstop=8
 */
