# AI Agent Context for OKE Utilities

Context for AI agents (Claude, GPT, etc.) working on this codebase.

For **what the project does**, **how to install/run it**, **env-var reference** (all three packages) and **authentication setup**, read [README.md](README.md). The deployed CronJobs (schedules, RBAC, Secrets, operations) live in `tnoff/docker-apps` (`apps/security-scanner/`, TechDocs at `techdocs/oke-utilities`). For **local-dev setup**, read [DEVELOPMENT.md](DEVELOPMENT.md). This file covers only the things an agent needs that aren't in those docs.

## File Structure

```
oke-utilities/
├── packages/             # Core library plus three separate installable
│   │                     # packages/images. None carries its own dev-tool versions or pylint
│   │                     # config; root pyproject.toml is the single source
│   │                     # for both (see Code Quality below).
│   ├── jwks_publisher/   # jwks-publisher: own package, own Dockerfile, own CronJob +
│   │   │                 # entry point (`python -m jwks_publisher`). Stdlib for the API server call, the OCI SDK for the
│   │   │                 # one Object Storage object; depends on packages/core[telemetry]
│   │   │                 # only for the opt-in OTLP tracing.
│   │   ├── Dockerfile
│   │   ├── pyproject.toml
│   │   ├── src/jwks_publisher/
│   │   │   ├── main.py, __main__.py, config.py, jwks.py, hosted.py
│   │   └── tests/       # helpers.py holds the key-set builders (tests/ has no __init__.py)
│   ├── rpst_sidecar/     # rpst-sidecar: a Go module (the one non-Python package), own
│   │   │                 # Dockerfile, runs as a native sidecar (`rpst-sidecar`; `--check`
│   │   │                 # is the exec probe). Standard library only. Not in tox: the
│   │   │                 # Dockerfile's build stage runs `go vet` and `go test`.
│   │   ├── Dockerfile, go.mod
│   │   ├── main.go, config.go, exchange.go, sidecar.go, trace.go, logs.go
│   │   ├── telemetry.yaml   # written by hand (Go is not observed by the otel-contract plugin);
│   │   │                    # manifest_test.go keeps its names in step with the code
│   │   └── *_test.go    # helpers_test.go holds the JWT builders and the fake identity domain
│   ├── audit_watch/      # audit-watch: own package, own Dockerfile, a CronJob (`python -m audit_watch`).
│   │   │                 # Resource principal auth; the OCI SDK does the work, and
│   │   │                 # packages/core[telemetry] is there only for opt-in OTLP tracing.
│   │   ├── Dockerfile
│   │   ├── pyproject.toml
│   │   ├── src/audit_watch/
│   │   │   ├── main.py, __main__.py, config.py, classify.py
│   │   └── tests/       # conftest.py holds the fake Audit/Identity clients
│   ├── core/             # oke-scanner-core: shared by scan/secret_age/ocir_cleanup.
│   │   └── src/oke_scanner_core/
│   │       ├── k8s_auth.py        # load_k8s_config(): incluster, falls back to kubeconfig
│   │       ├── image.py           # Image dataclass
│   │       ├── k8s_client.py      # KubernetesClient: image discovery
│   │       └── telemetry.py       # setup_telemetry/shutdown_telemetry. Behind the
│   │                               # `oke-scanner-core[telemetry]` extra -- secret_age
│   │                               # depends on bare oke-scanner-core and never installs
│   │                               # the OTel SDK; scan and cleanup both request the extra.
│   ├── scan/             # oke-scan: own package, own Dockerfile, own
│   │   │                 # CronJob + entry point (`python -m scan`). Discovers all
│   │   │                 # images deployed in OKE and scans each with Trivy.
│   │   ├── Dockerfile
│   │   ├── pyproject.toml
│   │   ├── src/scan/
│   │   │   ├── main.py, __main__.py, config.py, scanner.py, discord_notifier.py
│   │   │   └── telemetry.py  # the image_scan gauge only; setup/shutdown re-exported
│   │   │                     # from oke_scanner_core.telemetry, not defined here
│   │   └── tests/
│   ├── secret_age/       # secret-age-tracker: own package, own Dockerfile, own
│   │   │                 # CronJob + entry point (`python -m secret_age`).
│   │   │                 # No Trivy, no OCIR cleanup code, no OpenTelemetry.
│   │   ├── Dockerfile
│   │   ├── pyproject.toml
│   │   ├── src/secret_age/
│   │   │   ├── main.py, __main__.py, config.py, aggregator.py, finding.py, discord_report.py
│   │   │   └── readers/  # k8s.py, layer1_ledger.py, oci_iam.py, vault.py -- one per secret source
│   │   └── tests/
│   └── ocir_cleanup/     # ocir-cleanup: own package, own Dockerfile, own CronJob +
│       │                 # entry point (`python -m ocir_cleanup`). No Trivy binary at all;
│       │                 # does use OpenTelemetry (unlike secret_age; the docker-apps
│       │                 # ocir-cleanup-cronjob enables OTLP metrics and logs).
│       ├── Dockerfile
│       ├── pyproject.toml
│       ├── src/ocir_cleanup/
│       │   ├── main.py, __main__.py, config.py, registry_client.py, discord_notifier.py
│       └── tests/
├── k8s/                  # Generic scanner CronJob + RBAC + Secret examples (not the deployed manifests)
├── .github/workflows/    # GitHub Actions: ci.yml, cd.yml, scheduled.yml
├── pyproject.toml        # No importable code of its own -- see Code Quality below.
│                         # Just the dev-tool versions tox installs and the
│                         # pylint config tox's combined lint invocation reads
│                         # from repo-root cwd. Its version is a 0.0.0
│                         # placeholder; nothing releases the root.
├── tox.ini               # pytest / pylint / bandit envs -- covers all four
│                         # packages/*/src, see its own header comment
├── CHANGELOG.md          # Repo-wide history, frozen at 0.10.19 (see Versioning)
├── README.md             # User-facing documentation
├── mkdocs.yml            # Backstage TechDocs site config
└── docs/
    ├── README.md         # Symlink to ../README.md (single copy for GitHub + TechDocs)
    ├── DEVELOPMENT.md    # Local-dev setup
    ├── AGENTS.md         # This file
    └── CONTRIBUTING.md   # Canonical-remote statement
```

## Observability Pattern

Logs and metrics are exported via OTLP. Traces are too, but **off by default**: `oke_scanner_core.telemetry.setup_tracing(cfg)` registers the exporter only when `cfg.otlp_traces_enabled` (`OTLP_TRACES_ENABLED=true`) is set, so a package adds spans with `trace.get_tracer(...)` and they are no-ops until then. Tracing was removed once (commit `ca552cf`) and re-added on the user's explicit direction; keep spans coarse (a run, a phase, one image or repo) and never put secrets, webhook URLs or credentials in attributes.

