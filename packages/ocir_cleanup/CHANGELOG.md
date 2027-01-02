# Changelog

All notable changes to `ocir-cleanup` (`packages/ocir_cleanup`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.1] - 2027-01-02

### Changed

- Bumped tnoff/dappertable to v1.1.19

## [0.3.0] - 2027-01-01

### Changed

- Sweeps the Helm charts Flux HelmReleases pull from OCIR, and protects every chart version a release pins or has deployed, using `oke-scanner-core` 0.5.0. A chart repository is found through its release, so it needs no `OCIR_EXTRA_REPOSITORIES` entry. If the releases cannot be listed (RBAC or Flux absent), the image sweep still runs, no chart repository is swept, and the `ocir_cleanup.k8s.discover` span ends in ERROR.

## [0.2.5] - 2026-12-31

### Changed

- Bumped tnoff/dappertable to v1.1.18

## [0.2.4] - 2026-12-31

### Changed

- Bumped oci to v2.195.1

## [0.2.3] - 2026-12-24

### Changed

- Bumped oci to v2.195.0

## [0.2.2] - 2026-12-21

### Changed

- Orphaned platform manifests are only deleted once they are at least `ORPHAN_MIN_AGE_MINUTES` old (default 60); one with no creation time is kept. A multi-arch push uploads its platform manifests before the manifest list that references them, so a sweep in between could delete an image that was mid-push, which matters now that the sweep runs every 20 minutes.

## [0.2.1] - 2026-12-21

### Changed

- Spans that end cleanly now carry an explicit OK status (they ended UNSET before), so every span ends OK or ERROR.

## [0.2.0] - 2026-12-19

### Changed

- Added OTLP tracing, off unless `OTLP_TRACES_ENABLED=true`: an `ocir_cleanup.run` root span for the Job (repositories, recommended and deleted counts) with `ocir_cleanup.k8s.discover`, `ocir_cleanup.recommend`, `ocir_cleanup.orphans`, `ocir_cleanup.delete` (per phase) and `ocir_cleanup.discord.notify` children. Documented with kinds in `telemetry.yaml`. Needs `oke-scanner-core` 0.4.0, which the pin now names.

## [0.1.8] - 2026-12-16

### Changed

- Bumped oci to v2.194.0

## [0.1.7] - 2026-12-12

### Changed

- Pinned oke-scanner-core to core-v0.3.2 to stay on the same tag as scan

## [0.1.6] - 2026-12-11

### Changed

- Bumped tnoff/dappertable to v1.1.16

## [0.1.5] - 2026-12-04

### Changed

- Bumped tnoff/oke-utilities to v0.3.1

## [0.1.4] - 2026-12-04

### Changed

- Bumped tnoff/dappertable to v1.1.15

## [0.1.3] - 2026-12-04

### Changed

- Bumped oci to v2.193.0

## [0.1.2] - 2026-11-26

### Changed

- Bumped tnoff/dappertable to v1.1.14

## [0.1.1] - 2026-11-26

### Changed

- Bumped oci to v2.192.0

## [0.1.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`ocir_cleanup-v0.1.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
