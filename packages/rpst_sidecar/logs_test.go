package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"
)

func (c *collector) logsEndpoint() string { return c.server.URL + "/v1/logs" }

// shippedRecord is one log record the collector received.
type shippedRecord struct {
	Severity int
	Text     string
	Body     string
	TraceID  string
	SpanID   string
}

// shippedLogs is every record the collector received, in order, and the resource and scope of the first post.
func shippedLogs(t *testing.T, c *collector) ([]shippedRecord, map[string]any, map[string]any) {
	t.Helper()
	var records []shippedRecord
	var resource, scope map[string]any
	for i, body := range c.posts() {
		var request struct {
			ResourceLogs []struct {
				Resource  map[string]any `json:"resource"`
				ScopeLogs []struct {
					Scope      map[string]any   `json:"scope"`
					LogRecords []map[string]any `json:"logRecords"`
				} `json:"scopeLogs"`
			} `json:"resourceLogs"`
		}
		if err := json.Unmarshal(body, &request); err != nil {
			t.Fatalf("post %d is not JSON: %v", i, err)
		}
		for _, rl := range request.ResourceLogs {
			for _, sl := range rl.ScopeLogs {
				if i == 0 {
					resource, scope = rl.Resource, sl.Scope
				}
				for _, raw := range sl.LogRecords {
					record := shippedRecord{
						Severity: int(raw["severityNumber"].(float64)),
						Text:     raw["severityText"].(string),
						Body:     raw["body"].(map[string]any)["stringValue"].(string),
					}
					record.TraceID, _ = raw["traceId"].(string)
					record.SpanID, _ = raw["spanId"].(string)
					records = append(records, record)
				}
			}
		}
	}
	return records, resource, scope
}

// newTestShipper installs a shipper that posts to c for the rest of the test. Call shutdown to flush it.
func newTestShipper(t *testing.T, c *collector) *logShipper {
	t.Helper()
	shipper, warning := newLogShipper(TraceConfig{Enabled: true, Endpoint: c.logsEndpoint(), ServiceName: "rpst-sidecar"}, nil)
	if shipper == nil || warning != "" {
		t.Fatalf("no shipper: %q", warning)
	}
	setLogShipper(shipper)
	t.Cleanup(func() {
		setLogShipper(nil)
		shipper.shutdown()
	})
	return shipper
}

func detached(shipper *logShipper) {
	setLogShipper(nil)
	shipper.shutdown()
}

// ---- configuration ---------------------------------------------------------------------

func logConfig() TraceConfig {
	return signalConfigFromEnv("OTLP_LOGS_ENABLED", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "/v1/logs")
}

func TestLogExportIsOffByDefault(t *testing.T) {
	cleanEnv(t)
	cfg := logConfig()
	if cfg.Enabled || cfg.Endpoint != "" {
		t.Fatalf("%+v", cfg)
	}
	if shipper, warning := newLogShipper(cfg, nil); shipper != nil || warning != "" {
		t.Fatalf("off must be silent: %v %q", shipper, warning)
	}
}

func TestLogConfigReadsItsOwnVariablesAndSharesTheRest(t *testing.T) {
	cleanEnv(t,
		"OTLP_LOGS_ENABLED", " True ",
		"OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector.monitoring.svc.cluster.local:4318/",
		"OTEL_SERVICE_NAME", "rpst-canary",
	)
	cfg := logConfig()
	if !cfg.Enabled || cfg.ServiceName != "rpst-canary" ||
		cfg.Endpoint != "http://otel-collector.monitoring.svc.cluster.local:4318/v1/logs" {
		t.Fatalf("%+v", cfg)
	}
	t.Setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "http://logs:4318/custom")
	if logConfig().Endpoint != "http://logs:4318/custom" {
		t.Fatalf("the logs endpoint must win: %+v", logConfig())
	}
}

func TestTracingAndLogExportAreSeparateSwitches(t *testing.T) {
	cleanEnv(t, "OTLP_TRACES_ENABLED", "true", "OTEL_EXPORTER_OTLP_ENDPOINT", "http://c:4318")
	if logConfig().Enabled || !traceConfigFromEnv().Enabled {
		t.Fatal("OTLP_TRACES_ENABLED must not turn logs on")
	}
	cleanEnv(t, "OTLP_LOGS_ENABLED", "true", "OTEL_EXPORTER_OTLP_ENDPOINT", "http://c:4318")
	if !logConfig().Enabled || traceConfigFromEnv().Enabled {
		t.Fatal("OTLP_LOGS_ENABLED must not turn tracing on")
	}
	for _, value := range []string{"false", "1", "yes", ""} {
		cleanEnv(t, "OTLP_LOGS_ENABLED", value)
		if logConfig().Enabled {
			t.Fatalf("%q turned log export on", value)
		}
	}
}