```python
from logging import getLogger

logger = getLogger(__name__)
```

- Use standard Python `logging.getLogger()` — never `structlog`.
- The OTLP `LoggingHandler` is attached **once**, to the root logger, by `oke_scanner_core.telemetry.setup_telemetry`. Never attach one to a module logger: records propagate to root, so a second handler exports every line twice (`packages/scan/tests/test_logging_once.py` guards this).
- `logger_provider` and `meter_provider` may both be `None` when their OTLP component is disabled in config. They are only needed by `main()` for `shutdown_telemetry`; `meter_provider` gauges are reached via `scanner_metrics`.

## Metrics

Two gauges, defined in `telemetry.create_metrics()`:
- `image_scan` — attributes `image` (string, the repo name), `severity` (`critical` | `high` | `failed`). `critical` and `high` are counts; `failed` is `1` if that image's scan failed this run and `0` if it succeeded, so a clean run reads zero rather than absent. `failed` is a status, not a count: never `sum(image_scan)` without a `severity` matcher. (It used to be a separate `image_scan_failed` gauge, folded in to cut a metric name.) An unparseable `SCAN_EXTRA_IMAGES` entry has no image to label and only shows up in the exit code.

`create_metrics()` returns `None` when `meter_provider` is `None`. Always check before recording (`if self.metrics: ...`).

This gauge, and the loggers whose lines are shipped over OTLP, are documented in `packages/scan/telemetry.yaml` (rendered to [telemetry-scan.md](telemetry-scan.md)); `packages/ocir_cleanup/telemetry.yaml` does the same for cleanup, which has logs only. The `otel-contract` pytest plugin fails a run when what the tests emit differs from the manifest, so add a new metric, label value or logger there. To regenerate one, add `--telemetry-update` to that package's pytest line in `tox.ini`, fill in any `TODO` descriptions, and commit the manifest and the rendered page. Only core runs with `-p no:otel_contract`; every package that emits spans names its own manifest in `tox.ini`. A gauge only appears if a test drives it through the real `create_metrics()`, as `packages/scan/tests/test_telemetry_contract.py` does.

## Traces

With `OTLP_TRACES_ENABLED=true` each Job is one trace; both roots are INTERNAL (cron Jobs, not requests or messages), so a monitor finds them by root span, not by SERVER/CONSUMER kind. The tracer is `scan.telemetry.TRACER` for scan and `ocir_cleanup.main.TRACER` for the cleanup.
- scan: `scan.run` (image, failed, skipped, critical, high totals; error status when a scan failed) with `scan.trivy.update_db`, `scan.k8s.discover`, one `scan.image` per image (CLIENT; `attempts`, `outcome`, finding counts; a failed scan is an error, an image gone from the registry is not) and `scan.discord.notify`.
- ocir_cleanup: `ocir_cleanup.run` (repos, recommended, deleted) with `ocir_cleanup.k8s.discover`, `recommend`, `orphans`, `delete` (per `phase`) and `discord.notify`.
- secret_age: `secret_age.run` (finding and actionable totals, `readers_failed`; error status when a reader failed, though the Job still exits 0) with one `secret_age.reader` per enabled reader (`reader`, `findings`) and `secret_age.report`.
- audit_watch: `audit_watch.run` (compartments, resource events, flagged; error only when the span could not be audited, since flags are alerts) with `audit_watch.control_plane.lookup`, `audit_watch.compartments.list` and one `audit_watch.audit.list` per compartment. `run()` puts the totals on the current span, which `main()` makes the root.
- jwks_publisher: `jwks_publisher.run` whose `outcome` says how the pass ended (current, published, dry_run, or the failure) with key counts only, with `jwks_publisher.live.fetch`, `hosted.read` and `hosted.write`. Never put a key id or key value, an etag or the key set on a span; the tracer is `jwks_publisher.telemetry.TRACER`.
- secret_age sends only traces over OTLP (its logs stay on stdout, so its manifest lists the loggers under `ignore.loggers`). jwks_publisher and audit_watch send traces and, with `OTLP_LOGS_ENABLED=true`, logs too (`setup_telemetry` for the logs, with metrics never enabled: their configs carry `otlp_metrics_enabled = False` because core reads it); the stdout handler stays, so `kubectl logs` works without a collector, and the deployment must stop scraping the stdout copy or every line lands twice. Their manifests document the logs, so tox names `--telemetry-capture-logger` for them. These images carry `oke-scanner-core[telemetry]` for that alone, which brings the OpenTelemetry SDK and core's kubernetes client; keep their pins on the same `core-vX.Y.Z` tag as scan and ocir_cleanup (Renovate groups them).
- All are in each package's `telemetry.yaml` with their `kind`; tests read them with the `spans` fixture in the package's `tests/conftest.py`. The `main()` tests stub `setup_tracing` (autouse), because their Mock configs would otherwise enable a real OTLP exporter.

## Important Implementation Details

### `packages/core/src/oke_scanner_core/telemetry.py`
`setup_telemetry(cfg) -> tuple[Optional[MeterProvider], Optional[LoggerProvider]]`. `cfg` just needs `otlp_metrics_enabled`/`otlp_logs_enabled` attributes -- any package's own Config dataclass satisfies this structurally. Each provider is `None` if that OTLP component is disabled. Resource attributes come from `OTELResourceDetector()`. `setup_tracing(cfg) -> Optional[TracerProvider]` is separate so adopting it does not change `setup_telemetry`'s return: with `cfg.otlp_traces_enabled` it registers a `TracerProvider` with a batch OTLP span processor as the global provider, else returns `None`. `shutdown_telemetry(meter_provider, logger_provider, logger=None, tracer_provider=None)` flushes and shuts down whichever providers are non-`None`; duck-typed on `.force_flush()`/`.shutdown()`, called from each package's own `main()` `finally:` block.

Gated behind the `oke-scanner-core[telemetry]` extra (see File Structure above) -- don't add a new import here without checking it doesn't leak the OTel SDK into secret_age's dependency set.

### `packages/scan/src/scan/telemetry.py`
Scan-only now: `create_metrics(meter_provider)` builds the `image_scan` gauge (returns `None` when its argument is `None`); `Metrics` is the dataclass wrapping it. Re-exports `setup_telemetry`/`shutdown_telemetry` from `oke_scanner_core.telemetry` so `main.py`'s existing `from .telemetry import ...` line didn't need to change.

