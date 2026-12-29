package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync"
	"testing"
	"time"
)

// collector is a plain-HTTP OTLP endpoint that records what is posted to it.
type collector struct {
	server *httptest.Server
	mu     sync.Mutex
	bodies [][]byte
	paths  []string
	types  []string
	status int
	// failNext is how many of the next posts are answered 503 whatever status says (they are still recorded).
	failNext int
}

func newCollector(t *testing.T) *collector {
	t.Helper()
	c := &collector{status: 200}
	c.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		c.mu.Lock()
		c.bodies = append(c.bodies, body)
		c.paths = append(c.paths, r.URL.Path)
		c.types = append(c.types, r.Header.Get("Content-Type"))
		status := c.status
		if c.failNext > 0 {
			c.failNext--
			status = 503
		}
		c.mu.Unlock()
		w.WriteHeader(status)
	}))
	t.Cleanup(c.server.Close)
	return c
}

func (c *collector) setStatus(status int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.status = status
}

func (c *collector) failNextPosts(n int) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.failNext = n
}

func (c *collector) posts() [][]byte {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([][]byte(nil), c.bodies...)
}

func (c *collector) endpoint() string { return c.server.URL + "/v1/traces" }

// exported is every span the collector received, by name, and the resource and scope of the first post.
type exported struct {
	spans    map[string]map[string]any
	resource map[string]any
	scope    map[string]any
}

func decode(t *testing.T, c *collector) exported {
	t.Helper()
	out := exported{spans: map[string]map[string]any{}}
	for i, body := range c.posts() {
		var request struct {
			ResourceSpans []struct {
				Resource   map[string]any `json:"resource"`
				ScopeSpans []struct {
					Scope map[string]any   `json:"scope"`
					Spans []map[string]any `json:"spans"`
				} `json:"scopeSpans"`
			} `json:"resourceSpans"`
		}
		if err := json.Unmarshal(body, &request); err != nil {
			t.Fatalf("post %d is not JSON: %v", i, err)
		}
		for _, rs := range request.ResourceSpans {
			for _, ss := range rs.ScopeSpans {
				if i == 0 {
					out.resource, out.scope = rs.Resource, ss.Scope
				}
				for _, span := range ss.Spans {
					out.spans[span["name"].(string)] = span
				}
			}
		}
	}
	return out
}

// attrs flattens an OTLP attribute list into key -> the one value it holds.
func attrs(t *testing.T, holder map[string]any) map[string]any {
	t.Helper()
	out := map[string]any{}
	list, _ := holder["attributes"].([]any)
	for _, item := range list {
		entry := item.(map[string]any)
		for _, value := range entry["value"].(map[string]any) {
			out[entry["key"].(string)] = value
		}
	}
	return out
}

func statusCode(span map[string]any) float64 {
	return span["status"].(map[string]any)["code"].(float64)
}

func newTestTracer(t *testing.T, c *collector) *tracer {
	t.Helper()
	tracing, warning := newTracer(TraceConfig{Enabled: true, Endpoint: c.endpoint(), ServiceName: "rpst-sidecar"}, nil)
	if tracing == nil || warning != "" {
		t.Fatalf("no tracer: %q", warning)
	}
	t.Cleanup(tracing.shutdown)
	return tracing
}

// ---- configuration ---------------------------------------------------------------------

func TestTracingIsOffByDefault(t *testing.T) {
	cleanEnv(t)
	cfg := traceConfigFromEnv()
	if cfg.Enabled || cfg.Endpoint != "" || cfg.ServiceName != "rpst-sidecar" || len(cfg.Resource) != 0 {
		t.Fatalf("%+v", cfg)
	}
	if tracing, warning := newTracer(cfg, nil); tracing != nil || warning != "" {
		t.Fatalf("off must be silent: %v %q", tracing, warning)
	}
}

