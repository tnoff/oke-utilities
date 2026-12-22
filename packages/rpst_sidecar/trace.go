package main

// Opt-in tracing over OTLP/HTTP with the JSON encoding, standard library only (the sidecar has no
// dependencies, on purpose). Off unless OTLP_TRACES_ENABLED=true. logs.go sends the log lines the same way.
//
// Tracing must never affect the exchange it describes: a bad endpoint runs the sidecar untraced with
// one warning, spans are exported from a worker goroutine, and a full queue drops spans instead of
// blocking the refresh loop. Spans carry no token, key or client secret: an error message is the
// ExchangeError text, which is already redacted and capped for the log.

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	spanKindInternal = 1
	spanKindClient   = 3

	statusOK    = 1
	statusError = 2

	traceQueueSize = 64
	batchWindow    = 200 * time.Millisecond
	exportTimeout  = 3 * time.Second

	defaultTraceService = "rpst-sidecar"
	traceScope          = "rpst_sidecar"

	// The spans the sidecar emits. telemetry.yaml declares them; a test keeps the two in step.
	spanRefresh  = "rpst_sidecar.refresh"
	spanExchange = "rpst_sidecar.exchange"
)

var (
	// clock is time.Now, replaced in tests.
	clock = time.Now
	// flushTimeout is how long shutdown waits for the queue to drain.
	flushTimeout = 5 * time.Second
	// exportRetryDelay is how long a log or span export waits before its one retry. A pod's first request to the
	// collector can time out while the pod's network is still being set up (8 of 12 sidecars in the 2026-12-21
	// rollout, each recovering about 3 seconds later), and a batch that is not retried is lost.
	exportRetryDelay = 2 * time.Second
)

// TraceConfig is the tracing part of the configuration. It is read from the same environment
// variables the Python services use.
type TraceConfig struct {
	Enabled bool
	// Full URL of the traces endpoint (http://host:4318/v1/traces).
	Endpoint string
	// Resource attributes from OTEL_RESOURCE_ATTRIBUTES.
	Resource    map[string]string
	ServiceName string
}

// traceConfigFromEnv never fails: tracing is optional, so a bad value is reported by newTracer and
// leaves the sidecar running untraced.
func traceConfigFromEnv() TraceConfig {
	return signalConfigFromEnv("OTLP_TRACES_ENABLED", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "/v1/traces")
}

// signalConfigFromEnv reads one signal's settings: its on switch, its own endpoint (used as given) or the
// shared base endpoint plus the signal's path. The service name and resource attributes are shared.
func signalConfigFromEnv(enabledVar, endpointVar, path string) TraceConfig {
	cfg := TraceConfig{
		Enabled:     strings.ToLower(strings.TrimSpace(getenv(enabledVar, "false"))) == "true",
		ServiceName: strings.TrimSpace(getenv("OTEL_SERVICE_NAME", defaultTraceService)),
		Resource:    parseResource(getenv("OTEL_RESOURCE_ATTRIBUTES", "")),
	}
	if cfg.ServiceName == "" {
		cfg.ServiceName = defaultTraceService
	}
	if full := strings.TrimSpace(getenv(endpointVar, "")); full != "" {
		cfg.Endpoint = full
	} else if base := strings.TrimSpace(getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")); base != "" {
		cfg.Endpoint = strings.TrimRight(base, "/") + path
	}
	return cfg
}

// parseResource reads "key=value,key=value"; an entry without "=" is ignored.
func parseResource(raw string) map[string]string {
	out := map[string]string{}
	for _, entry := range strings.Split(raw, ",") {
		key, value, found := strings.Cut(entry, "=")
		key = strings.TrimSpace(key)
		if found && key != "" {
			out[key] = strings.TrimSpace(value)
		}
	}
	return out
}

type attribute struct {
	key   string
	value any
}

// span is one span. A nil *span is a no-op, so call sites never check whether tracing is on.
type span struct {
	tracer   *tracer
	traceID  string
	spanID   string
	parentID string
	name     string
	kind     int
	start    time.Time
	end      time.Time
	attrs    []attribute
	status   int
	message  string
}

