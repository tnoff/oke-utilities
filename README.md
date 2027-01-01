# OKE Utilities

Five independent packages/images for the OKE cluster. Three CronJobs share one
library: image vulnerability scanning (`oke-scan`, with OpenTelemetry
observability), OCIR tag/manifest cleanup (`ocir-cleanup`), and secret-age
tracking (`secret-age-tracker`). The JWKS publisher
(`jwks-publisher`), the RPST sidecar (`rpst-sidecar`, a sidecar container rather than a CronJob) and the audit watcher (`audit-watch`) stand alone. The deployed manifests, schedules and
operations live in `tnoff/docker-apps` (`apps/security-scanner/`, with a
TechDocs site at `techdocs/oke-utilities`); this repo holds the code and images.

## Features

| Feature | OKE Specific | Description |
| ------- | ------------ | ----------- |
| Security Scanner | No | Its own package/image (`packages/scan/`, `python -m scan`). Discovers all images in the K8s cluster and scans each with Trivy. |
| OCIR Image Cleanup | Yes | Its own package/image (`packages/ocir_cleanup/`, `python -m ocir_cleanup`). Deletes old OCIR tags beyond a configurable `keep_count`, while protecting the deployed tag, `latest`, and any multi-arch sub-manifest digests referenced by kept tags. It also sweeps the Helm charts Flux HelmReleases pull from OCIR, keeping every chart version a release pins or has deployed. |
| Orphan Manifest Cleanup | Yes | Same package/image as OCIR Image Cleanup. Detects and removes `unknown@sha256:...` platform manifests in OCIR whose digest is no longer referenced by any tagged manifest list. |
| Cache Management | No | Security Scanner only. Automatic cleanup of Trivy image cache after each scan to minimize disk usage. |
| Secret-age Tracker | Yes | Its own package/image (`packages/secret_age/`, `python -m secret_age`). Reports credential ages across OCI IAM credentials, Kubernetes Secrets (by the `secret-age-tracker.tnoff/last-rotated` annotation, falling back to `creationTimestamp`), and operator-tracked admin tfvars (a ledger ConfigMap). See [Secret-age tracker](#secret-age-tracker). |
| JWKS publisher | Yes | Its own package/image (`packages/jwks_publisher/`, `python -m jwks_publisher`). Mirrors the cluster's ServiceAccount public key set into the Object Storage object that OCI Identity Domains fetches on every token exchange. See [JWKS publisher](#jwks-publisher). |
| RPST sidecar | No | Its own Go module/image (`packages/rpst_sidecar/`, `rpst-sidecar`). A sidecar that trades the pod's projected ServiceAccount token for an OCI resource principal session token on a loop, so the main container needs no stored API key. See the "RPST sidecar" section. |
| Audit watch | Yes | Its own package/image (`packages/audit_watch/`, `python -m audit_watch`). A CronJob that summarises what OCI resource principals did in the Audit log and warns on denied calls and unexpected writes. See [Audit watch](#audit-watch). |

The scanner, cleanup and secret-age tracker share `packages/core/` (`oke-scanner-core`: image discovery, k8s
auth, the Discord webhook client, and, for the scanner and cleanup, which run
with OpenTelemetry, the OTel setup/teardown helpers behind a `[telemetry]`
extra).

## Install and Usage

Install and run the scanner locally:

```
$ pip install packages/core packages/scan
$ python -m scan
```

Cleanup and secret-age-tracker are separate installs — see
[`packages/ocir_cleanup/`](./packages/ocir_cleanup) and
[`packages/secret_age/`](./packages/secret_age) respectively (each has its
own `pyproject.toml`; e.g. `pip install packages/core packages/ocir_cleanup &&
python -m ocir_cleanup`).

See [DEVELOPMENT.md](https://github.com/tnoff/oke-utilities/blob/main/docs/DEVELOPMENT.md) for full local setup instructions (including the `[dev]` extras for running tests / linting).

Or use the docker build (one per image):

```
$ docker build -f packages/scan/Dockerfile .            # security scanner
$ docker build -f packages/ocir_cleanup/Dockerfile .    # OCIR cleanup
$ docker build -f packages/secret_age/Dockerfile .      # secret-age tracker
$ docker build -f packages/jwks_publisher/Dockerfile .  # JWKS publisher
$ docker build -f packages/rpst_sidecar/Dockerfile .    # RPST sidecar
```

### Running in Kubernetes

The real manifests for all three CronJobs, their RBAC and Secrets are in
`tnoff/docker-apps` (`apps/security-scanner/`; see `techdocs/oke-utilities`
there for schedules and operations). The [`k8s/`](./k8s) folder is a generic,
standalone starting point for the scanner only: `rbac.yaml` (ServiceAccount +
read-only ClusterRole), `cronjob.yaml`, and `secret-example.yaml` (copy, fill in,
apply). Secret names and schedules there are illustrative and differ from the
deployed ones.

## Authentication

### Kubernetes
For kubernetes auth, you can use local auth creds or give a pod permissions to view the deployed images. See the [k8s](./k8s) folder for example auth roles.

### OCI SDK

`oci` is a dependency of `packages/ocir_cleanup` (and, separately, of
`packages/secret_age`'s OCI IAM reader) — the security scanner itself no
longer depends on it at all. Cleanup uses the OCI Python SDK for OCIR
operations. It automatically derives:
- **OCI Registry URL** from the region in your OCI config (e.g., `us-ashburn-1` → `iad.ocir.io`)
- **OCI Namespace** from the Object Storage API

Configure your OCI credentials in `~/.oci/config`:

```ini
[DEFAULT]
user=ocid1.user.oc1..your-user-ocid
fingerprint=your:fingerprint:here
tenancy=ocid1.tenancy.oc1..your-tenancy-ocid
region=us-ashburn-1
key_file=~/.oci/oci_api_key.pem
```

Or run as a **resource principal** (no stored key): add the `rpst` sidecar to the pod
(see the rpst-sidecar section) and set `OCI_RESOURCE_PRINCIPAL_VERSION=2.2`,
`OCI_RESOURCE_PRINCIPAL_RPST`, `OCI_RESOURCE_PRINCIPAL_PRIVATE_PEM` and
`OCI_RESOURCE_PRINCIPAL_REGION`. `ocir_cleanup` and `secret_age` then sign every OCI call with
that principal and never read `~/.oci/config`. The region must be the one the registry and IAM
live in (`us-ashburn-1` here), because the registry URL is derived from it. The Docker registry
credentials below are a separate auth token and are unaffected.

### Docker Registry (`~/.docker/config.json`)

Docker credentials from `~/.docker/config.json` are optional when the repositories are public (OCIR pulls them anonymously). Where present they are used in two places, each in its own image:
- **Trivy** (security scanner) uses them to pull images for vulnerability scanning; without them it pulls anonymously.
- **Image Cleanup** (`packages/ocir_cleanup`) uses them to fetch manifests via the Docker V2 API; without them it asks the registry for an anonymous token, which public repositories grant. When a kept image is a manifest list (multi-arch), it reads its sub-manifests and protects them from deletion, preventing "manifest unknown" pull errors in the cluster.

## Cache Management

The scanner automatically manages Trivy's cache to minimize disk usage, which is important when running in Kubernetes with ephemeral storage.

After each image scan, the scanner removes the `fanal/` directory (cached image layers) while preserving:
- `db/` - Vulnerability database (~50MB, updated once per run)
- `java-db/` - Java vulnerability index

This approach:
- Prevents disk exhaustion when scanning many large images
- Avoids re-downloading the vulnerability database for each scan
- Ensures cleanup happens even if scans fail or timeout

The Trivy cache is located at `~/.cache/trivy/` (the Docker image sets `TRIVY_CACHE_DIR` to this by default). Note this is Trivy's own env var, read by the `trivy` binary -- this app's cache-cleanup code does not read it and always cleans `~/.cache/trivy/`, so overriding `TRIVY_CACHE_DIR` away from the default would point Trivy at a location the cleanup logic no longer manages.

## Configuration

### Environment Variables

Scan and cleanup are separate processes/images now, each with its own env
vars — there's no longer a single combined `Config`. Both are provided via
Kubernetes Secrets.

**Security Scanner** (`packages/scan/src/scan/main.py`, `python -m scan`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `OTLP_ENDPOINT` | No | `http://localhost:4317` | OTLP collector endpoint |
| `OTLP_INSECURE` | No | `true` | Use insecure gRPC connection |
| `OTLP_METRICS_ENABLED` | No | `false` | Enable OTLP metrics export |
| `OTLP_LOGS_ENABLED` | No | `false` | Enable OTLP logs export |
| `OTLP_TRACES_ENABLED` | No | `false` | Enable OTLP trace export (the run, its phases and each image or repository as spans; documented in the package's telemetry page) |
| `TRIVY_SEVERITY` | No | `CRITICAL,HIGH` | Vulnerability severities to report |
| `SCAN_IGNORE_UNFIXED` | No | `true` | Pass `--ignore-unfixed` to Trivy so findings with no upstream fix are left out of the report and metrics. Set `false` to report them too |
| `TRIVY_TIMEOUT` | No | `300` | Scan timeout in seconds |
| `TRIVY_PLATFORM` | No | (auto) | Target platform for Trivy scans (e.g. `linux/amd64`) |
| `TRIVY_RETRIES` | No | `2` | Extra attempts when Trivy fails on a transient registry/network read (e.g. `unexpected EOF`); `0` disables |
| `TRIVY_RETRY_DELAY` | No | `10` | Base seconds to wait between retries (multiplied by the attempt number) |
| `SCAN_NAMESPACES` | No | (all) | Comma-separated namespaces to scan |
| `EXCLUDE_NAMESPACES` | No | `kube-system,...` | Namespaces to exclude |
| `SCAN_EXTRA_IMAGES` | No | `''` | Comma-separated full image references (`registry/ns/repo:tag`) to scan in addition to deployed images, e.g. images published but not run in the cluster. Entries need a tag or digest; a bad entry is logged and counted under "Scans Failed" without aborting the run |
| `DISCORD_WEBHOOK_URL` | No | (disabled) | Discord webhook URL for the scan report |

**OCIR Cleanup** (`packages/ocir_cleanup/src/ocir_cleanup/main.py`, `python -m ocir_cleanup`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `OTLP_ENDPOINT` | No | `http://localhost:4317` | OTLP collector endpoint |
| `OTLP_INSECURE` | No | `true` | Use insecure gRPC connection |
| `OTLP_METRICS_ENABLED` | No | `false` | Enable OTLP metrics export |
| `OTLP_LOGS_ENABLED` | No | `false` | Enable OTLP logs export |
| `OTLP_TRACES_ENABLED` | No | `false` | Enable OTLP trace export (the run, its phases and each image or repository as spans; documented in the package's telemetry page) |
| `SCAN_NAMESPACES` | No | (all) | Comma-separated namespaces to scan for deployed images |
| `EXCLUDE_NAMESPACES` | No | `kube-system,...` | Namespaces to exclude |
| `DISCORD_WEBHOOK_URL` | No | (disabled) | Discord webhook URL for cleanup recommendations / deletion results |
| `OCIR_CLEANUP_ENABLED` | No | `false` | Enable automatic deletion of old OCIR commit hash tags |
| `OCIR_CLEANUP_KEEP_COUNT` | No | `5` | Number of recent commit hash tags to keep per repository (or per group, if `CLEANUP_GROUP_BY_REGEX` is set) |
| `OCIR_EXTRA_REPOSITORIES` | No | `''` | Check extra repos for old images to remove |
| `ORPHAN_MIN_AGE_MINUTES` | No | `60` | A platform manifest that no tag references is only deleted as an orphan once it is at least this old (and one with no creation time is kept). A multi-arch push uploads the platform manifests before the manifest list that references them, so without a minimum age a sweep between the two would delete an image that is mid-push |
| `OCIR_COMPARTMENT_IDS` | No | `''` | Comma-separated compartment OCIDs that hold the OCIR repositories. Unset, the sweep searches every compartment the principal can see, which costs a 404 per compartment that lacks the repository; set it when running as a resource principal so those do not read as refused calls in the audit log |
| `CLEANUP_PROTECT_TAGS_REGEX` | No | `''` | Tags whose name fully matches are excluded from the deletion pool. Used to protect mutable "channel" tags (e.g. `^\d+\.\d+$` for ci-base-images' `:3.X`). |
| `CLEANUP_GROUP_BY_REGEX` | No | `''` | When set, the candidate pool is grouped by the first capture group and `keep_count` is applied per group. Prevents heavy churn in one group from pushing other groups' tags out of the keep window (e.g. `^(\d+\.\d+)` keeps the last N `:3.X-<sha>` per minor independently). |
| `CLEANUP_REPO` | No | `''` | Scope the run to one OCIR repo (namespace-qualified, e.g. `tnoff/discord_bot`) |

**Secret-age tracker** (`packages/secret_age/src/secret_age/config.py`, `python -m secret_age`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DISCORD_WEBHOOK_URL` | No | (disabled) | Webhook for the report |
| `SECRET_AGE_WARN_DAYS` | No | `90` | Age at which a credential is reported as WARN |
| `SECRET_AGE_ROTATE_DAYS` | No | `180` | Age at which a credential is reported as ROTATE |
| `K8S_SKIP_LABELS` | No | (empty) | Comma-separated `key=value` labels; K8s Secrets carrying any are skipped for rotation age (operator-owned Secrets, e.g. `controller.cert-manager.io/fao=true,app.kubernetes.io/managed-by=cert-manager,app.kubernetes.io/managed-by=flux-operator`). A malformed entry fails the run |
| `OCI_TENANCY_OCID` | For OCI reader | (empty) | Tenancy to enumerate IAM users in; the OCI reader is skipped when unset |
| `LAYER1_CONFIGMAP_NAME` | No | `layer-1-rotation-ledger` | Ledger ConfigMap name |
| `LAYER1_CONFIGMAP_NAMESPACE` | No | `security-scanner` | Ledger ConfigMap namespace |
| `ENABLE_OCI_READER` / `ENABLE_K8S_READER` / `ENABLE_LAYER1_READER` | No | `true` | Turn individual readers off |
| `ENABLE_VAULT_READER` | No | `false` | Turn the OCI Vault reader on |
| `OTLP_TRACES_ENABLED` | No | `false` | Export spans over OTLP (the run, each reader and the report; documented on its telemetry page). Logs stay on stdout |
| `OTLP_METRICS_ENABLED` | No | `false` | Export the per-secret rotation and expiry gauges over OTLP (see below). Only useful with `SECRET_AGE_REFRESH_SECONDS` > 0 |
| `SECRET_AGE_REFRESH_SECONDS` | No | `0` | `0`: one pass, post the report, exit (the CronJob). `> 0`: stay up and re-read every source this often, keeping the gauges current (e.g. `3600`). Never posts the Discord report |
| `ENABLE_DISCORD_REPORT` | No | `true` | Post the Discord report at the end of a one-shot run; `false` to skip it. Ignored when `SECRET_AGE_REFRESH_SECONDS` > 0 |

## Secret-age tracker

Three readers, each failing independently (a broken reader logs and the others
still report):

- **OCI IAM**: per user, the `time_created` of auth tokens, customer secret
  keys and API keys. Needs `read users` on the tenancy (`inspect users` does not cover the credential sub-resources), via `~/.oci/config` or as a resource principal (below).
- **Kubernetes Secrets**: every non-system Secret (service-account-token, helm
  release and bootstrap-token types are skipped). Age comes from the
  `secret-age-tracker.tnoff/last-rotated` annotation (`YYYY-MM-DD`), falling
  back to `creationTimestamp`, which is unreliable for Secrets updated in
  place. The annotation value `unknown` is the terraform-seeded sentinel: it
  is reported as its own UNKNOWN bucket, never as age 0. A separate
  `secret-age-tracker.tnoff/expires-at` annotation yields a days-to-expiry
  finding for credentials with a hard provider-enforced expiry. Secrets labelled
  `reconcile.external-secrets.io/managed=true` (reconciled by External Secrets
  Operator, including adopted ones) are skipped for rotation age: their value
  comes from the runtime vault, whose Vault reader already reports the real age,
  and an adopted Secret's annotation is frozen at adoption. Their expiry finding
  still applies. Secrets carrying a label listed in `K8S_SKIP_LABELS` (operator-owned Secrets, see the table below)
  and Secrets annotated `secret-age-tracker.tnoff/skip=true` (a credential nothing
  rotates) are skipped the same way. Needs cluster-wide
  `list` on `secrets` (metadata only; `.data` is never read).
- **OCI Vault** (`ENABLE_VAULT_READER=true`, off by default): the runtime secrets
  and the `rotation_<name>` stamp secrets. Age is the current secret version's
  creation time, so a rotation shows up as soon as the new version exists. Metadata
  only (`read secret-family`); secret contents are never fetched.
- **Layer-1 ledger** (retired; `ENABLE_LAYER1_READER=false` in the deployment): a
  ConfigMap of `{tfvar_name: date}` for admin tfvars that never reach the cluster.
  Those credentials are now `rotation_<name>` Vault secrets, read by the Vault reader.

**Metrics.** With `OTLP_METRICS_ENABLED=true` and `SECRET_AGE_REFRESH_SECONDS=3600` the tracker stays up and
pushes gauges over OTLP, so age is computed in the alert rules (`time() - secret_last_rotated_timestamp_seconds`)
instead of in the tracker. A one-shot run would push once, and Mimir drops a series about five minutes after its last
sample, hence the long-lived mode.

| Metric | Labels | Meaning |
|--------|--------|---------|
| `secret_last_rotated_timestamp_seconds` | `source`, `name`, `namespace` | Last rotation, epoch seconds (midnight UTC) |
| `secret_expires_timestamp_seconds` | `source`, `name`, `namespace` | Provider-enforced expiry (`expires-at` annotation), for every annotated Secret |
| `secret_rotation_unknown` | `source`, `name`, `namespace` | `1` for the `unknown` sentinel, which has no timestamp |

`source` is the layer (`k8s-secret`, `oci-iam`, `vault`, `layer1-ledger`); `namespace` is empty except for Kubernetes
Secrets, and `name` is the Secret's name or the finding's identifier. A secret that leaves a successful read stops being
reported. A reader that fails keeps its secrets' last values, and says so through its `secret_age.reader` span (error status), so alert on those spans, not on a gauge, to catch a reader that is quietly failing.

Findings are bucketed ROTATE / WARN / UNKNOWN / OK, oldest first, and posted to
Discord as monospace tables plus a CSV. OCI IAM findings carry no rotation
command on purpose: those credentials are mostly terraform-managed, and rotating
them out of band would cause state drift (see the secret-rotation runbook in
`tnoff/terraform-admin`).

## JWKS publisher

Part of federating in-cluster workloads to OCI with ServiceAccount tokens
(tnoff/terraform#191; [operator doc](https://github.com/tnoff/terraform-admin/blob/main/docs/k8s-workload-federation.md)
covers the whole design, onboarding and failure modes). OCI Identity Domains verifies a workload's token against
the cluster's public key set, but the API server is private, so the set is
hosted in a public bucket. Each run reads the live set from the API server with
the pod's own ServiceAccount and overwrites the hosted object if it differs.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `JWKS_BUCKET` | Yes | | Bucket holding the hosted key set (terraform `oci/`: `k8s_oidc_jwks`) |
| `JWKS_OBJECT` | No | `jwks.json` | Object to overwrite |
| `JWKS_URL` | No | `https://kubernetes.default.svc/openid/v1/jwks` | Live key set |
| `SERVICE_ACCOUNT_DIR` | No | `/var/run/secrets/kubernetes.io/serviceaccount` | Where `token` and `ca.crt` are read from |
| `OCI_CONFIG_FILE` / `OCI_PROFILE` | No | `~/.oci/config` / `DEFAULT` | The publisher bot's OCI config (its API key) |
| `REQUEST_TIMEOUT` | No | `15` | Seconds for the API server call |
| `DRY_RUN` | No | `false` | Log what would change, write nothing |
| `OTLP_LOGS_ENABLED` | No | `false` | Also export the log lines over OTLP (each carries its span's trace id). They always go to stdout too |
| `OTLP_TRACES_ENABLED` | No | `false` | Export spans over OTLP (the pass, the key-set fetch and the hosted read and write; documented on its telemetry page) |

Safety rules, all enforced before anything is written:

- The live set must parse and contain at least one RSA RS256 signing key with a
  `kid`, `n` and `e`. Anything else is a failed run and the hosted copy is left
  alone.
- A key carrying any private member (`d`, `p`, `q`, `dp`, `dq`, `qi`, `oth`,
  `k`) is refused, never stripped. The hosted file is world readable.
- The write is conditional on the ETag read a moment earlier (`if_match`), so a
  concurrent change fails the run instead of being overwritten; the next run
  retries. A read-back confirms the write.
- The bot's IAM policy is `use objects` on that one bucket: it can overwrite but
  not create or delete, so terraform seeds the object and a missing object is an
  error, not something the publisher repairs.
- Every change logs the key ids added, removed and kept, which is the audit
  trail for an OKE key rotation.

Exit code 0 means the hosted set is current (or was just updated); 1 means it
could not be confirmed current. There is no OpenTelemetry: the CronJob's failure
is the signal.

## RPST sidecar

Part of federating in-cluster workloads to OCI with ServiceAccount tokens
(tnoff/terraform#191; [operator doc](https://github.com/tnoff/terraform-admin/blob/main/docs/k8s-workload-federation.md)
covers onboarding a workload, the policy rules and failure modes). The sidecar trades the pod's projected ServiceAccount
token for an OCI resource principal session token (RPST) at the identity
domain's token endpoint, writes it and its private key to a shared in-memory
volume, and repeats before it expires. The main container then signs OCI SDK
calls with no stored API key. It is a static Go binary using only the standard
library, on a distroless image: no shell, no Python, no OCI SDK. Redirects from
the token endpoint are never followed (the request carries the client secret).

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `RPST_DOMAIN_URL` | Yes | | Identity domain endpoint, e.g. `https://idcs-xxxx.identity.oraclecloud.com:443`. Must be `https` |
| `RPST_CLIENT_DIR` | No | `/var/run/rpst/client` | Directory with files `client_id` and `client_secret` (the exchange app's credentials). Re-read on every exchange; trailing whitespace is stripped |
| `SERVICE_ACCOUNT_TOKEN_FILE` | No | `/var/run/secrets/tokens/oci/token` | Projected ServiceAccount token, audience = `RPST_DOMAIN_URL`. Re-read on every exchange |
| `OUTPUT_DIR` | No | `/var/run/rpst/out` | Shared memory-backed volume that receives the files below |
| `RPST_EXP_MINUTES` | No | `180` | Requested RPST lifetime, integer 15..720 |
| `RPST_REQUEST_TIMEOUT` | No | `10` | Seconds allowed for one token endpoint call, greater than 0 and at most 120 (it was a fixed 30 before 0.6.0; exchanges normally take about a second) |
| `REFRESH_FRACTION` | No | `0.5` | Refresh once this fraction (0 < x < 1) of the token's real lifetime (its `exp` minus `iat`) has passed; falls back to `RPST_EXP_MINUTES` if the claims are missing |
| `POD_NAME`, `POD_NAMESPACE`, `SERVICE_ACCOUNT_NAME` | No | `unknown` | Downward API values, used in the audit log line and as span attributes |
| `OTLP_TRACES_ENABLED` | No | `false` | Send spans over OTLP (see "Tracing"). Only the exact value `true`, in any case, turns it on |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | No | | Collector base URL, e.g. `http://otel-collector.monitoring.svc.cluster.local:4318`; spans go to `<it>/v1/traces`. `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is used as given, and wins when both are set |
| `OTLP_LOGS_ENABLED` | No | `false` | Also send the log lines over OTLP (see "Log export"). Only the exact value `true`, in any case, turns it on |
| `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` | No | | Logs endpoint used as given; otherwise `OTEL_EXPORTER_OTLP_ENDPOINT` + `/v1/logs` |
| `OTEL_SERVICE_NAME` | No | `rpst-sidecar` | `service.name` of the spans and log records, the same value the log collector gives the sidecar's stdout logs |
| `OTEL_RESOURCE_ATTRIBUTES` | No | | `key=value,key=value` resource attributes, e.g. `deployment.environment=prod` |

Files written to `OUTPUT_DIR`, mode `0640`, each atomically (temp file in the
same directory, fsync, rename):

- `private.pem`: the unencrypted PKCS8 PEM private key. One RSA-2048 key is
  generated at process start and reused for every exchange, so this file is
  written once, before the first token, and never changes while the pod lives.
  The key exists only in memory and on the memory-backed volume.
- `rpst`: the token, with no trailing newline (the OCI SDK fails with "Invalid
  crypto padding" otherwise).

Failures never stop the sidecar: each exchange failure logs a WARNING with the
HTTP status and the first 2000 characters of the error body (never the client
secret, ServiceAccount token or RPST), which keeps the `ecid` OCI support needs and retries with exponential backoff and
jitter, 2s doubling to a 120s cap. This includes startup: exchanges can fail
for around ten minutes after policy or IAM changes. Every successful exchange
logs one audit line (`jti`, the ServiceAccount token's `sub`, namespace, pod,
service account, issued and expires in UTC, lifetime in minutes). SIGTERM and
SIGINT stop it cleanly with exit code 0.

`rpst-sidecar --check` starts no server: it exits 0 only if `rpst`
and `private.pem` exist and the token has more than 60 seconds left, otherwise
exits 1 with one line saying why.

`rpst-sidecar --once` does a single exchange and exits: 0 once an
`rpst` is written, 1 if the exchange (or the write) fails, with no retries. It is
a canary for the whole chain (ServiceAccount token, trust, JWKS fetch, exchange
secret); run it from a CronJob and alert on the Job failing or going stale.

### Tracing

Off by default: without `OTLP_TRACES_ENABLED=true` the sidecar behaves exactly as before and opens no
connection. When on, each refresh is one trace: an `rpst_sidecar.refresh` span with an
`rpst_sidecar.exchange` client span for the token request (its `http.status_code` is the identity domain's
answer). A failure is an error span carrying the same redacted message as the log; success ends `OK`.
`--once` traces too, and flushes before it exits, so a canary CronJob leaves one trace per run. `--check` never
traces (it runs as a probe every few seconds). The attributes and what bounds them are in
the "Telemetry (rpst-sidecar)" docs page (`docs/telemetry-rpst-sidecar.md`).

The OTLP exporter is hand-written (OTLP over HTTP with the JSON encoding, `Content-Type: application/json`),
so the binary stays standard-library only. `OTEL_EXPORTER_OTLP_PROTOCOL` is not read: it is always JSON.
Tracing cannot get in the way of the exchange: a missing or malformed endpoint logs one warning and runs without
tracing, spans are posted from a background goroutine with a 3 second timeout, a full queue (64 spans) drops spans
instead of waiting, a batch whose post fails is tried once more after 2 seconds (a pod's first request to the
collector can time out while its network is coming up) and only a second failure drops it, and a collector that is
down is logged once until it recovers. Spans never contain the
token, the private key or the client secret.

A refresh happens about every 90 minutes (the default 180 minute lifetime, refreshed at half), so there are
roughly 16 traces per pod per day. The collector's span metrics expire after 30 minutes without a sample, so
they are not a way to count exchanges; use the traces to see why one failed, and the log lines below to count.

### Log export

Off by default. With `OTLP_LOGS_ENABLED=true` and a collector endpoint (the same `OTEL_EXPORTER_OTLP_ENDPOINT` as
tracing; logs go to `<it>/v1/logs`) every log line is also sent as an OTLP log record, by the same standard-library
JSON exporter. The stdout lines are unchanged, so `kubectl logs` works with or without a collector. A record has
the right severity (`INFO`, `WARN`, `ERROR`; WARNING is sent as `WARN`, like the Python services' records) and, for
the lines written about a refresh (`rpst issued`, `Next refresh`, `RPST exchange failed ...`), that refresh span's
trace and span id when tracing is on too. Its body is the message alone: the `<time> - rpst_sidecar.main - <LEVEL> -`
prefix of the stdout line is the record's timestamp, severity and scope, so the patterns below match the body
as well. `--once` flushes before it exits; `--check` never exports. The exporter cannot get in the way of the
exchange (same rules as tracing: a bad endpoint logs one warning and runs without export, a full queue of 256 records
drops records, and an export failure is written to stdout only, once, so it is never shipped back into the queue).
A batch whose post fails is tried once more after 2 seconds, and only a second failure is reported and drops the
batch: a pod's first request to the collector can time out while its network is still coming up, which would
otherwise lose its first lines (the 2026-12-21 rollout lost them in 8 of 12 pods).

**Deploying it:** the pod needs the label that lets it reach the collector (`otel.access: "enabled"` in
`tnoff/docker-apps`). In that repo the collector no longer scrapes the `rpst` container from stdout, so a pod that
does not ship over OTLP has its sidecar lines on `kubectl logs` only. (Before that, scraping and shipping the same
pod put each line in Loki twice.)

### Log lines other things read

Grafana panels and alert rules in `tnoff/docker-apps` match these lines as text, in the Loki stream
`service_name="rpst-sidecar"`. Changing their wording blanks them, and `go test` pins them:

- `RPST exchange failed (attempt N), retrying in ...` (WARNING, one per failed attempt of the loop): the RPST
  Exchange Failing alert matches `RPST exchange failed \(attempt ([89]|[1-9][0-9]+)\)`, so it fires from attempt 8,
  about four minutes of consecutive failures. The Workload Federation "Exchange failures" panels count
  `RPST exchange failed`.
- `RPST exchange failed: <error>` (ERROR, from `--once` only, with no attempt counter): what the canary
  CronJob's logs show when it fails.
- `rpst issued jti=... namespace=... pod=... service_account=<name> ...` (INFO, one per successful
  exchange): the "Tokens issued by ServiceAccount" panel reads `service_account=`.

Through `rpst_sidecar` 0.1.0 (repo version 0.10.19) the sidecar was Python; the
image no longer answers `python -m rpst_sidecar ...`, so probes and `command:`/`args:`
must call `rpst-sidecar ...`. Log lines keep the Python format
(`<time> - rpst_sidecar.main - <LEVEL> - <message>`) and the same messages.

### Pod wiring

- A projected `serviceAccountToken` volume with `audience` set to
  `RPST_DOMAIN_URL` and `expirationSeconds: 600`, mounted at the directory of
  `SERVICE_ACCOUNT_TOKEN_FILE`.
- The exchange app's credentials as a Secret volume at `RPST_CLIENT_DIR`.
- An `emptyDir` with `medium: Memory`, mounted at `OUTPUT_DIR` in the sidecar
  and read-only in the main container.
- `securityContext.fsGroup` on the pod so the main container can read the
  `0640` files.
- Run it as a native sidecar: an `initContainers` entry with
  `restartPolicy: Always`, with `startupProbe` and `livenessProbe` exec probes
  running `rpst-sidecar --check`. The startup probe holds the main
  container back until the first token exists; the liveness probe restarts a
  sidecar that cannot refresh before the token expires.

Sketch of the sidecar container:

```yaml
initContainers:
  - name: rpst
    image: iad.ocir.io/tnoff/rpst_sidecar:<tag>
    restartPolicy: Always
    env:
      - {name: RPST_DOMAIN_URL, value: "https://idcs-xxxx.identity.oraclecloud.com:443"}
      - {name: POD_NAME, valueFrom: {fieldRef: {fieldPath: metadata.name}}}
      - {name: POD_NAMESPACE, valueFrom: {fieldRef: {fieldPath: metadata.namespace}}}
      - {name: SERVICE_ACCOUNT_NAME, valueFrom: {fieldRef: {fieldPath: spec.serviceAccountName}}}
    startupProbe:
      exec: {command: [rpst-sidecar, --check]}
      periodSeconds: 5
      failureThreshold: 120
    livenessProbe:
      exec: {command: [rpst-sidecar, --check]}
      periodSeconds: 60
volumes:
  - name: rpst-out
    emptyDir: {medium: Memory}
  - name: oci-token
    projected:
      sources:
        - serviceAccountToken: {audience: "https://idcs-xxxx.identity.oraclecloud.com:443", expirationSeconds: 600, path: token}
```

### Consuming it from the main container

Mount the same `emptyDir` and set the OCI SDK's resource principal variables:

```
OCI_RESOURCE_PRINCIPAL_VERSION=2.2
OCI_RESOURCE_PRINCIPAL_RPST=<dir>/rpst
OCI_RESOURCE_PRINCIPAL_PRIVATE_PEM=<dir>/private.pem
OCI_RESOURCE_PRINCIPAL_REGION=<region>
```

then `oci.auth.signers.get_resource_principals_signer()`. The SDK re-reads the
token file, so refreshes are picked up without restarting the main container.

## Audit watch

`python -m audit_watch` (CronJob `audit-watch` in `tnoff/docker-apps`, namespace `monitoring`)
reads the OCI Audit log for a short span in every compartment it can see and keeps only the
events made by **resource principals** (`auth_type == "resource"`: the federated workloads
from tnoff/terraform#191 and OCI's own services such as the OKE cloud controller). It logs:

- `audit-watch seen event=... status=... count=... ips=... method=...`, one line per (event, status,
  method) group, at INFO;
- `audit-watch DENIED ...` at WARNING for status 401/403/404. OCI answers a call a principal
  may not make with 404 `NotAuthorizedOrNotFound`, and such calls are logged;
- `audit-watch UNEXPECTED_WRITE ...` at WARNING for any operation that is not a read
  (`Get`, `List`, `Summarize`, `Search`, `Inspect`, `Read`, `Describe`) and not in
  `KNOWN_WRITE_EVENTS`, unless it came from the cluster's own API server (below). An event with
  no name (`event=unknown`, which OCI's own services log for some calls, such as Block Volumes
  checking that a volume can attach when a pod moves node) is judged by its HTTP method instead:
  a `GET` or `HEAD` is a read, anything else (or no method) is not, unless its request path is one
  of Block Volumes' read-only checks (`/v1/volumeAttachability`, `/v1/preLaunchAttachability`: the
  second is a POST it sends before an instance launches with volumes, so every node replacement
  logs it), which is matched on the path and so excuses no other unnamed POST. A named operation
  is never excused by its method or path. `LaunchInstance` and `TerminateInstance` are neither
  reported nor counted as denied when they come from `OKE_SERVICE_CIDRS`: the OKE service
  replacing a worker node makes those calls, and its first launch attempt is answered 404 and
  retried a second later. The same calls from any other address are reported as usual, and so is
  every other event from that range;
- for each flagged group, up to three `audit-watch detail ...` WARNING lines naming what made the
  call: the service that logged it (`source`), the client's `agent`, the `request` action and path,
  and the `resource`. They exist because an event with no name (`event=unknown`) is otherwise just
  an IP address. They do not match the Grafana rule, which keys on `audit-watch DENIED` and
  `audit-watch UNEXPECTED_WRITE`. Request headers and parameters are never read;
- a `summary` line with the span, compartment count, event count and flagged count.

Grafana alerts on the two WARNING kinds (docker-apps `monitoring/grafana/rules.yaml`).

**What it cannot do.** Events from a resource principal carry no principal name and one shared
principal id, so a call cannot be tied to a ServiceAccount, only to its source IP. It sees a
federated workload being refused or doing something unexpected, not which one. It never reads
`identity.credentials` (write events carry a live token there) and logs no credential data.

**The control plane is not a workload.** OKE's control plane is a resource principal too: it
attaches and detaches volumes whenever a pod with a PVC moves, so every rollout of such a pod
used to flag `AttachVolume`/`DetachVolume`. Its calls come from the API server's address, so at
startup the watcher reads the `kubernetes` EndpointSlice in the `default` namespace (a Role in
docker-apps `monitoring/audit-watch/rbac.yaml` allows `list` on `endpointslices` there, and the
pod mounts the ServiceAccount token for it) and logs `audit-watch control plane ips=...`. Events
from those addresses never get `UNEXPECTED_WRITE`, whatever the operation is called; a refusal
(`DENIED`) from them still warns, since it means the control plane lost a permission. If the
addresses cannot be read the watcher warns (`Cannot read the API server addresses ...`) and
carries on with none, so the control plane's writes are flagged like anyone else's: noisy, never
hidden.

**Auth.** A resource principal itself, through the same sidecar as any federated workload. Its
policy (`read audit-events in tenancy`) is in tnoff/terraform `oci/oci.tf` (`k8s_workloads`).
The compartments are discovered with `list_compartments` on the tenancy. The Kubernetes API is
used for the one read above and nothing else.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `WINDOW_MINUTES` | No | `12` | Length of the audited span; match the CronJob schedule plus a little overlap |
| `LAG_MINUTES` | No | `5` | The span ends this long before now, so events have reached the Audit service |
| `KNOWN_WRITE_EVENTS` | No | `UpdateInternalVnic,UpdateNetworkLoadBalancer` | Write operations resource principals normally perform |
| `OKE_SERVICE_CIDRS` | No | empty | Comma-separated CIDRs the OKE service calls from; `LaunchInstance`/`TerminateInstance` from them (a node being replaced) are not reported. Empty excuses nothing |
| `OTLP_LOGS_ENABLED` | No | `false` | Also export the log lines over OTLP (each carries its span's trace id). They always go to stdout too |
| `OTLP_TRACES_ENABLED` | No | `false` | Export spans over OTLP (the run, the compartment listing and each compartment's Audit query; documented on its telemetry page) |

Exit code 0 when the span was audited (flags are alerts, not failures), 1 when it could not
be, so a broken watcher fails its Job.

## Scoping a cleanup run

Setting `CLEANUP_REPO` scopes a run to a single OCIR repo; unset, cleanup sweeps
every image deployed in the cluster plus `OCIR_EXTRA_REPOSITORIES`. The deployed
CronJob leaves it unset and is the only scheduled pruner. For an ad hoc
single-repo run, create a Job from the cleanup CronJob with `CLEANUP_REPO` set.
The currently deployed tag is always protected via k8s discovery.

## Required Permissions

To enable OCIR cleanup, the OCI user/principal used by the **cleanup**
image must have the `manage repos in compartment <name>` permission for
each compartment containing OCIR repositories. Read-only operations
(listing tags, resolving manifests) only require `inspect repos` /
`read repos`.

## Reporting

Console logs are enabled by default for both images; logs and metrics can
additionally be exported via OTLP (tracing is not wired in). Set each
image's own `DISCORD_WEBHOOK_URL` independently — the scanner posts the
scan report, cleanup posts recommendations/deletion results; they are two
separate webhook configs now, not a shared URL with a cleanup-specific
override.

### Deletion report format

Both cleanup passes (old tags, orphan manifests) post one entry per scanned repo, not a table:
`Deleted N <repo> images:` plus a code block of tags for repos with deletions, and an explicit
`No <repo> images deleted.` line for repos that came back clean. The `## Images Deleted` heading appears
only when something was deleted; a run that scanned nothing posts `No images were deleted.`. The clean
repo names come from the scanned set (deployed OCIR repos plus `OCIR_EXTRA_REPOSITORIES`) that `main.py`
passes to the notifier, because a `CleanupRecommendation` exists only for a repo with something to delete.
