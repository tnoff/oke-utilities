package main

import (
	"context"
	"crypto/rsa"
	"errors"
	"fmt"
	"math"
	"math/rand/v2"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	rpstFile       = "rpst"
	privateKeyFile = "private.pem"
	fileMode       = 0o640

	backoffStart = 2.0
	backoffCap   = 120.0

	// --once makes this many exchange attempts before it gives up.
	onceAttempts = 3

	// A refresh that fails as the Nth failure in a row or later carries exhausted=true on its span: the retries
	// did not absorb it. It is the same count as --once's tries, so the last try of a --once run is the first.
	exhaustedAfter = onceAttempts

	// --check fails when the token has less than this many seconds left.
	checkMinRemaining = 60
)

// Seams for tests.
var (
	now    = func() float64 { return float64(time.Now().UnixNano()) / 1e9 }
	fsync  = func(f *os.File) error { return f.Sync() }
	writer = writeAtomic
	// The HTTP client a sidecar gets when none is passed in.
	clientFor = newHTTPClient
	// The first wait between --once attempts, in seconds; it doubles for the next.
	onceBackoff = backoffStart
)

// defaultJitter spreads retries over the upper half of the backoff window.
func defaultJitter(delay float64) float64 {
	return delay * (0.5 + 0.5*rand.Float64()) // not security: scheduling jitter
}

// sleepCtx waits for `seconds` or until ctx is done.
func sleepCtx(ctx context.Context, seconds float64) {
	timer := time.NewTimer(time.Duration(seconds * float64(time.Second)))
	defer timer.Stop()
	select {
	case <-ctx.Done():
	case <-timer.C:
	}
}

// writeAtomic writes `data` so a reader sees the old file or the new one, never a partial one.
func writeAtomic(path string, data []byte, mode os.FileMode) (err error) {
	handle, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".")
	if err != nil {
		return err
	}
	tmp := handle.Name()
	defer func() {
		if err != nil {
			handle.Close()
			os.Remove(tmp)
		}
	}()
	if err = handle.Chmod(mode); err != nil {
		return err
	}
	if _, err = handle.Write(data); err != nil {
		return err
	}
	if err = fsync(handle); err != nil {
		return err
	}
	if err = handle.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// iso is UTC ISO-8601, or "unknown".
func iso(timestamp float64, ok bool) string {
	if !ok {
		return "unknown"
	}
	sec, frac := math.Modf(timestamp)
	return time.Unix(int64(sec), int64(frac*1e9)).UTC().Format("2006-01-02T15:04:05Z")
}

// number is a claim as a float64; JSON booleans, strings and nulls are not numbers.
func number(claims map[string]any, name string) (float64, bool) {
	value, ok := claims[name].(float64)
	return value, ok
}

func claimString(claims map[string]any, name string) string {
	value, ok := claims[name]
	if !ok || value == nil {
		return "unknown"
	}
	return fmt.Sprint(value)
}

// lifetimeSeconds is the RPST's own exp - iat; the requested lifetime when they are unusable.
func lifetimeSeconds(claims map[string]any, fallbackMinutes int) float64 {
	iat, iatOK := number(claims, "iat")
	exp, expOK := number(claims, "exp")
	if iatOK && expOK && exp > iat {
		return exp - iat
	}
	return float64(fallbackMinutes) * 60
}

// refreshDelay is the seconds to wait after a successful exchange before the next one.
func refreshDelay(claims map[string]any, cfg Config) float64 {
	return lifetimeSeconds(claims, cfg.ExpMinutes) * cfg.RefreshFraction
}

// Sidecar is one process's worth of state: the config, the one key, and whether it is on disk yet.
type Sidecar struct {
	cfg        Config
	key        *rsa.PrivateKey
	client     *http.Client
	keyWritten bool
	// Nil unless tracing is on; a nil tracer makes every span a no-op.
	tracer *tracer
	// The span of the latest refresh (nil when tracing is off), so the lines written about its outcome carry its ids.
	lastRefresh *span
	// Failed refreshes since the last good one, this process only.
	failures int
	jitter   func(float64) float64
	sleep    func(context.Context, float64)
}

func newSidecar(cfg Config, key *rsa.PrivateKey, client *http.Client) (*Sidecar, error) {
	if key == nil {
		var err error
		if key, err = generateKey(); err != nil {
			return nil, err
		}
	}
	if client == nil {
		client = clientFor(cfg)
	}
	return &Sidecar{cfg: cfg, key: key, client: client, jitter: defaultJitter, sleep: sleepCtx}, nil
}

// refreshOnce does one exchange and write, and returns seconds until the next refresh.
//
// Fails with an *ExchangeError on an exchange failure, or a filesystem error if the volume is not writable.
func (s *Sidecar) refreshOnce() (float64, error) {
	refresh := s.tracer.start(spanRefresh, spanKindInternal, nil)
	s.lastRefresh = refresh
	refresh.set("service_account", s.cfg.ServiceAccountName)
	refresh.set("namespace", s.cfg.PodNamespace)
	refresh.set("pod", s.cfg.PodName)
	delay, outcome, err := s.refresh(refresh)
	refresh.set("outcome", outcome)
	if err != nil {
		s.failures++
		if s.failures >= exhaustedAfter {
			// Span metrics carry this as a label, so an alert can tell a failure the next try fixed (no label)
			// from one that was not. Absent, never "false", so healthy series gain nothing.
			refresh.set("exhausted", "true")
		}
		refresh.fail(err.Error())
	} else {
		s.failures = 0
		refresh.succeed()
	}
	refresh.finish()
	return delay, err
}