func TestTraceConfigFromEnv(t *testing.T) {
	cleanEnv(t,
		"OTLP_TRACES_ENABLED", " TRUE ",
		"OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector.monitoring.svc.cluster.local:4318/",
		"OTEL_SERVICE_NAME", "rpst-canary",
		"OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=prod, team = infra,broken,=nokey",
	)
	cfg := traceConfigFromEnv()
	if !cfg.Enabled || cfg.ServiceName != "rpst-canary" {
		t.Fatalf("%+v", cfg)
	}
	if cfg.Endpoint != "http://otel-collector.monitoring.svc.cluster.local:4318/v1/traces" {
		t.Fatalf("endpoint %q", cfg.Endpoint)
	}
	if len(cfg.Resource) != 2 || cfg.Resource["deployment.environment"] != "prod" || cfg.Resource["team"] != "infra" {
		t.Fatalf("resource %v", cfg.Resource)
	}
}

func TestTracesEndpointWinsAndEmptyServiceNameFallsBack(t *testing.T) {
	cleanEnv(t,
		"OTEL_EXPORTER_OTLP_ENDPOINT", "http://base:4318",
		"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://traces:4318/custom",
		"OTEL_SERVICE_NAME", "  ",
	)
	cfg := traceConfigFromEnv()
	if cfg.Endpoint != "http://traces:4318/custom" || cfg.ServiceName != "rpst-sidecar" {
		t.Fatalf("%+v", cfg)
	}
}

func TestOnlyTrueTurnsTracingOn(t *testing.T) {
	for _, value := range []string{"false", "1", "yes", ""} {
		cleanEnv(t, "OTLP_TRACES_ENABLED", value)
		if traceConfigFromEnv().Enabled {
			t.Fatalf("%q turned tracing on", value)
		}
	}
}

func TestUnusableEndpointRunsUntracedWithAWarning(t *testing.T) {
	for _, endpoint := range []string{"", "collector:4318", "ftp://collector/v1/traces", "http://", "://bad"} {
		tracing, warning := newTracer(TraceConfig{Enabled: true, Endpoint: endpoint}, nil)
		if tracing != nil || !strings.Contains(warning, "without tracing") {
			t.Fatalf("endpoint %q: tracer %v, warning %q", endpoint, tracing, warning)
		}
	}
}

// ---- no-ops ----------------------------------------------------------------------------

func TestANilTracerAndANilSpanDoNothing(t *testing.T) {
	var tracing *tracer
	s := tracing.start("x", spanKindInternal, nil)
	if s != nil {
		t.Fatal("a nil tracer must give a nil span")
	}
	s.set("k", "v")
	s.succeed()
	s.fail("boom")
	s.finish()
	tracing.shutdown()
}

func TestShutdownIsRepeatableAndLateSpansAreDropped(t *testing.T) {
	c := newCollector(t)
	tracing := newTestTracer(t, c)
	tracing.shutdown()
	tracing.shutdown()
	tracing.start("late", spanKindInternal, nil).finish()
	if len(c.posts()) != 0 {
		t.Fatalf("a span after shutdown was exported")
	}
}

func TestAFullQueueDropsInsteadOfBlocking(t *testing.T) {
	tracing := &tracer{queue: make(chan *span, 1)}
	for i := 0; i < 3; i++ {
		tracing.start("x", spanKindInternal, nil).finish()
	}
	if len(tracing.queue) != 1 {
		t.Fatalf("%d queued", len(tracing.queue))
	}
}

func TestShutdownGivesUpWhenTheWorkerIsStuck(t *testing.T) {
	logs := captureLog(t)
	previous := flushTimeout
	flushTimeout = 20 * time.Millisecond
	t.Cleanup(func() { flushTimeout = previous })
	(&tracer{queue: make(chan *span, 1), done: make(chan struct{})}).shutdown()
	if !strings.Contains(logs.String(), "did not finish") {
		t.Fatalf("log %q", logs.String())
	}
}

