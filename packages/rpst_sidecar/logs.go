package main

// Opt-in log export over OTLP/HTTP with the JSON encoding, standard library only, like trace.go. Off unless
// OTLP_LOGS_ENABLED=true. The lines still go to stdout either way: this is a second copy, so `kubectl logs`
// works with or without a collector.
//
// Shipping must never affect the exchange it describes. Records are exported from a worker goroutine, a full
// queue drops records instead of blocking the refresh loop, and the exporter's own failures are written to
// stdout only (logLocal), so a collector that is down cannot feed its own error back into the queue.
//
// A record's body is the message alone, without the `time - logger - LEVEL -` prefix of the stdout line (the
// timestamp, severity and logger are fields of the record). The patterns Grafana matches (`RPST exchange
// failed (attempt N)`, `rpst issued ... service_account=`) are inside the message, so they match either way.

import (
	"fmt"
	"net/http"
	"strconv"
	"sync"
	"time"
)

const (
	logQueueSize = 256

	severityNumberInfo  = 9
	severityNumberWarn  = 13
	severityNumberError = 17
)

// logRecord is one log line, with the span it was written under when there was one.
type logRecord struct {
	when     time.Time
	severity int
	text     string
	body     string
	traceID  string
	spanID   string
}

// severityOf maps the level names logLine writes to OTLP severities. WARNING is exported as WARN, the text
// the Python services' OTLP handler uses, so one Loki filter covers all of them.
func severityOf(level string) (int, string) {
	switch level {
	case "WARNING":
		return severityNumberWarn, "WARN"
	case "ERROR":
		return severityNumberError, "ERROR"
	default:
		return severityNumberInfo, "INFO"
	}
}

// logShipper queues log records and posts them from a worker goroutine. A nil *logShipper is a no-op.
type logShipper struct {
	endpoint string
	resource []attribute
	client   *http.Client
	queue    chan logRecord
	done     chan struct{}

	mu     sync.Mutex
	closed bool
	// failing is true while exports are failing, so a collector that is down is reported once.
	failing bool
}

// newLogShipper returns nil when log export is off or unusable; the second value is a warning to log for
// the unusable case. cfg is the same shape as the tracing one: switch, endpoint, service name, resource.
func newLogShipper(cfg TraceConfig, client *http.Client) (*logShipper, string) {
	if !cfg.Enabled {
		return nil, ""
	}
	if cfg.Endpoint == "" {
		return nil, "OTLP_LOGS_ENABLED is true but neither OTEL_EXPORTER_OTLP_ENDPOINT nor " +
			"OTEL_EXPORTER_OTLP_LOGS_ENDPOINT is set; running without log export"
	}
	if !httpURL(cfg.Endpoint) {
		return nil, fmt.Sprintf("the OTLP logs endpoint %q is not an http(s) URL; running without log export", cfg.Endpoint)
	}
	if client == nil {
		client = exportClient()
	}
	l := &logShipper{
		endpoint: cfg.Endpoint,
		resource: resourceAttributes(cfg),
		client:   client,
		queue:    make(chan logRecord, logQueueSize),
		done:     make(chan struct{}),
	}
	go l.run()
	return l, ""
}

// add queues one record; a full or closed queue drops it.
func (l *logShipper) add(record logRecord) {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.closed {
		return
	}
	select {
	case l.queue <- record:
	default:
	}
}

// shutdown exports what is queued, waiting at most flushTimeout. Safe on a nil shipper and when repeated.
func (l *logShipper) shutdown() {
	if l == nil {
		return
	}
	l.mu.Lock()
	if !l.closed {
		l.closed = true
		close(l.queue)
	}
	l.mu.Unlock()
	select {
	case <-l.done:
	case <-time.After(flushTimeout):
		logLocal("WARNING", "Log export did not finish within %s; dropping what is left", flushTimeout)
	}
}

// run exports records in batches until the queue is closed and empty.
func (l *logShipper) run() {
	defer close(l.done)
	for first := range l.queue {
		batch := []logRecord{first}
		window := time.After(batchWindow)
	collect:
		for len(batch) < logQueueSize {
			select {
			case next, open := <-l.queue:
				if !open {
					break collect
				}
				batch = append(batch, next)
			case <-window:
				break collect
			}
		}
		l.export(batch)
	}
}

// export posts one batch. A failed post is tried once more after exportRetryDelay, and only a second
// failure is reported (and the batch dropped): the lines are still on stdout, but a sidecar's first lines
// would otherwise vanish whenever its first request to the collector times out.
func (l *logShipper) export(batch []logRecord) {
	request := l.request(batch)
	err := postJSON(l.client, l.endpoint, request)
	if err != nil {
		time.Sleep(exportRetryDelay)
		err = postJSON(l.client, l.endpoint, request)
	}
	l.mu.Lock()
	wasFailing := l.failing
	l.failing = err != nil
	l.mu.Unlock()
	switch {
	case err != nil && !wasFailing:
		logLocal("WARNING", "Log export failed, not reporting further failures until it recovers: %v", err)
	case err == nil && wasFailing:
		logLocal("INFO", "Log export recovered")
	}
}

func (l *logShipper) request(batch []logRecord) map[string]any {
	records := make([]map[string]any, 0, len(batch))
	for _, record := range batch {
		stamp := strconv.FormatInt(record.when.UnixNano(), 10)
		entry := map[string]any{
			"timeUnixNano":         stamp,
			"observedTimeUnixNano": stamp,
			"severityNumber":       record.severity,
			"severityText":         record.text,
			"body":                 map[string]any{"stringValue": record.body},
		}
		if record.traceID != "" && record.spanID != "" {
			entry["traceId"] = record.traceID
			entry["spanId"] = record.spanID
		}
		records = append(records, entry)
	}
	return map[string]any{"resourceLogs": []any{map[string]any{
		"resource": map[string]any{"attributes": attributesJSON(l.resource)},
		"scopeLogs": []any{map[string]any{
			"scope":      map[string]any{"name": loggerName, "version": version},
			"logRecords": records,
		}},
	}}}
}
