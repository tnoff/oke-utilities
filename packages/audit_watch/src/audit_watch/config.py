"""Configuration for the audit watcher, loaded from env vars."""

import ipaddress
import os
from dataclasses import dataclass

# Writes seen from resource principals in normal operation: the OKE cloud controller keeping
# load balancers and VNICs in step with Services. Measured over 12 hours; reads are not listed
# because anything that only reads is never flagged.
DEFAULT_KNOWN_WRITES = "UpdateInternalVnic,UpdateNetworkLoadBalancer"


class ConfigError(ValueError):
    """An environment variable holds a value the watcher cannot use."""


@dataclass(frozen=True)
class WatchConfig:
    """Watcher config; populated by `from_env`."""

    # The audited span is [now - lag - window, now - lag]. The lag covers the minutes the Audit
    # service takes to make an event listable; the window should match the CronJob schedule
    # (plus a little overlap so an event on a boundary is not missed).
    window_minutes: int = 12
    lag_minutes: int = 5

    # Event names a resource principal may perform that are not reads.
    known_writes: frozenset = frozenset(DEFAULT_KNOWN_WRITES.split(","))

    # Networks the OKE service itself calls from. It launches and terminates the cluster's worker instances
    # from there whenever nodes are replaced, and its first launch attempt is answered 404 before the retry
    # succeeds. Empty means nothing is excused: the same calls from anywhere else are always reported.
    oke_service_networks: tuple = ()

    # Logs and spans over OTLP (OTLP_LOGS_ENABLED, OTLP_TRACES_ENABLED), both off by default: spans are no-ops without
    # the flag, and the logs always also go to stdout, so `kubectl logs` works with or without a collector.
    otlp_logs_enabled: bool = False
    otlp_traces_enabled: bool = False
    # Never read from the environment: no metrics are sent. Present because core's setup_telemetry reads it.
    otlp_metrics_enabled: bool = False

    @classmethod
    def from_env(cls) -> "WatchConfig":
        """Read and validate the environment."""
        try:
            window = int(os.getenv("WINDOW_MINUTES", "12"))
            lag = int(os.getenv("LAG_MINUTES", "5"))
        except ValueError as exc:
            raise ConfigError(f"WINDOW_MINUTES and LAG_MINUTES must be integers: {exc}") from exc
        if window < 1 or lag < 0:
            raise ConfigError("WINDOW_MINUTES must be at least 1 and LAG_MINUTES at least 0")
        names = os.getenv("KNOWN_WRITE_EVENTS", DEFAULT_KNOWN_WRITES)
        try:
            networks = tuple(
                ipaddress.ip_network(n.strip()) for n in os.getenv("OKE_SERVICE_CIDRS", "").split(",") if n.strip()
            )
        except ValueError as exc:
            raise ConfigError(f"OKE_SERVICE_CIDRS must be a comma-separated list of CIDRs: {exc}") from exc
        return cls(
            window_minutes=window,
            lag_minutes=lag,
            known_writes=frozenset(n.strip() for n in names.split(",") if n.strip()),
            oke_service_networks=networks,
            otlp_logs_enabled=os.getenv("OTLP_LOGS_ENABLED", "false").lower() == "true",
            otlp_traces_enabled=os.getenv("OTLP_TRACES_ENABLED", "false").lower() == "true",
        )