func TestAnUnusableLogEndpointRunsWithoutExportAndWarns(t *testing.T) {
	for _, endpoint := range []string{"", "collector:4318", "ftp://collector/v1/logs", "http://", "://bad"} {
		shipper, warning := newLogShipper(TraceConfig{Enabled: true, Endpoint: endpoint}, nil)
		if shipper != nil || !strings.Contains(warning, "without log export") {
			t.Fatalf("endpoint %q: shipper %v, warning %q", endpoint, shipper, warning)
		}
	}
}

// ---- the records -----------------------------------------------------------------------

func TestLinesGoToStdoutAndAreExportedWithoutThePrefix(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	shipper := newTestShipper(t, c)

	logInfo("rpst issued jti=%s service_account=%s", "j1", "discord-gateway")
	logWarning("RPST exchange failed (attempt %d), retrying in %.1fs: %v", 8, 1.5, "HTTP 401")
	logError("RPST exchange failed: %v", "HTTP 400")
	detached(shipper)

	for _, want := range []string{
		" - rpst_sidecar.main - INFO - rpst issued jti=j1 service_account=discord-gateway",
		" - rpst_sidecar.main - WARNING - RPST exchange failed (attempt 8)",
		" - rpst_sidecar.main - ERROR - RPST exchange failed: HTTP 400",
	} {
		if !strings.Contains(logs.String(), want) {
			t.Fatalf("stdout lost %q: %q", want, logs.String())
		}
	}
	got, resource, scope := shippedLogs(t, c)
	if len(got) != 3 {
		t.Fatalf("records %+v", got)
	}
	want := []shippedRecord{
		{9, "INFO", "rpst issued jti=j1 service_account=discord-gateway", "", ""},
		{13, "WARN", "RPST exchange failed (attempt 8), retrying in 1.5s: HTTP 401", "", ""},
		{17, "ERROR", "RPST exchange failed: HTTP 400", "", ""},
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("record %d is %+v, want %+v", i, got[i], want[i])
		}
	}
	if scope["name"] != loggerName {
		t.Fatalf("scope %v", scope)
	}
	if service := attrs(t, resource)["service.name"]; service != "rpst-sidecar" {
		t.Fatalf("resource %v", resource)
	}
	if c.paths[0] != "/v1/logs" || c.types[0] != "application/json" {
		t.Fatalf("posted to %v as %v", c.paths, c.types)
	}
}

func TestTheShippedBodiesStillMatchWhatGrafanaReads(t *testing.T) {
	c := newCollector(t)
	shipper := newTestShipper(t, c)
	logWarning("RPST exchange failed (attempt %d), retrying in 3.0s: HTTP 401", 8)
	logInfo("rpst issued jti=j sub=s namespace=ns pod=p service_account=discord-gateway issued=a expires=b lifetime_minutes=180.0")
	detached(shipper)

	got, _, _ := shippedLogs(t, c)
	if len(got) != 2 || !exchangeFailingAlert.MatchString(got[0].Body) {
		t.Fatalf("the alert pattern does not match the shipped body: %+v", got)
	}
	if m := issuedByServiceAccount.FindStringSubmatch(got[1].Body); len(m) != 2 || m[1] != "discord-gateway" {
		t.Fatalf("the service_account field is gone from the shipped body: %+v", got)
	}
}

func TestRecordsWrittenUnderASpanCarryItsIdsAndOthersCarryNone(t *testing.T) {
	c := newCollector(t)
	shipper := newTestShipper(t, c)
	tracing := newTestTracer(t, newCollector(t))
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("jti-1", testNow, testNow+3*3600)))
	sidecar.tracer = tracing

	logInfo("outside any span")
	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatal(err)
	}
	logInfoIn(sidecar.lastRefresh, "after the refresh")
	detached(shipper)

	got, _, _ := shippedLogs(t, c)
	if len(got) != 3 {
		t.Fatalf("records %+v", got)
	}
	issued := got[1]
	refresh := sidecar.lastRefresh
	if !strings.HasPrefix(issued.Body, "rpst issued") || len(issued.TraceID) != 32 || len(issued.SpanID) != 16 ||
		issued.TraceID != refresh.traceID || issued.SpanID != refresh.spanID {
		t.Fatalf("issued record %+v, span %s/%s", issued, refresh.traceID, refresh.spanID)
	}
	if got[0].TraceID != "" || got[0].SpanID != "" {
		t.Fatalf("a line outside a span carries ids: %+v", got[0])
	}
}