func TestSpansGetFreshRandomIDs(t *testing.T) {
	tracing := &tracer{queue: make(chan *span, 4)}
	a, b := tracing.start("a", spanKindInternal, nil), tracing.start("b", spanKindInternal, nil)
	child := tracing.start("c", spanKindClient, a)
	if len(a.traceID) != 32 || len(a.spanID) != 16 || a.traceID == b.traceID || a.spanID == b.spanID {
		t.Fatalf("%+v %+v", a, b)
	}
	if child.traceID != a.traceID || child.parentID != a.spanID || child.spanID == a.spanID {
		t.Fatalf("child %+v of %+v", child, a)
	}
}

// ---- what a refresh exports --------------------------------------------------------------

func TestARefreshExportsARefreshSpanWithAnExchangeChild(t *testing.T) {
	c := newCollector(t)
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("jti-1", testNow, testNow+3*3600)))
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing

	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatal(err)
	}
	tracing.shutdown()

	got := decode(t, c)
	refresh, exchange := got.spans["rpst_sidecar.refresh"], got.spans["rpst_sidecar.exchange"]
	if refresh == nil || exchange == nil || len(got.spans) != 2 {
		t.Fatalf("spans %v", got.spans)
	}
	if refresh["traceId"] != exchange["traceId"] || exchange["parentSpanId"] != refresh["spanId"] {
		t.Fatalf("not one trace: %v / %v", refresh, exchange)
	}
	if _, hasParent := refresh["parentSpanId"]; hasParent {
		t.Fatal("the refresh span is the root")
	}
	if refresh["kind"].(float64) != spanKindInternal || exchange["kind"].(float64) != spanKindClient {
		t.Fatalf("kinds %v %v", refresh["kind"], exchange["kind"])
	}
	if statusCode(refresh) != statusOK || statusCode(exchange) != statusOK {
		t.Fatalf("statuses %v %v", refresh["status"], exchange["status"])
	}
	want := map[string]any{"service_account": "bot", "namespace": "apps", "pod": "pod-1", "outcome": "ok", "lifetime_minutes": 180.0}
	have := attrs(t, refresh)
	for key, value := range want {
		if have[key] != value {
			t.Fatalf("refresh attribute %s = %v, want %v (all: %v)", key, have[key], value, have)
		}
	}
	if attrs(t, exchange)["http.status_code"] != "200" {
		t.Fatalf("exchange attributes %v", attrs(t, exchange))
	}
	if refresh["startTimeUnixNano"] == "" || refresh["endTimeUnixNano"] == "" {
		t.Fatal("no timestamps")
	}
	if c.paths[0] != "/v1/traces" || c.types[0] != "application/json" {
		t.Fatalf("posted to %s as %s", c.paths[0], c.types[0])
	}
	resource := attrs(t, got.resource)
	if resource["service.name"] != "rpst-sidecar" || resource["service.version"] != version {
		t.Fatalf("resource %v", resource)
	}
	if got.scope["name"] != "rpst_sidecar" {
		t.Fatalf("scope %v", got.scope)
	}
}

func TestResourceAttributesAreExportedAndCannotRenameTheService(t *testing.T) {
	c := newCollector(t)
	tracing, _ := newTracer(TraceConfig{
		Enabled: true, Endpoint: c.endpoint(), ServiceName: "rpst-sidecar",
		Resource: map[string]string{"deployment.environment": "prod", "service.name": "someone-else"},
	}, nil)
	tracing.start("x", spanKindInternal, nil).finish()
	tracing.shutdown()
	resource := attrs(t, decode(t, c).resource)
	if resource["deployment.environment"] != "prod" || resource["service.name"] != "rpst-sidecar" {
		t.Fatalf("resource %v", resource)
	}
}