// set records an attribute: a string, an int, a float64 or a bool.
func (s *span) set(key string, value any) {
	if s != nil {
		s.attrs = append(s.attrs, attribute{key, value})
	}
}

// succeed marks the span OK, so a good span is told apart from one that never recorded a result.
func (s *span) succeed() {
	if s != nil {
		s.status = statusOK
	}
}

// fail marks the span as an error with a message that is safe to export.
func (s *span) fail(message string) {
	if s != nil {
		s.status, s.message = statusError, message
	}
}

// finish ends the span and queues it for export.
func (s *span) finish() {
	if s == nil {
		return
	}
	s.end = clock()
	s.tracer.enqueue(s)
}

// tracer queues finished spans and posts them from a worker goroutine.
type tracer struct {
	endpoint string
	resource []attribute
	client   *http.Client
	queue    chan *span
	done     chan struct{}

	mu     sync.Mutex
	closed bool
	// failing is true while exports are failing, so a collector that is down is logged once.
	failing bool
}

// newTracer returns nil when tracing is off or unusable; the second value is a warning to log for the
// unusable case.
func newTracer(cfg TraceConfig, client *http.Client) (*tracer, string) {
	if !cfg.Enabled {
		return nil, ""
	}
	if cfg.Endpoint == "" {
		return nil, "OTLP_TRACES_ENABLED is true but neither OTEL_EXPORTER_OTLP_ENDPOINT nor " +
			"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set; running without tracing"
	}
	if !httpURL(cfg.Endpoint) {
		return nil, fmt.Sprintf("the OTLP traces endpoint %q is not an http(s) URL; running without tracing", cfg.Endpoint)
	}
	if client == nil {
		client = exportClient()
	}
	t := &tracer{
		endpoint: cfg.Endpoint,
		resource: resourceAttributes(cfg),
		client:   client,
		queue:    make(chan *span, traceQueueSize),
		done:     make(chan struct{}),
	}
	go t.run()
	return t, ""
}

// httpURL reports whether endpoint is an absolute http(s) URL.
func httpURL(endpoint string) bool {
	parsed, err := url.Parse(endpoint)
	return err == nil && (parsed.Scheme == "http" || parsed.Scheme == "https") && parsed.Host != ""
}