func TestAFailedRefreshWarningCarriesTheFailedSpansIds(t *testing.T) {
	c := newCollector(t)
	shipper := newTestShipper(t, c)
	tracing := newTestTracer(t, newCollector(t))
	sidecar, _, _ := newTestSidecar(t, reply{status: 401, body: "no"})
	sidecar.tracer = tracing

	ctx, stop := context.WithCancel(context.Background())
	sidecar.sleep = func(context.Context, float64) { stop() }
	sidecar.run(ctx)
	detached(shipper)

	got, _, _ := shippedLogs(t, c)
	var warning *shippedRecord
	for i := range got {
		if strings.Contains(got[i].Body, "RPST exchange failed (attempt 1)") {
			warning = &got[i]
		}
	}
	if warning == nil || warning.TraceID != sidecar.lastRefresh.traceID || warning.Text != "WARN" {
		t.Fatalf("records %+v", got)
	}
}

// ---- no-ops and limits -----------------------------------------------------------------

func TestANilShipperDoesNothing(t *testing.T) {
	var shipper *logShipper
	shipper.add(logRecord{})
	shipper.shutdown()
	logInfo("with no shipper installed")
}

func TestLogShutdownIsRepeatableAndLateRecordsAreDropped(t *testing.T) {
	c := newCollector(t)
	shipper := newTestShipper(t, c)
	logInfo("one")
	detached(shipper)
	shipper.shutdown()
	shipper.add(logRecord{body: "late"})
	got, _, _ := shippedLogs(t, c)
	if len(got) != 1 || got[0].Body != "one" {
		t.Fatalf("records %+v", got)
	}
}

func TestAFullLogQueueDropsInsteadOfBlocking(t *testing.T) {
	shipper := &logShipper{queue: make(chan logRecord, 1)}
	for i := 0; i < 5; i++ {
		shipper.add(logRecord{body: "x"})
	}
	if len(shipper.queue) != 1 {
		t.Fatalf("%d queued", len(shipper.queue))
	}
}

func TestLogShutdownGivesUpWhenTheWorkerIsStuck(t *testing.T) {
	logs := captureLog(t)
	previous := flushTimeout
	flushTimeout = 20 * time.Millisecond
	t.Cleanup(func() { flushTimeout = previous })
	(&logShipper{queue: make(chan logRecord, 1), done: make(chan struct{})}).shutdown()
	if !strings.Contains(logs.String(), "Log export did not finish") {
		t.Fatalf("log %q", logs.String())
	}
}

func TestSeverityOfUnknownLevelsIsInfo(t *testing.T) {
	if number, text := severityOf("DEBUG"); number != 9 || text != "INFO" {
		t.Fatalf("%d %s", number, text)
	}
}

// ---- a collector that is down must not matter ---------------------------------------------

func TestADownCollectorIsReportedOnceOnStdoutOnlyAndNeverReshipped(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.setStatus(503)
	shipper := newTestShipper(t, c)

	batch := []logRecord{{when: time.Now(), severity: 9, text: "INFO", body: "first"}}
	shipper.export(batch)
	shipper.export(batch)
	if strings.Count(logs.String(), "Log export failed") != 1 {
		t.Fatalf("want one warning, log %q", logs.String())
	}
	c.setStatus(200)
	shipper.export(batch)
	if !strings.Contains(logs.String(), "Log export recovered") {
		t.Fatalf("log %q", logs.String())
	}
	detached(shipper)

	got, _, _ := shippedLogs(t, c)
	for _, record := range got {
		if strings.Contains(record.Body, "Log export") {
			t.Fatalf("the exporter's own report was shipped: %+v", record)
		}
	}
}

func TestAFailedLogPostIsRetriedOnceAndTheBatchIsDeliveredWithoutAWarning(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.failNextPosts(1)
	shipper := newTestShipper(t, c)

	shipper.export([]logRecord{{when: time.Now(), severity: 9, text: "INFO", body: "first lines"}})
	detached(shipper)

	if len(c.posts()) != 2 {
		t.Fatalf("want the failed post and its retry, got %d posts", len(c.posts()))
	}
	if strings.Contains(logs.String(), "Log export") {
		t.Fatalf("a retry that worked is not reported: %q", logs.String())
	}
}