### `packages/scan/src/scan/main.py`
Orchestration only (cleanup is in `packages/ocir_cleanup/src/ocir_cleanup/main.py`):

- `run_scan(config, scanner_metrics, notifier) -> CompleteScanResult` — updates the Trivy DB, lists pods via `oke_scanner_core.k8s_client.KubernetesClient`, scans every discovered image plus `Config.extra_images` (`SCAN_EXTRA_IMAGES`, parsed by `parse_extra_images`; unioned with the discovered set so an image that is both is scanned once; an unparseable entry is logged and counted in `failed_scans` rather than aborting), posts the Discord report, emits metrics. Extras are scanned with the same `TRIVY_PLATFORM` as everything else, so a multi-arch extra is only scanned for that one platform. Do not add an extra image's repo to `OCIR_EXTRA_REPOSITORIES` unless you want `ocir-cleanup` pruning it; the two settings are independent.

The `if __name__ == "__main__":` guard is marked `# pragma: no cover` (standard untestable pattern). A separate `__main__.py` does `sys.exit(main())` so `python -m scan` works.

### `packages/scan/src/scan/scanner.py`
- `update_database()` — runs `trivy image --download-db-only` once at startup; logs and continues on timeout/error.
- `scan_image(image)` — invokes Trivy with JSON output, parses CVE results into `ScanResult`.
- `_cleanup_image_cache()` — removes `fanal/` from the Trivy cache after each scan to bound disk usage; the vulnerability DB is preserved.

### `packages/core/src/oke_scanner_core/k8s_client.py`
- `KubernetesClient(namespaces, exclude_namespaces)` — takes the two discovery-scope lists directly, not a `Config` object, so it doesn't depend on any package's own Config shape.
- Calls `oke_scanner_core.k8s_auth.load_k8s_config()` for the incluster/kubeconfig-fallback bootstrap (see below) rather than inlining it.
- `get_all_images()` enumerates namespaces (configured set or all-minus-exclusions), then collects images from regular + init containers across all pods.
- `get_helm_chart_images()` (core 0.5.0) lists Flux `HelmRepository` (`source.toolkit.fluxcd.io/v1`) and `HelmRelease` (`helm.toolkit.fluxcd.io/v2`) objects cluster-wide and returns the chart versions releases pin or have deployed (`status.history`) as OCI `Image`s, so a registry sweep can protect charts, which no pod names. It raises `ApiException` on a failed list (including Flux absent or a missing RBAC grant) rather than returning a partial answer. Only OCI repositories and `spec.chart` releases count.
- Still carries the `kubernetes==36.0.0` bearer-token mirror workaround (`api_key['authorization']` → `api_key['BearerToken']`) — a no-op once upstream's naming agrees, so it's safe to leave even if the bug gets fixed.

### `packages/core/src/oke_scanner_core/image.py`
The `Image` dataclass: parses `registry / repo_name / tag`, strips digest suffixes (`@sha256:...`), and exposes `is_ocir_image`. There is **no** `Image.version` / semver comparison anymore — don't reintroduce it.

### `packages/core/src/oke_scanner_core/k8s_auth.py`
`load_k8s_config()` — tries `load_incluster_config()` first, falls back to `load_kube_config()` for local dev. Used by `KubernetesClient` above, and directly by `secret_age`'s own k8s/layer1_ledger readers (which don't use `KubernetesClient` at all).

### `packages/core/src/oke_scanner_core/discord_webhook.py`
`DiscordWebhookClient(webhook_url)` — `send_message(content_list)` and `send_file(message_content, file_contents, file_name)`. Just the low-level webhook mechanics; report-shape formatting (which table columns, which result type) stays in the package that owns that report (`packages/scan/src/scan/discord_notifier.py`'s `send_image_scan_report`, `packages/ocir_cleanup/src/ocir_cleanup/discord_notifier.py`'s `send_cleanup_recommendations`/`send_deletion_results`). Each of those wraps a `DiscordWebhookClient` internally rather than importing `requests` directly.

### `packages/ocir_cleanup/src/ocir_cleanup/registry_client.py`
OCIR-only; there is no Docker Hub / ghcr.io version-check logic. `oci` is a dependency of `ocir_cleanup` and `secret_age` only, not of scan. Both build their OCI clients as a resource principal when `OCI_RESOURCE_PRINCIPAL_VERSION` is set (region and tenancy from the signer), otherwise from `~/.oci/config`. `OCIR_COMPARTMENT_IDS` replaces the all-compartments search in `_list_all_compartments`: that search 404s once per compartment lacking the repo, which audit-watch reads as a refused call.

Properties:
- `oci_registry` — derived from the OCI config region.
- `oci_namespace` — fetched (and cached) via Object Storage API.

Key methods:
- `_get_ocir_images_via_sdk(image)` — lists all images in an OCIR repo via `oci.artifacts.ArtifactsClient.list_container_images` (paginated). Cached per repo.
- `_find_repository_compartment(repo)` — searches all accessible compartments for a repo; results cached.
- `_get_docker_auth(image)` — reads `~/.docker/config.json` when present, handles Basic-vs-Bearer token exchange against the registry's `/v2/` endpoint, and with no config or no entry for the registry asks for an anonymous Bearer token (public repositories grant one). Returns `{}` when the registry needs no auth and `None` only when access is refused, so callers test `is None`, not truthiness: with no auth the sub-manifest digests of kept multi-arch tags would go unprotected and cleanup could delete them. Used only for fetching manifest lists.
- `_get_manifest_list_sub_digests(image)` — fetches a manifest list (multi-arch index) via Docker V2 API to enumerate sub-manifest digests; used to protect referenced platform manifests during cleanup.
- `get_old_ocir_images(images, keep_count, extra_repositories)` — returns `CleanupRecommendation`s of old commit-hash tags eligible for deletion, while preserving the deployed tag, `latest`, the newest `keep_count` tags, and any sub-manifests of kept tags.
- `get_orphaned_manifests(images, extra_repositories)` — finds `unknown@sha256:...` platform manifests no longer referenced by any tagged manifest list.
- `delete_ocir_images(cleanup_recommendations)` — deletes by OCID; 404s are treated as already-deleted. Returns `list[Image]` (returns `[]` when SDK unavailable — **not** `{}`).
- `get_image_creation_date(image) -> Optional[datetime]` — public, but not called anywhere in `packages/ocir_cleanup/src/`; only `packages/ocir_cleanup/tests/test_registry_client.py` exercises it. Don't assume something calls this in production.

