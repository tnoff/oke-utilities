# Changelog

All notable changes to `secret-age-tracker` (`packages/secret_age`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.6] - 2027-01-02

### Changed

- Bumped tnoff/dappertable to v1.1.19

## [0.6.5] - 2027-01-01

### Changed

- Bumped tnoff/oke-utilities to v0.5.0

## [0.6.4] - 2026-12-31

### Changed

- Bumped tnoff/dappertable to v1.1.18

## [0.6.3] - 2026-12-31

### Changed

- Bumped oci to v2.195.1

## [0.6.2] - 2026-12-24

### Changed

- Bumped oci to v2.195.0

## [0.6.1] - 2026-12-21

### Changed

- Spans that end cleanly now carry an explicit OK status (they ended UNSET before), so every span ends OK or ERROR.

## [0.6.0] - 2026-12-20

### Changed

- Added OTLP gauges and a long-lived refresh mode (tnoff/oke-utilities#258). With `OTLP_METRICS_ENABLED=true` and `SECRET_AGE_REFRESH_SECONDS` > 0 the tracker stays up, re-reads every source on that interval and exports `secret_last_rotated_timestamp_seconds`, `secret_expires_timestamp_seconds` and `secret_rotation_unknown` (labels `source`, `name`, `namespace`) so age and thresholds live in Grafana alert rules. A failed reader keeps its last values; its `secret_age.reader` span, in error, is the signal. `ENABLE_DISCORD_REPORT=false` skips the Discord report of a one-shot run; the refresh mode never posts it. The `expires-at` finding is now emitted for every annotated Secret (graded OK when more than the warn window away), so it counts in the report's OK total.

## [0.5.0] - 2026-12-19

### Changed

- Added OTLP tracing, off unless `OTLP_TRACES_ENABLED=true`: a `secret_age.run` root span (finding and actionable totals, `readers_failed`, with error status when a reader failed though the Job still exits 0), one `secret_age.reader` span per enabled reader (`reader`, `findings`) and `secret_age.report` for the Discord post. Documented with kinds in `telemetry.yaml`. Logs stay on stdout. The image now carries the OpenTelemetry SDK through `oke-scanner-core[telemetry]`, pinned to core 0.4.0.

## [0.4.1] - 2026-12-16

### Changed

- Bumped oci to v2.194.0

## [0.4.0] - 2026-12-15

### Changed

- The cert-manager label skip is no longer hard-coded: the Kubernetes Secret reader skips Secrets carrying any `key=value` label listed in the new `K8S_SKIP_LABELS` env var (comma-separated, empty by default; a malformed entry fails the run). Set it in the deployment, for example `controller.cert-manager.io/fao=true,app.kubernetes.io/managed-by=cert-manager,app.kubernetes.io/managed-by=flux-operator`. With the variable unset nothing is skipped by label, so set it before rolling this image (tnoff/terraform-admin#60).

## [0.3.0] - 2026-12-14

### Added

- The Kubernetes Secret reader now skips Secrets that cert-manager owns (labels `controller.cert-manager.io/fao=true` and `app.kubernetes.io/managed-by=cert-manager`: leaf certificates, its CA and ACME account keys), whose creationTimestamp never reflected rotation, and Secrets annotated `secret-age-tracker.tnoff/skip=true` for credentials nothing rotates. Expiry findings still apply (tnoff/terraform-admin#60).

## [0.2.6] - 2026-12-12

### Changed

- Pinned oke-scanner-core to core-v0.3.2 to stay on the same tag as scan

## [0.2.5] - 2026-12-11

### Changed

- Bumped tnoff/dappertable to v1.1.16

## [0.2.4] - 2026-12-04

### Changed

- The Kubernetes Secret reader now skips Secrets that External Secrets Operator reconciles (label reconcile.external-secrets.io/managed=true), because the Vault reader already ages them from the secret's current version and an adopted Secret's last-rotated annotation is frozen at adoption (tnoff/terraform#377). Expiry findings still apply.

## [0.2.3] - 2026-12-04

### Changed

- Bumped tnoff/oke-utilities to v0.3.1

## [0.2.2] - 2026-12-04

### Changed

- Bumped tnoff/dappertable to v1.1.15

## [0.2.1] - 2026-12-04

### Changed

- Bumped oci to v2.193.0

## [0.2.0] - 2026-11-29

### Changed

- Added a Vault reader that reports the age of the runtime secrets in OCI Vault (tnoff/terraform#341), from the time the current version of each secret was created. Metadata only: it lists secrets tagged Purpose=runtime-secrets and their versions and never fetches a value. Off unless ENABLE_VAULT_READER=true.
- OCI authentication, date handling and grading moved into a shared module used by both the IAM and Vault readers.

## [0.1.2] - 2026-11-26

### Changed

- Bumped tnoff/dappertable to v1.1.14

## [0.1.1] - 2026-11-26

### Changed

- Bumped oci to v2.192.0

## [0.1.0] - 2026-11-21

### Changed

- Versioned and tagged on its own (`secret_age-v0.1.0`). Earlier changes shipped under the
  repo-wide version; see the root `CHANGELOG.md` (through 0.10.19).
