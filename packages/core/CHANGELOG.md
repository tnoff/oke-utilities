# Changelog

All notable changes to `oke-scanner-core` (`packages/core`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2027-01-01

### Changed

- Added `KubernetesClient.get_helm_chart_images()`: the chart versions Flux HelmReleases pin or have deployed, as OCI image references, so a registry sweep can protect charts the way it protects the images pods name. It raises on an API failure rather than returning a partial answer.

## [0.4.0] - 2026-12-19

### Changed

- Added `setup_tracing(cfg)`, which registers an OTLP trace exporter (a `TracerProvider` with a batch span processor) when `cfg.otlp_traces_enabled` is true and does nothing otherwise, and a `tracer_provider` argument to `shutdown_telemetry` that flushes it. `setup_telemetry` is unchanged, so existing callers keep working.

## [0.3.3] - 2026-12-17

### Changed

- Bumped opentelemetry-sdk to v1.46.2

## [0.3.2] - 2026-12-11

### Changed

- Bumped opentelemetry-sdk to v1.46.1

## [0.3.1] - 2026-12-04

### Changed

- Bumped opentelemetry-sdk to v1.45.3

## [0.3.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`core-v0.3.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