// refresh is refreshOnce's work. outcome says how it ended: ok, exchange_failed or write_failed.
func (s *Sidecar) refresh(parent *span) (float64, string, error) {
	call := s.tracer.start(spanExchange, spanKindClient, parent)
	rpst, saToken, err := exchange(s.cfg, s.key, s.client)
	if err != nil {
		var failure *ExchangeError
		if errors.As(err, &failure) && failure.status != 0 {
			call.set("http.status_code", failure.status)
		}
		call.fail(err.Error())
		call.finish()
		return 0, "exchange_failed", err
	}
	call.set("http.status_code", http.StatusOK)
	call.succeed()
	call.finish()
	if !s.keyWritten {
		// Once, and before the first rpst, so a reader never sees a token without its key.
		keyPEM, err := privatePEM(s.key)
		if err != nil {
			return 0, "write_failed", err
		}
		if err := writer(filepath.Join(s.cfg.OutputDir, privateKeyFile), keyPEM, fileMode); err != nil {
			return 0, "write_failed", err
		}
		s.keyWritten = true
	}
	// No trailing newline: the OCI SDK fails with "Invalid crypto padding" otherwise.
	if err := writer(filepath.Join(s.cfg.OutputDir, rpstFile), []byte(rpst), fileMode); err != nil {
		return 0, "write_failed", err
	}
	claims := jwtClaims(rpst)
	s.audit(parent, claims, jwtClaims(saToken))
	if minutes := lifetimeSeconds(claims, s.cfg.ExpMinutes) / 60; minutes > 0 {
		parent.set("lifetime_minutes", minutes)
	}
	return refreshDelay(claims, s.cfg), "ok", nil
}

// audit logs one INFO line per successful exchange: which workload got which token. No secrets.
func (s *Sidecar) audit(under *span, rpstClaims, saClaims map[string]any) {
	iat, iatOK := number(rpstClaims, "iat")
	exp, expOK := number(rpstClaims, "exp")
	lifetime := "unknown"
	if iatOK && expOK {
		lifetime = fmt.Sprintf("%.1f", (exp-iat)/60)
	}
	logInfoIn(
		under,
		"rpst issued jti=%s sub=%s namespace=%s pod=%s service_account=%s issued=%s expires=%s lifetime_minutes=%s",
		claimString(rpstClaims, "jti"),
		claimString(saClaims, "sub"),
		s.cfg.PodNamespace,
		s.cfg.PodName,
		s.cfg.ServiceAccountName,
		iso(iat, iatOK),
		iso(exp, expOK),
		lifetime,
	)
}

// run refreshes until ctx is done. Failures are retried forever with backoff.
func (s *Sidecar) run(ctx context.Context) int {
	failures := 0
	for ctx.Err() == nil {
		delay, err := s.refreshOnce()
		if err != nil {
			failures++
			delay = s.jitter(math.Min(backoffCap, backoffStart*math.Pow(2, float64(failures-1))))
			logWarningIn(s.lastRefresh, "RPST exchange failed (attempt %d), retrying in %.1fs: %v", failures, delay, err)
		} else {
			failures = 0
			logInfoIn(s.lastRefresh, "Next refresh in %.0fs", delay)
		}
		s.sleep(ctx, delay)
	}
	logInfo("Stopping")
	return 0
}

// runOnce is the --once exchange: up to onceAttempts tries, waiting the same jittered 2s, 4s backoff as run
// between them, and returns the last error when all fail. A canary or CronJob sidecar has no later refresh to
// fall back on, so one slow or failed call to the identity domain would otherwise fail the whole Job. Each try
// is its own refresh span, so the failed ones still show in the span metrics. The line logged between tries
// deliberately does not contain "failed (attempt N)", which is what RPST Exchange Failing counts.
func (s *Sidecar) runOnce(ctx context.Context) error {
	var err error
	for attempt := 1; attempt <= onceAttempts; attempt++ {
		if _, err = s.refreshOnce(); err == nil {
			return nil
		}
		if attempt == onceAttempts || ctx.Err() != nil {
			break
		}
		delay := s.jitter(onceBackoff * math.Pow(2, float64(attempt-1)))
		logWarningIn(s.lastRefresh, "RPST exchange failed on try %d of %d, retrying in %.1fs: %v",
			attempt, onceAttempts, delay, err)
		s.sleep(ctx, delay)
	}
	return err
}

// check says why the output is not healthy, or "" when it is.
func check(cfg Config) string {
	rpstPath := filepath.Join(cfg.OutputDir, rpstFile)
	keyPath := filepath.Join(cfg.OutputDir, privateKeyFile)
	data, err := os.ReadFile(rpstPath)
	if err != nil {
		return fmt.Sprintf("cannot read %s: %v", rpstPath, err)
	}
	if !isASCII(data) {
		return fmt.Sprintf("cannot read %s: not ASCII", rpstPath)
	}
	if info, err := os.Stat(keyPath); err != nil || !info.Mode().IsRegular() {
		return fmt.Sprintf("%s does not exist", keyPath)
	}
	exp, ok := number(jwtClaims(strings.TrimSpace(string(data))), "exp")
	if !ok {
		return "rpst has no usable exp claim"
	}
	remaining := exp - now()
	if remaining <= checkMinRemaining {
		return fmt.Sprintf("rpst expires in %.0fs (needs more than %ds)", remaining, checkMinRemaining)
	}
	return ""
}

func isASCII(data []byte) bool {
	for _, b := range data {
		if b > 0x7f {
			return false
		}
	}
	return true
}