func TestAFailedExchangeIsAnErrorSpanWithTheStatusAndNoSecrets(t *testing.T) {
	c := newCollector(t)
	secretBody := "denied the-client-secret " + saToken + " the-client-id"
	sidecar, _, cfg := newTestSidecar(t, reply{status: 401, body: secretBody})
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing

	if _, err := sidecar.refreshOnce(); err == nil {
		t.Fatal("want an error")
	}
	tracing.shutdown()

	got := decode(t, c)
	refresh, exchange := got.spans["rpst_sidecar.refresh"], got.spans["rpst_sidecar.exchange"]
	if statusCode(refresh) != statusError || statusCode(exchange) != statusError {
		t.Fatalf("statuses %v %v", refresh["status"], exchange["status"])
	}
	if attrs(t, refresh)["outcome"] != "exchange_failed" || attrs(t, exchange)["http.status_code"] != "401" {
		t.Fatalf("attributes %v / %v", attrs(t, refresh), attrs(t, exchange))
	}
	if !strings.Contains(exchange["status"].(map[string]any)["message"].(string), "HTTP 401") {
		t.Fatalf("message %v", exchange["status"])
	}
	exported := string(bytes.Join(c.posts(), nil))
	privateKey, _ := os.ReadFile(cfg.OutputDir)
	for _, secret := range []string{"the-client-secret", saToken, "BEGIN", string(privateKey)} {
		if secret != "" && strings.Contains(exported, secret) {
			t.Fatalf("the export contains %q", secret)
		}
	}
}

func TestAnExchangeWithoutAnAnswerHasNoStatusAttribute(t *testing.T) {
	c := newCollector(t)
	sidecar, fake, _ := newTestSidecar(t)
	fake.server.Close()
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	if _, err := sidecar.refreshOnce(); err == nil {
		t.Fatal("want an error")
	}
	tracing.shutdown()
	if _, has := attrs(t, decode(t, c).spans["rpst_sidecar.exchange"])["http.status_code"]; has {
		t.Fatal("no answer means no status")
	}
}

func TestBadAnswersAfterAnHTTPStatusKeepThatStatus(t *testing.T) {
	for name, answer := range map[string]reply{
		"not json": {status: 200, body: "nope"},
		"no token": {status: 200, body: `{}`},
		"204":      {status: 204},
	} {
		t.Run(name, func(t *testing.T) {
			c := newCollector(t)
			sidecar, _, _ := newTestSidecar(t, answer)
			tracing := newTestTracer(t, c)
			sidecar.tracer = tracing
			if _, err := sidecar.refreshOnce(); err == nil {
				t.Fatal("want an error")
			}
			tracing.shutdown()
			exchange := decode(t, c).spans["rpst_sidecar.exchange"]
			want := map[string]string{"not json": "200", "no token": "200", "204": "204"}[name]
			if statusCode(exchange) != statusError || attrs(t, exchange)["http.status_code"] != want {
				t.Fatalf("exchange %v", exchange)
			}
		})
	}
}

func TestAWriteFailureIsAnErrorOnTheRefreshButNotOnTheExchange(t *testing.T) {
	c := newCollector(t)
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("a", 1, 2)))
	recordWrites(t, os.ErrPermission)
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	if _, err := sidecar.refreshOnce(); err == nil {
		t.Fatal("want an error")
	}
	tracing.shutdown()
	got := decode(t, c)
	refresh, exchange := got.spans["rpst_sidecar.refresh"], got.spans["rpst_sidecar.exchange"]
	if statusCode(refresh) != statusError || statusCode(exchange) != statusOK || attrs(t, refresh)["outcome"] != "write_failed" {
		t.Fatalf("refresh %v, exchange %v", refresh, exchange)
	}
	if _, has := attrs(t, refresh)["lifetime_minutes"]; has {
		t.Fatal("a failed refresh has no lifetime")
	}
}