func TestABatchThatFailsTwiceIsDroppedAndReportedOnce(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.failNextPosts(2)
	shipper := newTestShipper(t, c)

	shipper.export([]logRecord{{when: time.Now(), severity: 9, text: "INFO", body: "lost"}})
	if len(c.posts()) != 2 || strings.Count(logs.String(), "Log export failed") != 1 {
		t.Fatalf("want 2 posts and one warning, got %d posts, log %q", len(c.posts()), logs.String())
	}
	shipper.export([]logRecord{{when: time.Now(), severity: 9, text: "INFO", body: "later"}})
	detached(shipper)
	if !strings.Contains(logs.String(), "Log export recovered") || len(c.posts()) != 3 {
		t.Fatalf("want recovery after one more post, got %d posts, log %q", len(c.posts()), logs.String())
	}
}

func TestAnUnreachableLogCollectorIsAnExportErrorNotACrash(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	endpoint := c.logsEndpoint()
	c.server.Close()
	shipper, _ := newLogShipper(TraceConfig{Enabled: true, Endpoint: endpoint}, &http.Client{Timeout: time.Second})
	shipper.export([]logRecord{{when: time.Now(), body: "x"}})
	shipper.shutdown()
	if !strings.Contains(logs.String(), "Log export failed") {
		t.Fatalf("log %q", logs.String())
	}
}

// ---- through realMain ----------------------------------------------------------------------

func TestOnceShipsItsLogsAndFlushesThemBeforeTheProcessExits(t *testing.T) {
	c := newCollector(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_LOGS_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", c.server.URL)
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 0 {
		t.Fatalf("exit %d", code)
	}
	got, _, _ := shippedLogs(t, c)
	if len(got) != 1 || !strings.HasPrefix(got[0].Body, "rpst issued") {
		t.Fatalf("records %+v", got)
	}
	if logShip != nil {
		t.Fatal("the shipper was left installed")
	}
}

func TestOnceThatFailsShipsItsErrorLineWithTheSpanIds(t *testing.T) {
	logCollector, traceCollector := newCollector(t), newCollector(t)
	bad := reply{status: 401, body: "no"}
	fake := newFakeDomain(t, bad, bad, bad)
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_LOGS_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", logCollector.logsEndpoint())
	t.Setenv("OTLP_TRACES_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", traceCollector.endpoint())
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 1 {
		t.Fatalf("exit %d", code)
	}
	got, _, _ := shippedLogs(t, logCollector)
	spans := decode(t, traceCollector)
	// Two warnings for the tries that were retried, then the error line of the last one.
	if len(got) != 3 || got[0].Text != "WARN" || got[1].Text != "WARN" {
		t.Fatalf("records %+v", got)
	}
	last := got[2]
	if last.Text != "ERROR" || !strings.HasPrefix(last.Body, "RPST exchange failed:") ||
		last.TraceID != spans.spans["rpst_sidecar.refresh"]["traceId"] ||
		last.SpanID != spans.spans["rpst_sidecar.refresh"]["spanId"] {
		t.Fatalf("records %+v, refresh span %v", got, spans.spans["rpst_sidecar.refresh"])
	}
}

func TestMisconfiguredLogExportWarnsAndTheSidecarStillExchanges(t *testing.T) {
	logs := captureLog(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_LOGS_ENABLED", "true")
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(logs.String(), "running without log export") || len(fake.calls()) != 1 {
		t.Fatalf("%d calls, log %q", len(fake.calls()), logs.String())
	}
}

func TestTheLoopAnnouncesLogExportAndShipsOnStop(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_LOGS_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", c.server.URL)
	ctx, stop := context.WithCancel(context.Background())
	done := make(chan int)
	go func() { done <- realMain(ctx, nil, &bytes.Buffer{}) }()
	deadline := time.Now().Add(5 * time.Second)
	for len(fake.calls()) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	stop()
	if code := <-done; code != 0 {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(logs.String(), "Log export is on") {
		t.Fatalf("log %q", logs.String())
	}
	var bodies []string
	got, _, _ := shippedLogs(t, c)
	for _, record := range got {
		bodies = append(bodies, record.Body)
	}
	joined := strings.Join(bodies, "\n")
	for _, want := range []string{"Initializing RPST sidecar", "Log export is on", "rpst issued", "Stopping"} {
		if !strings.Contains(joined, want) {
			t.Fatalf("%q was not shipped: %q", want, joined)
		}
	}
}
