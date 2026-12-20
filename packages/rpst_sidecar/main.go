// Command rpst-sidecar trades a projected ServiceAccount token for an OCI resource principal
// session token (RPST) on a loop.
//
// It runs forever beside the main container: exchange the token, write it and its private key
// to a shared memory-backed volume, sleep, repeat (tnoff/terraform#191). `--check` is the exec
// probe and `--once` a single-exchange canary.
package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"
)

var (
	// Set at build time from packages/rpst_sidecar/VERSION (see the Dockerfile).
	version = "dev"

	logOut io.Writer = os.Stdout
	logMu  sync.Mutex
)

// loggerName is the logger every line names, as the Python sidecar's logging did; telemetry.yaml declares it.
const loggerName = "rpst_sidecar.main"

// The same line shape the Python sidecar's logging.basicConfig produced, so log queries keep matching.
func logLine(level, format string, args ...any) {
	logMu.Lock()
	defer logMu.Unlock()
	stamp := time.Now().Format("2006-01-02 15:04:05.000")
	stamp = strings.Replace(stamp, ".", ",", 1)
	fmt.Fprintf(logOut, "%s - %s - %s - %s\n", stamp, loggerName, level, fmt.Sprintf(format, args...))
}

func logInfo(format string, args ...any)    { logLine("INFO", format, args...) }
func logWarning(format string, args ...any) { logLine("WARNING", format, args...) }
func logError(format string, args ...any)   { logLine("ERROR", format, args...) }

// realMain runs the sidecar, or with --check, probes the files it wrote. Returns the exit code.
func realMain(ctx context.Context, args []string, stdout io.Writer) int {
	flags := flag.NewFlagSet("rpst-sidecar", flag.ContinueOnError)
	checkFlag := flags.Bool("check", false, "exit 0 only if a fresh RPST is on disk")
	onceFlag := flags.Bool("once", false,
		"do one token exchange and exit 0 on success, 1 on failure (a canary for the whole chain)")
	versionFlag := flags.Bool("version", false, "print the version and exit")
	if err := flags.Parse(args); err != nil {
		if err == flag.ErrHelp {
			return 0
		}
		return 2
	}
	if flags.NArg() > 0 {
		fmt.Fprintf(flags.Output(), "unexpected arguments: %s\n", strings.Join(flags.Args(), " "))
		return 2
	}

	if *versionFlag {
		fmt.Fprintln(stdout, version)
		return 0
	}

	cfg, err := configFromEnv()
	if err != nil {
		logError("Bad configuration: %v", err)
		return 1
	}

	if *checkFlag {
		if problem := check(cfg); problem != "" {
			fmt.Fprintf(stdout, "unhealthy: %s\n", problem)
			return 1
		}
		return 0
	}

	sidecar, err := newSidecar(cfg, nil, nil)
	if err != nil {
		logError("Cannot generate a key: %v", err)
		return 1
	}
	traceCfg := traceConfigFromEnv()
	tracing, warning := newTracer(traceCfg, nil)
	if warning != "" {
		logWarning("%s", warning)
	}
	sidecar.tracer = tracing
	// The spans of the last refresh, or of a --once run, are still queued when the process is leaving.
	defer tracing.shutdown()

	if *onceFlag {
		if _, err := sidecar.refreshOnce(); err != nil {
			logError("RPST exchange failed: %v", err)
			return 1
		}
		return 0
	}

	logInfo("Initializing RPST sidecar %s for %s/%s", version, cfg.PodNamespace, cfg.PodName)
	if tracing != nil {
		logInfo("Tracing is on: spans go to %s as service %s", traceCfg.Endpoint, traceCfg.ServiceName)
	}
	return sidecar.run(ctx)
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	code := realMain(ctx, os.Args[1:], os.Stdout)
	stop()
	os.Exit(code)
}