func TestAKeyThatCannotBeWrittenIsAWriteFailure(t *testing.T) {
	c := newCollector(t)
	sidecar, _, cfg := newTestSidecar(t, ok(rpstFor("a", 1, 2)))
	if err := os.RemoveAll(cfg.OutputDir); err != nil {
		t.Fatal(err)
	}
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	if _, err := sidecar.refreshOnce(); err == nil {
		t.Fatal("want an error")
	}
	tracing.shutdown()
	if attrs(t, decode(t, c).spans["rpst_sidecar.refresh"])["outcome"] != "write_failed" {
		t.Fatal("want write_failed")
	}
}

func TestAnUntracedSidecarExportsNothingAndStillWorks(t *testing.T) {
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("a", testNow, testNow+3600)))
	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatal(err)
	}
}

// ---- a collector that is down must not matter ---------------------------------------------

func TestACollectorThatIsDownIsLoggedOnceAndNeverBreaksTheRefresh(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.setStatus(503)
	sidecar, _, _ := newTestSidecar(t,
		ok(rpstFor("a", testNow, testNow+3600)), ok(rpstFor("b", testNow, testNow+3600)), ok(rpstFor("c", testNow, testNow+3600)))
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing

	for i := 0; i < 2; i++ {
		if _, err := sidecar.refreshOnce(); err != nil {
			t.Fatalf("refresh %d: %v", i, err)
		}
		tracing.export(nil) // the worker batches on a timer; force one export per refresh
	}
	if strings.Count(logs.String(), "Span export failed") != 1 {
		t.Fatalf("want one warning, log %q", logs.String())
	}
	c.setStatus(200)
	tracing.export(nil)
	if !strings.Contains(logs.String(), "Span export recovered") {
		t.Fatalf("log %q", logs.String())
	}
}

func TestAFailedSpanPostIsRetriedOnceAndTheBatchIsDeliveredWithoutAWarning(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.failNextPosts(1)
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("a", testNow, testNow+3600)))
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing

	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatalf("refresh: %v", err)
	}
	tracing.export(nil)

	if len(c.posts()) != 2 {
		t.Fatalf("want the failed post and its retry, got %d posts", len(c.posts()))
	}
	if strings.Contains(logs.String(), "Span export") {
		t.Fatalf("a retry that worked is not reported: %q", logs.String())
	}
}

func TestASpanBatchThatFailsTwiceIsReportedOnceAndTheNextOneRecovers(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	c.failNextPosts(2)
	tracing := newTestTracer(t, c)

	tracing.export(nil)
	if len(c.posts()) != 2 || strings.Count(logs.String(), "Span export failed") != 1 {
		t.Fatalf("want 2 posts and one warning, got %d posts, log %q", len(c.posts()), logs.String())
	}
	tracing.export(nil)
	if !strings.Contains(logs.String(), "Span export recovered") || len(c.posts()) != 3 {
		t.Fatalf("want recovery after one more post, got %d posts, log %q", len(c.posts()), logs.String())
	}
}

func TestAnUnreachableCollectorIsAnExportErrorNotACrash(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	endpoint := c.endpoint()
	c.server.Close()
	tracing, _ := newTracer(TraceConfig{Enabled: true, Endpoint: endpoint}, nil)
	tracing.start("x", spanKindInternal, nil).finish()
	tracing.shutdown()
	if !strings.Contains(logs.String(), "Span export failed") {
		t.Fatalf("log %q", logs.String())
	}
}

func TestAnUnbuildableRequestIsAnExportError(t *testing.T) {
	tracing := &tracer{endpoint: "http://[::1", client: http.DefaultClient}
	if err := tracing.post(nil); err == nil {
		t.Fatal("want an error")
	}
}

// ---- JSON shape -----------------------------------------------------------------------------

