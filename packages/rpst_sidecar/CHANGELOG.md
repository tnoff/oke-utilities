# Changelog

All notable changes to `rpst-sidecar` (`packages/rpst_sidecar`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.0] - 2026-12-29

### Changed

- A refresh span now carries `exhausted="true"` when it fails as the 3rd failure in a row: the third failed exchange of a loop, or the last try of a `--once` run (which makes 3). It is set only then, never `false`, so a failure that the next try fixed has no label. The collector can then turn it into a span-metrics label, and an alert can fire on a failure that the retries did not absorb without reading logs: span metrics carry no pod or ServiceAccount, so they could not tell that failure from one that recovered a second later (the 12-24 and 12-29 pages). The count restarts on the first good refresh and lives in the process, so a restarted sidecar starts at 0.

## [0.6.0] - 2026-12-27

### Changed

- `--once` (the rpst-canary and the CronJob sidecars such as audit-watch) now makes up to 3 exchange tries, waiting about 2s and then 4s between them, before it exits 1. It had one try, so a single slow or failed call to the identity domain failed the whole Job: the 12-24 audit-watch 401 after 10s and the 12-26 canary timeout after 30s were each one blip in about 3,400 exchanges that week, and the next run succeeded. The line logged between tries is `RPST exchange failed on try N of 3`, not the `(attempt N)` form RPST Exchange Failing counts; the failed tries still show as error spans.
- The token endpoint call timeout is now `RPST_REQUEST_TIMEOUT` seconds (default 10, was a fixed 30, maximum 120). Over a week about 90% of exchanges took 1.4s or less and about 4 in 3,400 took over 10s, so 30s mostly waited on calls that were not going to answer; three 10s tries fit the canary Job's 120s deadline where three 30s ones would nearly fill it.

## [0.5.2] - 2026-12-22

### Changed

- A span export that fails is retried once after 2 seconds before the batch is dropped, as log export already was. A pod's first request to the collector can time out while its network is still coming up, which would have dropped the first refresh span once tracing is turned on. The retry code is shared by the log and span exporters.

## [0.5.1] - 2026-12-21

### Changed

- A log export that fails is retried once after 2 seconds before the batch is dropped. A pod's first request to the collector can time out while its network is still coming up, and the batch holding its first lines (`Initializing`, `Log export is on`) was lost; it happened in 8 of 12 sidecars when every pod restarted at once.

## [0.5.0] - 2026-12-21

### Changed

- Added opt-in log export: with `OTLP_LOGS_ENABLED=true` and a collector endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`, or `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT`) every log line is also sent as an OTLP log record, over the same standard-library JSON exporter as the spans, so the binary is still dependency-free. The stdout lines are unchanged. Records carry the real severity (`INFO`, `WARN`, `ERROR`) and, for the lines about a refresh, that refresh span's trace and span id when tracing is on too. Off by default; a bad endpoint or a down collector never affects an exchange, and the exporter's own failures go to stdout only.

## [0.4.0] - 2026-12-20

### Changed

- Add opt-in tracing: with `OTLP_TRACES_ENABLED=true` and `OTEL_EXPORTER_OTLP_ENDPOINT` set, each refresh sends an `rpst_sidecar.refresh` span with an `rpst_sidecar.exchange` client span (the identity domain's HTTP status; error status on failure; `OK` on success), over OTLP/HTTP JSON written with the standard library, so the binary is still dependency-free. Off by default, the behaviour is unchanged without it, and a bad endpoint or a down collector never affects an exchange. Also adds `telemetry.yaml` and a telemetry page for the sidecar, and tests that pin the log lines Grafana matches as text.

## [0.3.1] - 2026-12-11

### Changed

- chore(deps): update golang docker tag to v1.27.5

## [0.3.0] - 2026-11-25

### Changed

- Removed the `python` link and the `-m rpst_sidecar` argument shim: `python -m rpst_sidecar ...` no longer works, call `rpst-sidecar ...` (every manifest in docker-apps already does).

## [0.2.0] - 2026-11-24

### Changed

- Rewritten in Go (standard library only) on a distroless image, replacing Python and `cryptography`. Env vars, output files, `--check`/`--once`, exit codes and log lines are unchanged. Redirects from the token endpoint are no longer followed. `python -m rpst_sidecar ...` still works through a `python` link to the binary until manifests move to `rpst-sidecar ...`. New `--version` flag.

## [0.1.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`rpst_sidecar-v0.1.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
