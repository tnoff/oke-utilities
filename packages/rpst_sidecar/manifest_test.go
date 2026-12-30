package main

import (
	"bytes"
	"context"
	"os"
	"regexp"
	"sort"
	"strings"
	"testing"
)

// The sidecar is Go, so the otel-contract pytest plugin cannot observe it. These tests keep the names in
// telemetry.yaml in step with the code, which is all a hand-written manifest can be checked for here.

var (
	manifestSpanKey   = regexp.MustCompile(`^  ([A-Za-z0-9_.]+):$`)
	manifestAttribute = regexp.MustCompile(`^      ([A-Za-z0-9_.]+):$`)
)

func manifestLines(t *testing.T) []string {
	t.Helper()
	data, err := os.ReadFile("telemetry.yaml")
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(string(data), "\n")
}

// declaredSpans maps each span in the manifest to the attribute keys it lists.
func declaredSpans(t *testing.T) map[string][]string {
	t.Helper()
	spans := map[string][]string{}
	inSpans, current, inAttributes := false, "", false
	for _, line := range manifestLines(t) {
		if strings.HasPrefix(line, "spans:") {
			inSpans = true
			continue
		}
		if inSpans && line != "" && !strings.HasPrefix(line, " ") && !strings.HasPrefix(line, "#") {
			inSpans = false
		}
		if !inSpans {
			continue
		}
		if m := manifestSpanKey.FindStringSubmatch(line); m != nil {
			current, inAttributes = m[1], false
			spans[current] = nil
			continue
		}
		if strings.HasPrefix(line, "    ") && !strings.HasPrefix(line, "     ") {
			inAttributes = strings.HasPrefix(strings.TrimSpace(line), "attributes:")
			continue
		}
		if m := manifestAttribute.FindStringSubmatch(line); m != nil && inAttributes {
			spans[current] = append(spans[current], m[1])
		}
	}
	return spans
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}

func TestTheManifestDeclaresExactlyTheSpansTheSidecarEmits(t *testing.T) {
	declared := sortedKeys(declaredSpans(t))
	want := []string{spanExchange, spanRefresh}
	if strings.Join(declared, ",") != strings.Join(want, ",") {
		t.Fatalf("telemetry.yaml declares %v, the code emits %v", declared, want)
	}
}

// failureOnlyAttributes are declared but never set by a good refresh, which is the scenario the next test runs.
var failureOnlyAttributes = map[string]bool{"exhausted": true}

func withoutFailureOnly(listed []string) []string {
	var out []string
	for _, name := range listed {
		if !failureOnlyAttributes[name] {
			out = append(out, name)
		}
	}
	return out
}

func TestTheManifestListsTheAttributesARefreshReallySets(t *testing.T) {
	c := newCollector(t)
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("a", testNow, testNow+3*3600)))
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatal(err)
	}
	tracing.shutdown()

	declared := declaredSpans(t)
	for name, span := range decode(t, c).spans {
		emitted := sortedKeys(attrs(t, span))
		listed := withoutFailureOnly(declared[name])
		sort.Strings(listed)
		if strings.Join(emitted, ",") != strings.Join(listed, ",") {
			t.Errorf("%s: the span sets %v, telemetry.yaml lists %v", name, emitted, listed)
		}
	}
}

func TestTheManifestNamesTheLoggerServiceAndOutcomes(t *testing.T) {
	text := strings.Join(manifestLines(t), "\n")
	for _, want := range []string{
		"\n  " + loggerName + ":\n",
		"\nservice: " + defaultTraceService + "\n",
		"\nsource: manual\n",
		"- exchange_failed\n", "- ok\n", "- write_failed\n",
	} {
		if !strings.Contains(text, want) {
			t.Errorf("telemetry.yaml lacks %q", strings.TrimSpace(want))
		}
	}
}

// These are the patterns tnoff/docker-apps matches as text in Loki (monitoring/grafana/rules.yaml and
// dashboards.yaml). Rewording the lines blanks those panels and silences the RPST Exchange Failing alert,
// so the tests apply the same patterns to what the sidecar really logs.
var (
	exchangeFailingAlert   = regexp.MustCompile(`RPST exchange failed \(attempt ([89]|[1-9][0-9]+)\)`)
	issuedByServiceAccount = regexp.MustCompile(`service_account=(?P<sa>\S+)`)
)

func TestTheExchangeFailingAlertPatternMatchesFromTheEighthAttempt(t *testing.T) {
	logs := captureLog(t)
	sidecar, _, _ := newTestSidecar(t, repeat(reply{status: 503, body: "down"}, 10)...)
	ctx, _ := stopAfter(sidecar, 10)
	sidecar.run(ctx)

	var matched []string
	for _, line := range strings.Split(logs.String(), "\n") {
		if !strings.Contains(line, "RPST exchange failed") {
			continue
		}
		if !strings.Contains(line, " - "+loggerName+" - WARNING - ") {
			t.Errorf("not a WARNING from %s: %q", loggerName, line)
		}
		if exchangeFailingAlert.MatchString(line) {
			matched = append(matched, line)
		}
	}
	if len(matched) != 3 || !strings.Contains(matched[0], "(attempt 8)") || !strings.Contains(matched[2], "(attempt 10)") {
		t.Fatalf("the alert pattern matched %d lines, want attempts 8, 9 and 10: %q", len(matched), matched)
	}
}

func TestTheIssuedLineNamesTheServiceAccountTheDashboardGroupsBy(t *testing.T) {
	logs := captureLog(t)
	sidecar, _, _ := newTestSidecar(t, ok(rpstFor("a", testNow, testNow+3600)))
	if _, err := sidecar.refreshOnce(); err != nil {
		t.Fatal(err)
	}
	for _, line := range strings.Split(logs.String(), "\n") {
		if strings.Contains(line, "rpst issued") {
			if m := issuedByServiceAccount.FindStringSubmatch(line); m == nil || m[1] != "bot" {
				t.Fatalf("no service_account=bot in %q", line)
			}
			return
		}
	}
	t.Fatalf("no 'rpst issued' line in %q", logs.String())
}

func TestTheCanaryFailureLineKeepsItsColon(t *testing.T) {
	logs := captureLog(t)
	bad := reply{status: 401, body: "no"}
	fake := newFakeDomain(t, bad, bad, bad)
	envFor(t, testConfig(t, fake.server.URL), fake)
	if code := realMain(context.Background(), []string{"--once"}, &bytes.Buffer{}); code != 1 {
		t.Fatalf("exit %d", code)
	}
	if !strings.Contains(logs.String(), " - ERROR - RPST exchange failed: ") {
		t.Fatalf("log %q", logs.String())
	}
}

func TestTheManifestListsTheExhaustedAttributeAFailedRefreshSets(t *testing.T) {
	c := newCollector(t)
	sidecar, _, _ := newTestSidecar(t, repeat(reply{status: 503, body: "down"}, exhaustedAfter)...)
	tracing := newTestTracer(t, c)
	sidecar.tracer = tracing
	for i := 0; i < exhaustedAfter; i++ {
		_, _ = sidecar.refreshOnce()
	}
	tracing.shutdown()

	listed := declaredSpans(t)[spanRefresh]
	if !strings.Contains(strings.Join(listed, ","), "exhausted") {
		t.Fatalf("telemetry.yaml lists %v for %s, not exhausted", listed, spanRefresh)
	}
	if got := attrs(t, decode(t, c).spans[spanRefresh])["exhausted"]; got != "true" {
		t.Fatalf("exhausted = %v", got)
	}
}
