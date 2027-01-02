# Changelog

All notable changes to `oke-scan` (`packages/scan`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.5] - 2027-01-02

### Changed

- Bumped tnoff/dappertable to v1.1.19

## [0.4.4] - 2027-01-01

### Changed

- Bumped tnoff/oke-utilities to v0.5.0

## [0.4.3] - 2026-12-31

### Changed

- Bumped tnoff/dappertable to v1.1.18

## [0.4.2] - 2026-12-29

### Changed

- Trivy in the image moves from v0.70.0 to v0.77.0. Trivy's own Go dependencies make up nearly all of the image's vulnerability findings (including a CRITICAL in `grpc-gateway/v2`), and Renovate never saw the pin, because it is an `ARG` passed to an install script rather than a `FROM` line. A regex manager now tracks it, on the `dev-` prefix so each Trivy bump cuts a release. The install script is also fetched from the pinned release tag instead of `main`. The flags the scanner passes (`--download-db-only`, `--skip-db-update`, `--ignore-unfixed`, `--scanners`, `--platform`, `--format json`) all exist in v0.77.0.

## [0.4.1] - 2026-12-21

### Changed

- Spans that end cleanly now carry an explicit OK status (they ended UNSET before), so every span ends OK or ERROR.

## [0.4.0] - 2026-12-21

### Changed

- Folded the `image_scan_failed` gauge into `image_scan`: a failed scan is now `image_scan{image, severity="failed"}` (1 failed, 0 scanned fine), next to `critical` and `high`. One metric name fewer. `image_scan_failed` is no longer emitted, so anything reading it must move to `image_scan{severity="failed"}`, and a query over all of `image_scan` now needs a `severity` matcher.

## [0.3.0] - 2026-12-19

### Changed

- Added OTLP tracing, off unless `OTLP_TRACES_ENABLED=true`: a `scan.run` root span for the Job with the image, failure, skip and finding totals, `scan.trivy.update_db`, `scan.k8s.discover`, one `scan.image` span per image (retry `attempts`, `outcome`, finding counts) and `scan.discord.notify`. Documented with kinds in `telemetry.yaml`. Needs `oke-scanner-core` 0.4.0, which the pin now names.

## [0.2.1] - 2026-12-12

### Changed

- A tag that only finished pods (old CronJob history) name is no longer scanned when a live pod runs another tag of the same repo, so stale tags stop duplicating findings (#251)

## [0.2.0] - 2026-12-12

### Changed

- Scans now pass `--ignore-unfixed` to Trivy by default, so findings with no upstream fix no longer bury actionable ones. Set `SCAN_IGNORE_UNFIXED=false` to report them again (#251)

## [0.1.6] - 2026-12-12

### Changed

- Pinned oke-scanner-core to core-v0.3.2 (OpenTelemetry SDK 1.46.1, public logs modules), fixing ModuleNotFoundError: opentelemetry.sdk.logs at startup

## [0.1.5] - 2026-12-11

### Changed

- Bumped opentelemetry-sdk to v1.46.1

## [0.1.4] - 2026-12-11

### Changed

- Bumped tnoff/dappertable to v1.1.16

## [0.1.3] - 2026-12-04

### Changed

- Bumped tnoff/oke-utilities to v0.3.1

## [0.1.2] - 2026-12-04

### Changed

- Bumped tnoff/dappertable to v1.1.15

## [0.1.1] - 2026-11-26

### Changed

- Bumped tnoff/dappertable to v1.1.14

## [0.1.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`scan-v0.1.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
