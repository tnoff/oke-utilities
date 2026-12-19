"""Configuration for the secret-age tracker, loaded from env vars."""

import os
from dataclasses import dataclass


def parse_label_selectors(raw: str) -> tuple[tuple[str, str], ...]:
    """Parse `key=value,key=value` into (key, value) pairs. Blank entries are ignored; an entry
    without `=` or with an empty key raises ValueError so a typo fails the run loudly instead of
    silently skipping nothing."""
    pairs = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        key, sep, value = entry.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            raise ValueError(f"invalid label selector {entry!r}, expected key=value")
        pairs.append((key, value))
    return tuple(pairs)


@dataclass
class SecretAgeConfig:
    """Tracker config; populated by `from_env`."""

    # Discord webhook — same value as the scanner's (security_scans_webhook).
    discord_webhook_url: str

    # Rotation thresholds. Defaults match docs/projects/secret-age-tracker.md.
    warn_days: int
    rotate_days: int

    # Layer-1 ledger ConfigMap (security-scanner ns) — name of the
    # ConfigMap whose data is `{tfvar_name: YYYY-MM-DD}`.
    layer1_configmap_name: str = "layer-1-rotation-ledger"
    layer1_configmap_namespace: str = "security-scanner"

    # OCI compartment to enumerate users in — tenancy root.
    # Sourced from the standard OCI config-file profile mounted at
    # ~/.oci/config (same as the scanner).
    oci_tenancy_ocid: str = ""

    # When false, skip the OCI reader (useful for local dev without OCI auth).
    enable_oci_reader: bool = True
    enable_k8s_reader: bool = True
    enable_layer1_reader: bool = True
    # Runtime secrets vault (tnoff/terraform#341). Off by default so an image rolled out
    # before its IAM policy exists does not start failing; the CronJob turns it on.
    enable_vault_reader: bool = False

    # Spans over OTLP (OTLP_TRACES_ENABLED); off by default, spans are no-ops without it. Logs go to stdout only.
    otlp_traces_enabled: bool = False

    # Gauges over OTLP (OTLP_METRICS_ENABLED): rotation and expiry timestamps per secret and the
    # health of each reader. Mimir drops a series about five minutes after its last sample, so
    # this is only useful together with refresh_seconds > 0. Off by default.
    otlp_metrics_enabled: bool = False
    # Never read from the environment: logs stay on stdout. Present because core's setup_telemetry
    # looks at both switches.
    otlp_logs_enabled: bool = False

    # 0 (default): one pass, post the report, exit (the CronJob). > 0: stay up, re-read every
    # source this many seconds and keep the gauges current; never posts the Discord report.
    refresh_seconds: int = 0

    # Post the Discord report at the end of a one-shot run. Ignored when refresh_seconds > 0.
    enable_discord_report: bool = True

    # K8s Secrets carrying any of these (label, value) pairs are skipped for rotation age: they are
    # owned and renewed by an operator (cert-manager, the Flux Operator), so creationTimestamp says
    # nothing about rotation. Empty by default; set K8S_SKIP_LABELS in the deployment.
    skip_labels: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_env(cls) -> "SecretAgeConfig":
        return cls(
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", ""),
            warn_days=int(os.getenv("SECRET_AGE_WARN_DAYS", "90")),
            rotate_days=int(os.getenv("SECRET_AGE_ROTATE_DAYS", "180")),
            layer1_configmap_name=os.getenv("LAYER1_CONFIGMAP_NAME", "layer-1-rotation-ledger"),
            layer1_configmap_namespace=os.getenv("LAYER1_CONFIGMAP_NAMESPACE", "security-scanner"),
            oci_tenancy_ocid=os.getenv("OCI_TENANCY_OCID", ""),
            enable_oci_reader=os.getenv("ENABLE_OCI_READER", "true").lower() == "true",
            enable_k8s_reader=os.getenv("ENABLE_K8S_READER", "true").lower() == "true",
            enable_layer1_reader=os.getenv("ENABLE_LAYER1_READER", "true").lower() == "true",
            enable_vault_reader=os.getenv("ENABLE_VAULT_READER", "false").lower() == "true",
            skip_labels=parse_label_selectors(os.getenv("K8S_SKIP_LABELS", "")),
            otlp_traces_enabled=os.getenv("OTLP_TRACES_ENABLED", "false").lower() == "true",
            otlp_metrics_enabled=os.getenv("OTLP_METRICS_ENABLED", "false").lower() == "true",
            refresh_seconds=int(os.getenv("SECRET_AGE_REFRESH_SECONDS", "0")),
            enable_discord_report=os.getenv("ENABLE_DISCORD_REPORT", "true").lower() == "true",
        )