func TestAttributeValueTypes(t *testing.T) {
	type custom struct{}
	list := attributesJSON([]attribute{{"s", "x"}, {"i", 7}, {"f", 1.5}, {"b", true}, {"o", custom{}}})
	body, _ := json.Marshal(list)
	for _, want := range []string{
		`{"key":"s","value":{"stringValue":"x"}}`,
		`{"key":"i","value":{"intValue":"7"}}`,
		`{"key":"f","value":{"doubleValue":1.5}}`,
		`{"key":"b","value":{"boolValue":true}}`,
		`{"key":"o","value":{"stringValue":"{}"}}`,
	} {
		if !strings.Contains(string(body), want) {
			t.Fatalf("%s is missing from %s", want, body)
		}
	}
}

// ---- wiring in realMain ------------------------------------------------------------------------

func TestOnceFlushesItsSpansBeforeTheProcessExits(t *testing.T) {
	c := newCollector(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_TRACES_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", c.server.URL)
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if got := decode(t, c); len(got.spans) != 2 {
		t.Fatalf("spans %v", got.spans)
	}
}

func TestOnceThatFailsStillFlushesItsSpans(t *testing.T) {
	c := newCollector(t)
	bad := reply{status: 401, body: "no"}
	fake := newFakeDomain(t, bad, bad, bad)
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_TRACES_ENABLED", "true")
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", c.server.URL)
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 1 {
		t.Fatalf("exit %d", code)
	}
	if statusCode(decode(t, c).spans["rpst_sidecar.refresh"]) != statusError {
		t.Fatal("the failed refresh was not exported as an error")
	}
}

func TestMisconfiguredTracingWarnsAndTheSidecarStillExchanges(t *testing.T) {
	logs := captureLog(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_TRACES_ENABLED", "true")
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(logs.String(), "running without tracing") || len(fake.calls()) != 1 {
		t.Fatalf("%d calls, log %q", len(fake.calls()), logs.String())
	}
}

func TestTheLoopAnnouncesTracingAndExportsOnStop(t *testing.T) {
	logs := captureLog(t)
	c := newCollector(t)
	fake := newFakeDomain(t, ok(rpstFor("a", testNow, testNow+3600)))
	envFor(t, testConfig(t, fake.server.URL), fake)
	t.Setenv("OTLP_TRACES_ENABLED", "true")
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
	if !strings.Contains(logs.String(), "Tracing is on") || len(decode(t, c).spans) != 2 {
		t.Fatalf("log %q", logs.String())
	}
}

func TestOnlyTheThirdFailureInARowIsMarkedExhaustedAndASuccessStartsTheCountOver(t *testing.T) {
	good := ok(rpstFor("a", testNow, testNow+3*3600))
	bad := reply{status: 503, body: "down"}
	// fail, fail, ok, fail, fail, fail, fail
	sidecar, _, _ := newTestSidecar(t, bad, bad, good, bad, bad, bad, bad)
	want := []bool{false, false, false, false, false, true, true}
	for i, exhausted := range want {
		c := newCollector(t)
		tracing := newTestTracer(t, c)
		sidecar.tracer = tracing
		_, _ = sidecar.refreshOnce()
		tracing.shutdown()
		_, has := attrs(t, decode(t, c).spans[spanRefresh])["exhausted"]
		if has != exhausted {
			t.Fatalf("refresh %d: exhausted set = %v, want %v", i+1, has, exhausted)
		}
	}
}

func TestTheLastTryOfAOnceRunIsExhaustedSoACanaryFailureIsSeenOnTheSpanMetrics(t *testing.T) {
	c := newCollector(t)
	bad := reply{status: 503, body: "down"}
	sidecar, _, _ := newTestSidecar(t, bad, bad, bad)
	sidecar.sleep = func(context.Context, float64) {}
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	if err := sidecar.runOnce(context.Background()); err == nil {
		t.Fatal("want an error")
	}
	tracing.shutdown()
	exhausted := 0
	for _, body := range c.posts() {
		exhausted += strings.Count(string(body), `"key":"exhausted"`)
	}
	if exhausted != 1 {
		t.Fatalf("%d spans marked exhausted, want 1 (the third try)", exhausted)
	}
}