// exportClient is the HTTP client for OTLP exports: a short timeout, and no following of redirects.
func exportClient() *http.Client {
	return &http.Client{
		Timeout:       exportTimeout,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

// resourceAttributes are the attributes every exported span or record carries, sorted by key.
func resourceAttributes(cfg TraceConfig) []attribute {
	resource := map[string]string{"service.name": cfg.ServiceName, "service.version": version}
	for key, value := range cfg.Resource {
		if key != "service.name" {
			resource[key] = value
		}
	}
	keys := make([]string, 0, len(resource))
	for key := range resource {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	attrs := make([]attribute, 0, len(keys))
	for _, key := range keys {
		attrs = append(attrs, attribute{key, resource[key]})
	}
	return attrs
}

func randomHex(n int) string {
	buf := make([]byte, n)
	if _, err := rand.Read(buf); err != nil {
		return ""
	}
	return hex.EncodeToString(buf)
}

// start begins a span, a child of parent when given. Safe on a nil tracer.
func (t *tracer) start(name string, kind int, parent *span) *span {
	if t == nil {
		return nil
	}
	s := &span{tracer: t, name: name, kind: kind, start: clock(), spanID: randomHex(8)}
	if parent != nil {
		s.traceID, s.parentID = parent.traceID, parent.spanID
	} else {
		s.traceID = randomHex(16)
	}
	if s.traceID == "" || s.spanID == "" {
		return nil
	}
	return s
}

// enqueue hands a span to the worker; a full or closed queue drops it.
func (t *tracer) enqueue(s *span) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.closed {
		return
	}
	select {
	case t.queue <- s:
	default:
	}
}

// shutdown exports what is queued, waiting at most flushTimeout. Safe on a nil tracer and when repeated.
func (t *tracer) shutdown() {
	if t == nil {
		return
	}
	t.mu.Lock()
	if !t.closed {
		t.closed = true
		close(t.queue)
	}
	t.mu.Unlock()
	select {
	case <-t.done:
	case <-time.After(flushTimeout):
		logWarning("Span export did not finish within %s; dropping what is left", flushTimeout)
	}
}

// run exports spans in batches until the queue is closed and empty.
func (t *tracer) run() {
	defer close(t.done)
	for first := range t.queue {
		batch := []*span{first}
		window := time.After(batchWindow)
	collect:
		for len(batch) < traceQueueSize {
			select {
			case next, open := <-t.queue:
				if !open {
					break collect
				}
				batch = append(batch, next)
			case <-window:
				break collect
			}
		}
		t.export(batch)
	}
}

func (t *tracer) export(batch []*span) {
	err := t.post(batch)
	t.mu.Lock()
	wasFailing := t.failing
	t.failing = err != nil
	t.mu.Unlock()
	switch {
	case err != nil && !wasFailing:
		logWarning("Span export failed, not logging further failures until it recovers: %v", err)
	case err == nil && wasFailing:
		logInfo("Span export recovered")
	}
}

func (t *tracer) post(batch []*span) error {
	return postWithRetry(t.client, t.endpoint, t.request(batch))
}

// postWithRetry is postJSON with one more try, exportRetryDelay after a failure. The same request body is sent
// again, so a retry that works delivers exactly what the first try would have.
func postWithRetry(client *http.Client, endpoint string, payload map[string]any) error {
	err := postJSON(client, endpoint, payload)
	if err != nil {
		time.Sleep(exportRetryDelay)
		err = postJSON(client, endpoint, payload)
	}
	return err
}

// postJSON sends one OTLP/HTTP JSON request; anything but a 2xx answer is an error.
func postJSON(client *http.Client, endpoint string, payload map[string]any) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	request, err := http.NewRequest(http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/json")
	response, err := client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	io.Copy(io.Discard, io.LimitReader(response.Body, 1<<16))
	if response.StatusCode < 200 || response.StatusCode > 299 {
		return fmt.Errorf("the collector answered HTTP %d", response.StatusCode)
	}
	return nil
}

func attributesJSON(attrs []attribute) []map[string]any {
	out := make([]map[string]any, 0, len(attrs))
	for _, attr := range attrs {
		var value map[string]any
		switch v := attr.value.(type) {
		case string:
			value = map[string]any{"stringValue": v}
		case int:
			// OTLP/JSON writes 64-bit integers as strings.
			value = map[string]any{"intValue": strconv.Itoa(v)}
		case float64:
			value = map[string]any{"doubleValue": v}
		case bool:
			value = map[string]any{"boolValue": v}
		default:
			value = map[string]any{"stringValue": fmt.Sprint(v)}
		}
		out = append(out, map[string]any{"key": attr.key, "value": value})
	}
	return out
}

func (t *tracer) request(batch []*span) map[string]any {
	spans := make([]map[string]any, 0, len(batch))
	for _, s := range batch {
		entry := map[string]any{
			"traceId":           s.traceID,
			"spanId":            s.spanID,
			"name":              s.name,
			"kind":              s.kind,
			"startTimeUnixNano": strconv.FormatInt(s.start.UnixNano(), 10),
			"endTimeUnixNano":   strconv.FormatInt(s.end.UnixNano(), 10),
			"attributes":        attributesJSON(s.attrs),
		}
		if s.parentID != "" {
			entry["parentSpanId"] = s.parentID
		}
		status := map[string]any{"code": s.status}
		if s.message != "" {
			status["message"] = s.message
		}
		entry["status"] = status
		spans = append(spans, entry)
	}
	return map[string]any{"resourceSpans": []any{map[string]any{
		"resource": map[string]any{"attributes": attributesJSON(t.resource)},
		"scopeSpans": []any{map[string]any{
			"scope": map[string]any{"name": traceScope, "version": version},
			"spans": spans,
		}},
	}}}
}