Safety guards:
- Only OCIR images are considered (`image.is_ocir_image`).
- `latest` and the currently deployed tag are never deleted.
- Manifest-list sub-digests of kept tags are explicitly protected.
- Orphan detection skips a repo entirely if no manifest lists can be resolved (avoids deleting needed manifests when Docker auth fails).
- Deletion is opt-in via `OCIR_CLEANUP_ENABLED=true`.

### `packages/ocir_cleanup/src/ocir_cleanup/main.py`
`run_cleanup(config, notifier)` — always lists pods itself via `KubernetesClient`. If `CLEANUP_REPO` is set, the run is scoped to that single OCIR repo (image set filtered + `extra_repositories=[cleanup_repo]` so cleanup happens even with nothing deployed); otherwise it sweeps every image and uses `config.ocir_extra_repositories`.

Discovery also asks `KubernetesClient.get_helm_chart_images()` (core 0.5.0) for the chart versions Flux HelmReleases pin or have deployed, and unions them into the discovered images. That both protects each version the way a deployed tag is protected and makes the release's chart repository (e.g. `tnoff/oci-monitoring-exporter-chart`) a repository the sweep scans: a chart repo has no pod, so it is found only through its release, and needs no `OCIR_EXTRA_REPOSITORIES` entry. A chart repo no release names any more is therefore never swept. If listing the releases fails (Flux absent, or the account may not list them: it needs `get`/`list` on `helmreleases` and `helmrepositories`), the error is logged, the `ocir_cleanup.k8s.discover` span ends in ERROR, and the image sweep still runs with no chart repo in it, so no chart version loses protection. Chart repos hold one manifest per tag and no platform manifests, so orphan detection skips them.

A one-off run with `CLEANUP_REPO=<repo>` still protects the deployed tag: the cluster is running the old tag, so `get_old_ocir_images` finds it via k8s discovery. The deployed CronJob leaves `CLEANUP_REPO` unset (it is the only scheduled pruner).

`main()` returns an `int` (0/1); `__main__.py` does `sys.exit(main())`. Scan's `main()` also returns an `int`: 1 if any scan failed (`CompleteScanResult.failed_scans`, which includes unparseable extras), else 0, after telemetry is flushed. A config error still raises.

### `packages/scan/src/scan/discord_notifier.py` / `packages/ocir_cleanup/src/ocir_cleanup/discord_notifier.py`
Each package keeps only the report-shape method(s) it needs, both wrapping `oke_scanner_core.discord_webhook.DiscordWebhookClient`:
- `packages/scan/src/scan/discord_notifier.py`: `send_image_scan_report(complete_scan_result)`
- `packages/ocir_cleanup/src/ocir_cleanup/discord_notifier.py`: `send_cleanup_recommendations(cleanup)`, `send_deletion_results(images, scanned_repos=None, is_orphaned=False)` — `scanned_repos` drives the "No `<repo>` ... deleted" reporting for clean repos

**Library API**: both use `dappertable` v1.1.x — `Column` / `Columns`, `DapperTable(columns=Columns([...]))`, `.render()`, `len(table)`. The older `DapperTableHeader` / `DapperTableHeaderOptions` / `.print()` / `.size` API is gone.

All values passed to `add_row` should be strings. Each paginated page is sent as a separate webhook POST with a 1-second sleep between requests to respect rate limits (in `DiscordWebhookClient`, not per-package).

### `packages/rpst_sidecar/`
Go, `package main`, standard library only; test with `cd packages/rpst_sidecar && go test -race ./...` (tox does not run it; the Dockerfile's build stage runs `go vet` and `go test`, so CI's `build-rpst-sidecar` job is the gate). `Sidecar.refreshOnce()` is one exchange (testable on its own); `Sidecar.run(ctx)` only sleeps (`s.sleep`, cut short by ctx) and retries. The RSA-2048 key is generated once per process and reused for every exchange, so `private.pem` is written once, before the first `rpst`, and a reader never sees a token/key mismatch. Both files are written atomically (temp file, fsync, `os.Rename`) with mode 0640; `rpst` has NO trailing newline (the OCI SDK fails with "Invalid crypto padding" otherwise). `exchange()` re-reads `client_id`/`client_secret` and the SA token on every call, POSTs the token-exchange form to `{RPST_DOMAIN_URL}/oauth2/v1/token` with the `*http.Client` it is given (tests pass an `httptest` TLS server's client; the real one never follows redirects), and returns an `*ExchangeError` (messages redacted of secrets; an HTTP error status keeps up to 2000 chars of OCI's error JSON so the `ecid` survives, any other body is capped at 200 because a 2xx that is not 200 could carry a token). Failures never exit: exponential backoff with jitter, 2s doubling to a 120s cap, forever. Next refresh = `REFRESH_FRACTION` x (RPST `exp` - `iat`), falling back to `RPST_EXP_MINUTES`. JWT payloads are decoded without verifying signatures, for scheduling and the audit log line only. `--check` exits 1 unless `rpst` and `private.pem` exist and `exp` is more than 60s away. `--once` calls `runOnce()` and exits 0/1, for canary CronJobs and CronJob sidecars: up to `onceAttempts` (3) `refreshOnce()` tries with the same jittered 2s, 4s backoff (`onceBackoff`, a test seam), because there is no later refresh to fall back on. The line logged between tries is `RPST exchange failed on try N of 3, retrying in ...`, deliberately not `failed (attempt N)` (RPST Exchange Failing counts that form); only the last failure logs `RPST exchange failed: ` (the canary line). Every try is its own refresh span, so failed tries still reach the span metrics. A refresh that fails as the 3rd failure in a row (`exhaustedAfter`, `Sidecar.failures`, reset by a good refresh) also carries `exhausted="true"` (0.7.0), which docker-apps' span_metrics turns into a label so an alert can ignore a failure the next try fixed; it is never set to `false`, and `manifest_test.go` treats it as failure-only. `RPST_REQUEST_TIMEOUT` (seconds, default 10, max 120) is the per-call HTTP timeout. Compatibility with the Python image it replaced: manifests must call `rpst-sidecar ...` (the `python -m rpst_sidecar` form and its `python` link are gone since 0.3.0); the image keeps uid/gid 1000 and uses `CMD`, not `ENTRYPOINT`; log lines keep the `<time> - rpst_sidecar.main - <LEVEL> - <message>` shape. Package-level vars `now`, `fsync`, `writer` and `clientFor` are the test seams. `version` is set at build time from `packages/rpst_sidecar/VERSION` (`-ldflags -X main.version=...` in the Dockerfile; `--version` prints it), since there is no pyproject. Unit tests never touch the network. `trace.go` is opt-in tracing (`OTLP_TRACES_ENABLED`): a hand-written OTLP/HTTP JSON exporter, because the sidecar stays standard-library only; `refreshOnce()` emits an `rpst_sidecar.refresh` span with an `rpst_sidecar.exchange` child, a nil `*tracer` or `*span` is a no-op so the code never branches on whether tracing is on, and nothing about tracing may ever fail or delay an exchange (a bad endpoint warns and runs untraced, export is on a worker goroutine, a full queue drops). IDs are lowercase hex strings, which OTLP/JSON requires and a generic protobuf JSON parser does not check; the collector's own decoder (`go.opentelemetry.io/collector/pdata/ptrace`) is the right oracle. `telemetry.yaml` and `docs/telemetry-rpst-sidecar.md` are written by hand: edit the manifest, then render the doc with `otel_contract.export.render` and replace its "Generated by" line (it is not generated by the plugin); `manifest_test.go` fails when the span names, their attribute keys or the logger name drift from the code, and pins the log lines that Grafana matches as text (the `(attempt N)` counter feeds the RPST Exchange Failing alert). `logs.go` is the opt-in OTLP log export (`OTLP_LOGS_ENABLED`): `writeLine` in `main.go` writes every line to stdout and, with a shipper installed (`setLogShipper`, under `logMu`), queues a `logRecord` whose body is the message alone; a line written about a refresh is logged with `logInfoIn`/`logWarningIn`/`logErrorIn` and that span so the record carries its ids (`Sidecar.lastRefresh`). The shipper reports its own failures with `logLocal`, stdout only, never into its own queue; keep it that way. `trace.go` keeps the shared pieces (`signalConfigFromEnv`, `resourceAttributes`, `postJSON`). Validate the JSON with the collector's decoder (`plog.JSONUnmarshaler`), as for spans.

