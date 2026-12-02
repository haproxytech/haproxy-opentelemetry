/* SPDX-License-Identifier: GPL-2.0-or-later */

#ifndef _OTEL_SCOPE_H_
#define _OTEL_SCOPE_H_

#define FLT_OTEL_SCOPE_SPAN_FINISH_REQ       "*req*"
#define FLT_OTEL_SCOPE_SPAN_FINISH_RES       "*res*"
#define FLT_OTEL_SCOPE_SPAN_FINISH_ALL       "*"

#define FLT_OTEL_BAGGAGE_HEADER              "baggage"

#define FLT_OTEL_RT_CTX(p)                   ((struct flt_otel_runtime_context *)(p))

/* Fetch options: final data, except in a partial 'otel-group' pass. */
#define FLT_OTEL_SMP_OPT(f,d)                ((d) | (FLT_OTEL_RT_CTX((f)->ctx)->flag_partial ? 0 : SMP_OPT_FINAL))

/* Fetches reading the channel data, which such a pass may see incomplete. */
#define FLT_OTEL_SMP_USE_DATA                (SMP_USE_L6REQ | SMP_USE_L6RES | SMP_USE_HTTP_ANY)

#define FLT_OTEL_DBG_SCOPE_SPAN(h,p)                                     \
	OTELC_DBG(DEBUG, h "%p:{ '%s' %zu %u %hhu %hhu %p %p %p }", (p), \
	          FLT_OTEL_STR_HDR_ARGS(p, id), (p)->smp_opt_dir,        \
	          (p)->flag_finish, (p)->flag_norec, (p)->span,          \
	          (p)->ref_span, (p)->ref_ctx)

#define FLT_OTEL_DBG_SCOPE_CONTEXT(h,p)                                  \
	OTELC_DBG(DEBUG, h "%p:{ '%s' %zu %u %hhu %p '%s' }", (p),       \
	          OTELC_STR_ARG((p)->id), (p)->id_len, (p)->smp_opt_dir, \
	          (p)->flag_finish, (p)->context, OTELC_STR_ARG((p)->baggage))

#define FLT_OTEL_DBG_SCOPE_DATA_EVENT(h,p)                                   \
	OTELC_DBG(DEBUG, h "%p:{ '%s' %p %zu %zu %hhu %ld.%09ld %hhu %s }",  \
	          &(p), (p).name, (p).attr, (p).cnt, (p).size, (p).ts_set,   \
	          OTELC_TV_ARGS(&((p).ts)), (p).hold,                        \
	          flt_otel_list_dump(&((p).list)))

#define FLT_OTEL_DBG_SCOPE_DATA_STATUS(h,p) \
	OTELC_DBG(DEBUG, h "%p:{ %d '%s' }", (p), (p)->code, OTELC_STR_ARG((p)->description))

#define FLT_OTEL_DBG_SCOPE_DATA_KV_FMT       "%p:{ %p %zu %zu }"
#define FLT_OTEL_DBG_SCOPE_DATA_KV_ARGS(p)   &(p), (p).attr, (p).cnt, (p).size
#define FLT_OTEL_DBG_SCOPE_DATA(h,p)                                                                                                 \
	OTELC_DBG(DEBUG, h "%p:{ " FLT_OTEL_DBG_SCOPE_DATA_KV_FMT " " FLT_OTEL_DBG_SCOPE_DATA_KV_FMT " %s %s %p:{ %d '%s' } }", (p), \
	          FLT_OTEL_DBG_SCOPE_DATA_KV_ARGS((p)->baggage), FLT_OTEL_DBG_SCOPE_DATA_KV_ARGS((p)->attributes),                   \
	          flt_otel_list_dump(&((p)->events)), flt_otel_list_dump(&((p)->links)),                                             \
	          &((p)->status), (p)->status.code, OTELC_STR_ARG((p)->status.description))

#define FLT_OTEL_DBG_RUNTIME_CONTEXT(h,p)                                                                             \
	OTELC_DBG(DEBUG, h "%p:{ %p %p '%s' %hhu %hhu %hhu %hhu 0x%02hhx %u %d %" PRIu64 " %" PRIu64 " %s %s }", (p), \
	          (p)->stream, (p)->filter, (p)->uuid, (p)->flag_harderr, (p)->flag_disabled,                         \
	          (p)->flag_ctx_valid, (p)->flag_res_started, (p)->logging, (p)->idle_timeout,                        \
	          (p)->idle_exp, (p)->bytes_in, (p)->bytes_out, flt_otel_list_dump(&((p)->spans)),                    \
	          flt_otel_list_dump(&((p)->contexts)))

/* Anonymous struct containing a const string pointer and its length. */
#define FLT_OTEL_CONST_STR_HDR(p)    \
	struct {                     \
		const char *p;       \
		size_t      p##_len; \
	}


/* Growable key-value array for span attributes or baggage. */
struct flt_otel_scope_data_kv {
	struct otelc_kv *attr; /* Key-value array for storing attributes. */
	size_t           cnt;  /* Number of currently used array elements. */
	size_t           size; /* Total number of array elements. */
};

/* Named event with its own key-value attribute array. */
struct flt_otel_scope_data_event {
	char            *name;   /* Event name, not used for other data types. */
	struct otelc_kv *attr;   /* Key-value array for storing attributes. */
	size_t           cnt;    /* Number of currently used array elements. */
	size_t           size;   /* Total number of array elements. */
	struct timespec  ts;     /* Per-event timestamp (valid when ts_set). */
	bool             ts_set; /* Whether a per-event timestamp is set. */
	bool             hold;   /* Whether the event waits for missing data. */
	struct list      list;   /* Used to chain this structure. */
};

