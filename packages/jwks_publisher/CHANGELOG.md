# Changelog

All notable changes to `jwks-publisher` (`packages/jwks_publisher`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.4] - 2027-01-01

### Changed

- Bumped tnoff/oke-utilities to v0.5.0

## [0.3.3] - 2026-12-31

### Changed

- Bumped oci to v2.195.1

## [0.3.2] - 2026-12-24

### Changed

- Bumped oci to v2.195.0

## [0.3.1] - 2026-12-21

### Changed

- Spans that end cleanly now carry an explicit OK status (they ended UNSET before), so every span ends OK or ERROR.

## [0.3.0] - 2026-12-21

### Changed

- Added opt-in OTLP log export: with `OTLP_LOGS_ENABLED=true` the log lines are also sent over OTLP (with their span's trace id and a real severity), next to the stdout lines, which stay. Off by default, so behaviour is unchanged without it. The manifest and telemetry page now document the logs.

## [0.2.0] - 2026-12-19

### Changed

- Added OTLP tracing, off unless `OTLP_TRACES_ENABLED=true`: a `jwks_publisher.run` root span whose `outcome` says how the pass ended (current, published, dry_run, or the failure) with key counts only, never key ids, and `jwks_publisher.live.fetch`, `jwks_publisher.hosted.read` and `jwks_publisher.hosted.write` client spans. Documented with kinds in `telemetry.yaml`. Logs stay on stdout. The package now depends on `oke-scanner-core[telemetry]`, pinned to core 0.4.0, only for this; the working dependency is still the OCI SDK.

## [0.1.3] - 2026-12-16

### Changed

- Bumped oci to v2.194.0

## [0.1.2] - 2026-12-04

### Changed

- Bumped oci to v2.193.0

## [0.1.1] - 2026-11-26

### Changed

- Bumped oci to v2.192.0

## [0.1.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`jwks_publisher-v0.1.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