### `packages/audit_watch/`
`main.run(cfg, audit, identity, tenancy_id, now=None)` audits `[now - lag, now - lag - window]` in the tenancy and every compartment `list_compartments` returns, keeps events whose `identity.auth_type == "resource"` and groups them by (event name, status, event type, from-control-plane, HTTP method). `classify.flags(..., oke_service=True)` returns nothing for `LaunchInstance`/`TerminateInstance` (`classify.NODE_LIFECYCLE_EVENTS`), neither `DENIED` for the 404 the OKE service's first launch attempt gets nor `UNEXPECTED_WRITE`: `oke_service` is whether the event's source IP is inside `WatchConfig.oke_service_networks` (env `OKE_SERVICE_CIDRS`, empty by default, so nothing is excused unless the CronJob sets it), it is part of the group key, and the `seen` line says `oke_service=yes`. Never widen it to a name-only match or to other events: the same calls from a pod or node address, and every other event from that range, must still alert. `classify.flags()` marks `DENIED` (status 401/403/404; OCI answers a refused call with 404) and `UNEXPECTED_WRITE` (not a `Get/List/Summarize/Search/Inspect/Read/Describe` and not in `KNOWN_WRITE_EVENTS`; an UNNAMED event, `event=unknown`, counts as a read only when its request method is GET or HEAD or its request path is one of `classify.READ_ONLY_PATHS` (Block Volumes' `/v1/volumeAttachability` and `/v1/preLaunchAttachability`, the latter a POST), so the method and the path-check flag are part of the group key and must stay there, or an unnamed POST hides in a group of unnamed GETs or behind a check; keep that list to paths seen from OCI's own services and never match by method alone); flagged groups log at WARNING and the Grafana rules in docker-apps match the `audit-watch DENIED` / `audit-watch UNEXPECTED_WRITE` text, so changing those prefixes breaks the alerts. Resource-principal events have NO principal name (one shared principal id), so attribution is by source IP only. **Never read `identity.credentials`** (write events carry a live token there) **or the request headers and parameters.** `describe()` builds the `audit-watch detail` lines (event source, user agent, request action and path, resource name) logged after a flagged group, capped at `DETAIL_SAMPLES` per group; they deliberately do not start with `audit-watch DENIED` / `UNEXPECTED_WRITE`, so they do not count toward the alert. A test asserts it never reaches the log. `run(..., control_plane=frozenset())`: events whose source IP is in that set are grouped apart (the group key carries a `from_control_plane` flag) and `classify.flags(..., control_plane=True)` never returns `UNEXPECTED_WRITE` for them, only `DENIED`. `main()` fills the set from `control_plane.api_server_ips()`, which lists the `kubernetes` EndpointSlice in `default` through the in-cluster API with the mounted ServiceAccount token (urllib, no kubernetes client; `control_plane.urlopen` is the test seam). A failed lookup warns and continues with an empty set, never fails the Job. Returns 1 only when the span could not be audited. The SDK's pagination retries a 5xx with backoff (slow in tests): use 403 for failure tests.

### `packages/jwks_publisher/`
`main.run(cfg, hosted=None)` mirrors the live ServiceAccount key set into one world-readable object (tnoff/terraform#191). Order matters and each step is a guard: `jwks.fetch_live_jwks` (https only, pod ServiceAccount token) then `jwks.canonicalize` (must be a non-empty set of RSA RS256 signing keys with `kid`/`n`/`e`; any key with a private member is **refused, not stripped**; canonical form sorts by `kid` so ordering and whitespace never cause a write) then `HostedJwks.read` then compare, and only then `HostedJwks.write` with `if_match=<etag>` and a read-back. Any failure before the write leaves the hosted copy untouched and exits 1. The bot's policy is `use objects` (overwrite, no create/delete), so a missing object is an error by design -- terraform seeds it. The empty seed `{"keys":[]}` fails validation on purpose and is replaced on the first run. Do not weaken the private-member check, do not add `create`/`delete` paths, and do not add retries around `write`: a 412 means someone else changed the object and the next run should look at it afresh. Logs only (no OTel), by design.

### `packages/secret_age/`
`main()` runs up to four readers (`readers/oci_iam.py`, `readers/k8s.py`, `readers/vault.py` (opt-in, `ENABLE_VAULT_READER`), and the retired `readers/layer1_ledger.py`, which the deployment turns off), each in its own `try/except` so one failing source never blocks the report; `aggregator.aggregate()` buckets `Finding`s into rotate/warn/unknown/ok (oldest first); `discord_report.send_report()` posts tables plus a full CSV (one-shot runs only; `ENABLE_DISCORD_REPORT=false` skips it). With `SECRET_AGE_REFRESH_SECONDS` > 0, `main()` instead loops `run_cycle()` until SIGTERM, each pass recording every reader's outcome in a `telemetry.Snapshot` that observable gauges read (`secret_last_rotated_timestamp_seconds` etc., see the README); Mimir forgets a series five minutes after its last sample, so the process must stay up and the SDK re-exports the snapshot every `OTEL_METRIC_EXPORT_INTERVAL`. `Finding` carries `name`, `namespace` and `kind` (rotation or expiry) for those labels; a reader without a separate name is labelled by its `identifier`. Thresholds: `SECRET_AGE_WARN_DAYS=90`, `SECRET_AGE_ROTATE_DAYS=180`. See the README's "Secret-age tracker" section for the annotation contract (`secret-age-tracker.tnoff/last-rotated`, `unknown` sentinel, `expires-at`). Notes:

- It must keep `secrets list` metadata-only and never read `.data`; its RBAC is a separate ServiceAccount from the scanner's on purpose.
- The k8s reader skips a Secret for rotation age when it carries `reconcile.external-secrets.io/managed=true` (`ESO_MANAGED_LABEL` in `readers/k8s.py`; ESO sets it on every Secret it reconciles, including adopted `creationPolicy: Merge` ones). Those values come from the runtime vault and the Vault reader (`readers/vault.py`, by current-version time) is their one source of age; an adopted Secret's `last-rotated` annotation stays frozen at adoption, so reading it would report a second, wrong age. The `expires-at` finding is still emitted for them. Do not "fix" the skip by refreshing annotations from terraform: the Secrets are no longer terraform-managed (tnoff/terraform#377).
- The k8s reader also skips Secrets carrying any `key=value` label in `K8S_SKIP_LABELS` (`cfg.skip_labels`, default empty; deployed with cert-manager's `fao` and `managed-by=cert-manager` labels and `managed-by=flux-operator`, whose Secrets are renewed or owned by the operator, so creationTimestamp says nothing about rotation) and Secrets annotated `secret-age-tracker.tnoff/skip=true` (`SKIP_ANNOTATION`; for a credential nothing rotates, e.g. a long-lived self-signed webhook cert). `expires-at` findings are still emitted for all of them.
- OCI IAM findings deliberately carry no `rotation_command` (terraform-managed credentials; an out-of-band rotation causes state drift).
- `Layer.SEALED_SECRET` and its Discord title still exist in `finding.py`/`discord_report.py`, but no reader emits it; Sealed Secrets are decommissioned.
- `main()` returns an int; it does not use OpenTelemetry (stdout logging only).

## Docker Image

One `Dockerfile` per package at `packages/<name>/Dockerfile`, all built from
repo-root context (so each can `COPY packages/core`). Only `packages/scan/Dockerfile`
has a Trivy stage; `secret_age` has no OpenTelemetry deps, `ocir_cleanup` does.
Images are `iad.ocir.io/tnoff/oke-scan`, `.../ocir_cleanup`, `.../secret_age_tracker`
`.../jwks_publisher`, `.../rpst_sidecar` and `.../audit_watch` (CI builds and scans all six; `cd.yml` pushes each one and bumps its docker-apps pin). This section covers `packages/scan/Dockerfile`:

1. `trivy-builder` — `python:3.15-slim` + `curl` + `ca-certificates`, runs the official Trivy install script and drops the pinned `trivy` binary in `/usr/local/bin/`. Version pinned via `ARG TRIVY_VERSION`.
2. `py-builder` — `python:3.15-slim`, `pip install --prefix=/install ./packages/core ./packages/scan`.
3. Final stage — `python:3.15-slim`, applies security upgrades, copies `trivy` and `/install`, runs as non-root `scanner` (UID 1000).

The final image carries no `curl` / `wget` / `tar` / `git` / build toolchain. The Trivy DB is **not** pre-downloaded; `main()` fetches it on startup.

## CI/CD

The project uses **GitHub Actions**. `.github/workflows/` holds three callers plus the fleet failure notifier:

- `ci.yml` — on pull requests. One `Detect what changed` job decides what runs: the tox matrix (pytest on Python 3.13-3.15, plus pylint and bandit on 3.15, with a diff-cover gate on 3.15) when a Python package, the root `pyproject.toml`, `tox.ini` or `.github/` changed; and an `images` list for the build matrix. `Build and scan <package>` runs once per package whose Dockerfile, `pyproject.toml`, `VERSION`, `src/` (the Go sidecar: `*.go`, `go.mod`, `go.sum`) or the root `.dockerignore` changed, passing that package's `dockerfile` (the reusable `docker-build-check.yml` defaults to a root `Dockerfile`, which does not exist here). `packages/core/` flips no image: every image installs its pinned `core-vX.Y.Z` tarball. The secret scan and the workflow contracts check share one job. `bump-version` (Renovate `dev-` branches only) bumps each affected package. `CI result` is the one required context; a new package directory must be added to the `tests` and `images` filters, or its changes ship unchecked.
- `cd.yml` — on `main`, one run per push. When any `packages/*/VERSION` changed it folds every package's changelog, tags each package from its own `VERSION` (see Versioning), and the mirror runs on every push. Each image has its own explicit `push-image-<name>` / `trigger-bump-<name>` pair (not a matrix: matrix job outputs are not addressable per leg, and the bump needs the exact tag its own paired push produced), and a pair runs only when **that package's `VERSION` changed and something its image is built from changed too** (Dockerfile, `pyproject.toml`, `src/`; the Go sidecar: `*.go`, `go.mod`, `go.sum`). The bump sources are `oke-scan`, `secret-age-tracker`, `ocir-cleanup`, `jwks-publisher`, `rpst-sidecar` and `audit-watch`, and each job hardcodes its OCIR `repo_name` (`oke-scan`, `secret_age_tracker`, `ocir_cleanup`, `jwks_publisher`, `rpst_sidecar`, `audit_watch`). The TechDocs publish and the tox cache re-warm are jobs here too, gated on what changed.
- `scheduled.yml` — weekly: Renovate, branch cleanup and a full tox run. A manual run does Renovate only, unless you tick branch cleanup or set `tox` to `cache` or `full`.

Each job calls a reusable workflow or a composite action from `tnoff/github-workflows`, SHA-pinned in `uses:` and kept current by Renovate's github-actions manager.

## Versioning

Every package is versioned on its own, `core` included. `packages/<pkg>/VERSION` is the single source (each
Python package's `pyproject.toml` reads it via `[tool.setuptools.dynamic]`, and each Dockerfile copies it in;
the Go `rpst_sidecar` build embeds it with `-ldflags -X main.version`), and
`packages/<pkg>/CHANGELOG.md` is its changelog. Releases are tagged `<pkg>-vX.Y.Z`, named after the package
directory (`core-v0.3.0`, `scan-v0.1.0`, `secret_age-v0.1.0`). The repo-wide `VERSION` and `vX.Y.Z` tags stopped
at `v0.10.19`; the root `CHANGELOG.md` keeps that history.

- `.github/scripts/package-version-files.sh` lists the `VERSION` files for the shared workflows'
  `version_files_command`: `changed` (packages the PR touches) for `bump-version`, `all` for
  `assemble-changelog` and the tag step.
- `core` ships like any other dependency. scan, secret_age and ocir_cleanup depend on
  `oke-scanner-core @ https://github.com/tnoff/oke-utilities/archive/refs/tags/core-vX.Y.Z.tar.gz#subdirectory=packages/core`,
  and their Dockerfiles no longer copy `packages/core`, so a core change reaches no image and flips no
  image filter in `ci.yml`/`cd.yml`. Renovate's `custom.regex` manager tracks the `core-v*` tags
  (`extractVersion` ignores every other tag stream) under the `dev-` prefix, and moves all three pins in one PR.
  That PR touches all three packages, so `bump-version` bumps and releases each of them. Keep the three pins on
  the same tag: tox installs them into one env.
- tox does not list `packages/core` in `deps` (pip refuses the tarball pin plus an editable core in one command);
  `commands_pre` installs the editable core over the pinned one, so every package is tested against core at HEAD.
- `bump-version` (Renovate `dev-` branches only) patch-bumps each affected package and drops a fragment in
  `packages/<pkg>/changelog.d/`. A PR that touches no package (root dev tooling, workflows) bumps nothing.
- `assemble-changelog` folds every package's fragments in one `docs: assemble changelog for N package(s)` commit.
- The `Tag packages` step in `cd.yml` is inline because the shared tag action reads one version file and tags bare
  `vX.Y.Z`. It runs after the fold, on the fold commit, and creates each missing `<pkg>-v<VERSION>` tag.
- Human PRs bump by hand: edit `packages/<pkg>/VERSION` and add a `packages/<pkg>/changelog.d/<name>.md`
  fragment. A fragment without a bump fails the fold, by design.
- Image tags are unchanged (`latest` + short SHA). The package version is not an image tag. A package's image
  is pushed only on a merge that bumps that package's `VERSION` and changes something its image is built from,
  so a source change merged without its bump ships nothing until the bump (the old `release.yml` pushed an
  image for any change under `packages/<pkg>/`, tests and changelog included).

## Code Quality

Configuration lives in root `pyproject.toml` -- which has no importable code
of its own (see File Structure above), but is the single source both tox
and pylint actually use:
- `[project.optional-dependencies].dev` — `bandit`, `pylint`, `pytest`, `pytest-cov`, `pytest-mock`, `pytest-asyncio`, `tox`, `coverage`. tox's `extras = dev` installs these for every testenv; no package's own pyproject.toml carries a competing copy.
- `[tool.pylint.*]` — pylint rules (max line length 120, etc.). tox's combined `pylint packages/core/src packages/scan/src ...` invocation runs from repo-root cwd, and pylint discovers config from CWD -- so this is the block in effect for all four packages. No package's own `pyproject.toml` carries a `[tool.pylint.*]` block; don't add one without checking it would actually be read.

`tox.ini` defines envs `py313`..`py315` and exposes `pytest`, `pylint`, `bandit` as individual envs.

Running locally:

```bash
pip install -e ".[dev]"
tox              # full matrix
tox -e py313     # single python version
tox -e pytest    # pytest only
tox -e pylint    # pylint only
tox -e bandit    # bandit only
```

Current state: **100% line coverage**, pylint 10.00/10, bandit clean.

## Common Tasks

### Adding a new configuration option
1. Add the field to the relevant Config -- `Config` in `packages/scan/src/scan/config.py` (scan), `CleanupConfig` in `packages/ocir_cleanup/src/ocir_cleanup/config.py`, or `SecretAgeConfig` in `packages/secret_age/src/secret_age/config.py`. These no longer share fields; adding a scan-only option doesn't touch the other two.
2. Add it to `from_env()` with `os.getenv()` (and a default).
3. Update that package's own `tests/conftest.py::base_config` fixture so existing tests still pass — it constructs the Config dataclass directly, so a missing field raises `TypeError`.
4. Update the env-var table in `README.md` and `DEVELOPMENT.md`.
5. If it gets stored as a secret, update `k8s/secret-example.yaml` and the relevant CronJob manifest in `docker-apps`.

### Adding observability to a new module
1. `from logging import getLogger`
2. `logger = getLogger(__name__)` at module level.
3. Don't attach a log handler — the root logger's OTLP handler already exports it.
4. Spans, where a step is worth timing, come from `trace.get_tracer(__name__)` (no-ops unless `OTLP_TRACES_ENABLED`); document each in the package's `telemetry.yaml` with its `kind`.

### Dashboards and alert rules (`observability/`)
Grafana dashboards and alert rules for jwks-publisher, audit-watch, ocir-cleanup, rpst-sidecar, the scanner (`scan`) and secret-age live in `observability/` and are applied to the cluster by Flux (tnoff/docker-apps#2341, `clusters/prod/federated-oke-utilities.yaml`), through the Grafana Operator. Only what the apps themselves emit goes here (spans, their span metrics, logs); kube-state views such as "time since the last successful Job" and the `*-stale` rules stay in docker-apps.
- `observability/dashboards/*.json` are generated once and then edited as JSON; keep a dashboard's `uid` (`oke-<app>`) and its entry in `dashboards.yaml` and `kustomization.yaml` in step.
- `observability/library-panels/*.json` are library panels (`rpst-sidecar-tokens`, `rpst-sidecar-failures`) that system dashboards in docker-apps and the RPST Sidecar dashboard embed by uid and name, filtering on a `$namespaces` variable the dashboard defines. Each file is the bare panel (not a create request) and needs a `name`: the Operator names a library panel from the model's `name`, not its `title`. Keep the uid and name stable. `observability-lint` reads them from v0.16.0; before that, run their queries in Loki by hand.
- `RPST Exchange Failing` is one alert per namespace and takes its `system` label from it (the cluster rules' namespace mapping). `RPST Exchange Retries Exhausted` (`oke-utilities-rpst-retries-exhausted`, same per-namespace shape) replaced the span-success rule for the sidecar: every try is its own error span and the sidecars emit about 25 spans per 30 minutes, so one IDCS timeout that the next try fixed read as 92% success and paged (12-24, 12-29). The sidecar (0.7.0) sets `exhausted=true` on a `rpst_sidecar.refresh` span that is the 3rd failure in a row (a loop that failed 3 times running, or the last try of a `--once` run), and the collector keeps `exhausted` and `namespace` as span-metric dimensions (declared in `observability/lint.yaml`). The rule is a Mimir query on `traces_span_metrics_calls{exhausted="true"}` by `namespace`; a series with that label only exists for the 30 minutes after such a span (`metrics_expiration`), so its presence is the signal and `increase()` is not used (a new counter starts at 1 and would miss the first one). It was a Loki rule on the log lines for its first day (#309). The `Span success rate` panel stays as a view. `RPST Token Not Refreshed` (`oke-utilities-rpst-token-stale`) watches only this repo's own long-running workload, the `secret-age-exporter` Deployment (ServiceAccount `secret-age-tracker`): it fires when the ServiceAccount issued tokens in the 3 hours before the last 2 and none in the last 2, which is a sidecar that stopped without a logged failure (a token lasts 3 hours and refreshes every 90 minutes, so that is about an hour of warning). Other systems' long-running ServiceAccounts are watched by their own systems' rules in tnoff/docker-apps (`system-<name>-rpst-token-stale`), because this repo cannot know what runs there. A CronJob's sidecar issues once and goes away, so it stays off any list.
- A query on span metrics must name a span some `telemetry.yaml` declares (`observability-lint check .`, run in CI). Span metrics' `service_name` is the manifest's `service`, which for ocir_cleanup is `ocir-cleanup-cronjob`.
- Span-metric duration buckets stop at 15 s: a run longer than that (ocir-cleanup takes minutes) reads as 15 s, so its dashboard takes durations from Tempo.
- The scanner runs once a day and the secret-age exporter once an hour, but span metrics expire 30 minutes after the last span, so their span panels use `$__range` (the scanner's dashboard defaults to 7 days) and the span-success rules look back 30 minutes and fire while the failed run is still in the window. The `*-stale` rules cover a run that never happened. The secret-age exporter has no log shipping, so its dashboard has no logs panel.
- The rpst sidecar's spans (`rpst_sidecar.refresh`, `rpst_sidecar.exchange`) exist since tracing was turned on in docker-apps (`OTLP_TRACES_ENABLED`, tnoff/docker-apps#2459). Each pod refreshes about every 90 minutes, so panels over spans use long windows (3h), not 5m rates.
- Each app also has an `oke-utilities-<app>-spans-absent` rule: `absent_over_time(traces_span_metrics_calls{service_name=...}[window])` with a window longer than the app's cadence (1h, the scanner 36h, secret-age and rpst 3h). `absent_over_time` returns 1 when nothing was seen and no data when spans exist, so the rule's `noDataState` is `OK` and its threshold is `> 0`. It needs a window longer than the cadence and it works because Mimir keeps the history after the series expire. A brand-new app fires it until its first span.
- A new app's span-success and spans-absent rules, and a dashboard for a scheduled one, can be started from `observability-lint generate-rules --prefix oke-utilities --name <app> --service <service_name> --title "<Title>" --cadence "every 10 minutes" --absent-window 1h` and `observability-lint generate-dashboard --uid oke-<app> --title "<Title>" --service <service_name> --run-span <span> --cadence "every 10 minutes"` (v0.7.0 or later). Paste the rules under `spec.rules` in `alerts/oke-utilities.yaml` and add the dashboard to `dashboards.yaml` and `kustomization.yaml` as usual; the output is a starting point to edit, not something to regenerate. The existing rules were written by hand before the generator existed and match its output.
- Alert rule uids are `oke-utilities-<name>` and at most 40 bytes (the CRD rejects longer ones; Flux's dry-run is the first place that shows it). Do not reuse the old uids that are tombstoned in docker-apps' `rules.yaml`.
- New dashboards default to no auto-refresh.

### Adding a new metric
1. Add the gauge/counter creation to `create_metrics()` in `packages/scan/src/scan/telemetry.py` and add it as a field on the `Metrics` dataclass. (Scan-only concept -- `packages/ocir_cleanup` has no metrics instrument of its own today.)
2. Pass the `Metrics` instance to the module that needs it.
3. Always check for `None` before recording (`if self.metrics:`).
4. Document it in `README.md` if user-facing.
5. Drive it through the real instrument in `packages/scan/tests/test_telemetry_contract.py` and run that package's tests with `--telemetry-update` so `packages/scan/telemetry.yaml` lists it.

### Testing locally
1. Ensure `kubectl` can reach the target cluster.
2. Ensure `~/.oci/config` is set up if you intend to exercise OCIR paths (only relevant for `packages/ocir_cleanup` and `packages/secret_age` -- scan no longer touches OCI at all).
3. Export any env vars you need (see DEVELOPMENT.md).
4. Run: `python -m scan`, `python -m ocir_cleanup`, or `python -m secret_age`.

## Common Pitfalls

1. **DO NOT** use `structlog` — stick to standard `logging.getLogger()`.
2. **DO NOT** put secrets, webhook URLs, credentials or per-CVE detail in span attributes, and keep spans coarse; tracing is opt-in (`OTLP_TRACES_ENABLED`).
3. **DO NOT** reintroduce `Image.version` / `ImageVersion` / semver comparison — they were removed along with the image-update check.
4. **DO NOT** forget to update `packages/scan/tests/conftest.py::base_config` or `packages/ocir_cleanup/tests/conftest.py::base_config` when adding a field to the respective Config; each fixture constructs its dataclass directly, so a missing field raises `TypeError`.
5. **DO NOT** forget to check `if self.metrics:` before recording — it can be `None`.
6. **DO NOT** commit real secrets — use `k8s/secret-example.yaml` as the template.
7. **DO NOT** add a new unconditional import to `oke_scanner_core.telemetry` (or any other core module) without checking whether it belongs behind an extra — that module is the one place a careless addition would leak the OpenTelemetry SDK into `secret_age`'s image.
8. **REMEMBER** OCIR deletion is destructive — keep `OCIR_CLEANUP_ENABLED=false` for any new repo until you've reviewed the dry-run recommendations.
9. **REMEMBER** the Trivy DB is downloaded at runtime, not baked into the image; the first scan in a fresh cache will be slower.
10. **REMEMBER** `dappertable` is v1.1.x — `Column` / `Columns` / `render()` / `len(table)`, not the older `DapperTableHeader` / `print()` / `.size` API.
11. **REMEMBER** when patching `cleanup.registry_client.oci` in tests, `except oci.exceptions.ServiceError` resolves against the mock; set `mock_oci.exceptions.ServiceError = ServiceError` (the real class) if a test needs the except branch to actually catch.