/* Span link referencing another span or span context. */
struct flt_otel_scope_data_link {
	struct otelc_span             *span;       /* Linked span, or NULL. */
	struct otelc_span_context     *context;    /* Linked span context, or NULL. */
	struct flt_otel_scope_data_kv  attributes; /* Resolved link attributes. */
	struct list                    list;       /* Used to chain this structure. */
};

/* Span status code and description. */
struct flt_otel_scope_data_status {
	int   code;        /* OTELC_SPAN_STATUS_* value. */
	char *description; /* Span status description string. */
};

/* Aggregated runtime data collected during scope execution. */
struct flt_otel_scope_data {
	struct flt_otel_scope_data_kv     baggage;    /* Defined scope baggage. */
	struct flt_otel_scope_data_kv     attributes; /* Defined scope attributes. */
	struct list                       events;     /* Defined scope events. */
	struct list                       links;      /* Defined scope links. */
	struct flt_otel_scope_data_status status;     /* Defined scope status. */
};

/* flt_otel_runtime_context->spans */
struct flt_otel_scope_span {
	FLT_OTEL_CONST_STR_HDR(id);             /* The span operation name/len. */
	uint                       smp_opt_dir; /* SMP_OPT_DIR_RE(Q|S) */
	bool                       flag_finish; /* Whether the span is marked for completion. */
	bool                       flag_norec;  /* Whether the span is not recording (sampled out). */
	struct otelc_span         *span;        /* The current span. */
	struct otelc_span         *ref_span;    /* Span to which the current span refers. */
	struct otelc_span_context *ref_ctx;     /* Span context to which the current span refers. */
	struct list                list;        /* Used to chain this structure. */
};

/* flt_otel_runtime_context->contexts */
struct flt_otel_scope_context {
	FLT_OTEL_CONST_STR_HDR(id);             /* The span context name/len. */
	uint                       smp_opt_dir; /* SMP_OPT_DIR_RE(Q|S) */
	bool                       flag_finish; /* Whether the span context is marked for completion. */
	struct otelc_span_context *context;     /* The current span context. */
	char                      *baggage;     /* The inbound baggage carrier, or NULL. */
	struct list                list;        /* Used to chain this structure. */
};

/* The runtime filter context attached to a stream. */
struct flt_otel_runtime_context {
	struct stream *stream;        /* The stream to which the filter is attached. */
	struct filter *filter;        /* The OpenTelemetry filter. */
	struct proxy  *event_backend; /* Backend being assigned during on-backend-set, or NULL. */
	char           uuid[40];      /* Randomly generated UUID. */
	bool           flag_harderr;  /* [0 1] */
	bool           flag_disabled; /* [0 1] */
	bool           flag_ctx_valid; /* [0 1] */
	bool           flag_res_started; /* The response channel began its analysis. */
	bool           flag_partial;  /* Missing sample data is not an error yet. */
	uint8_t        logging;       /* [0 1 3] */
	uint           idle_timeout;  /* Idle timeout interval in milliseconds (0 = off). */
	int            idle_exp;      /* Tick at which the next idle timeout fires. */
	uint64_t       bytes_in;      /* Raw payload bytes seen on the request channel. */
	uint64_t       bytes_out;     /* Raw payload bytes seen on the response channel. */
	struct list    spans;         /* The scope spans. */
	struct list    contexts;      /* The scope contexts. */
};


#ifndef DEBUG_OTEL
#  define flt_otel_scope_data_dump(...)   while (0)
#else
/* Dump scope data contents for debugging. */
void                             flt_otel_scope_data_dump(const struct flt_otel_scope_data *data);
#endif

/* Allocate and initialize a runtime context for a stream. */
struct flt_otel_runtime_context *flt_otel_runtime_context_init(struct stream *s, struct filter *f, char **err);

/* Free the runtime context attached to a filter. */
void                             flt_otel_runtime_context_free(struct filter *f);

/* Allocate and initialize a scope span in the runtime context. */
struct flt_otel_scope_span      *flt_otel_scope_span_init(struct flt_otel_runtime_context *rt_ctx, const char *id, size_t id_len, const char *ref_id, size_t ref_id_len, uint dir, bool flag_define, char **err);

/* Free a scope span and remove it from the runtime context. */
void                             flt_otel_scope_span_free(struct flt_otel_scope_span **ptr);

/* Allocate and initialize a scope context in the runtime context. */
struct flt_otel_scope_context   *flt_otel_scope_context_init(struct flt_otel_runtime_context *rt_ctx, struct otelc_tracer *tracer, const char *id, size_t id_len, const struct otelc_text_map *text_map, uint dir, char **err);

/* Free a scope context and remove it from the runtime context. */
void                             flt_otel_scope_context_free(struct flt_otel_scope_context **ptr);

/* Initialize scope data arrays and lists. */
void                             flt_otel_scope_data_init(struct flt_otel_scope_data *ptr);

/* Free all scope data contents. */
void                             flt_otel_scope_data_free(struct flt_otel_scope_data *ptr);

/* Mark a span for finishing by name in the runtime context. */
int                              flt_otel_scope_finish_mark(const struct flt_otel_runtime_context *rt_ctx, const char *id, size_t id_len);

/* End all spans that have been marked for finishing. */
void                             flt_otel_scope_finish_marked(const struct flt_otel_runtime_context *rt_ctx, const struct timespec *ts_finish);

/* Free scope spans and contexts no longer needed by a channel. */
void                             flt_otel_scope_free_unused(struct flt_otel_runtime_context *rt_ctx, struct channel *chn);

#endif /* _OTEL_SCOPE_H_ */

/*
 * Local variables:
 *  c-indent-level: 8
 *  c-basic-offset: 8
 * End:
 *
 * vi: noexpandtab shiftwidth=8 tabstop=8
 */
