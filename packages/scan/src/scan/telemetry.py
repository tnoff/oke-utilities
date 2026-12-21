"""Scan-specific telemetry: the "image_scan" gauge metric, and the tracer for its spans. Generic OTel
setup/teardown lives in oke_scanner_core.telemetry, shared with cleanup.
"""

from dataclasses import dataclass
from typing import Any, Optional
from opentelemetry import trace
from opentelemetry.sdk.metrics import MeterProvider
from oke_scanner_core.telemetry import setup_telemetry, setup_tracing, shutdown_telemetry

__all__ = ["setup_telemetry", "setup_tracing", "shutdown_telemetry", "Metrics", "create_metrics", "TRACER"]

# Spans are no-ops until setup_tracing registers a provider (OTLP_TRACES_ENABLED)
TRACER = trace.get_tracer(__name__)


@dataclass
class Metrics:
    """Application metrics for vulnerability scanning."""

    scan_total: Any  # OpenTelemetry Gauge instrument


def create_metrics(meter_provider: Optional[MeterProvider]) -> Optional[Metrics]:
    """Create application metrics.

    Args:
        meter_provider: MeterProvider instance, or None if metrics disabled

    Returns:
        Metrics dataclass, or None if meter_provider is None
    """
    if not meter_provider:
        return None

    meter = meter_provider.get_meter(__name__)
    return Metrics(
        scan_total=meter.create_gauge(
            "image_scan",
            description=("Current vulnerability count per image by severity; severity=failed is 1 if the "
                         "image's scan failed this run, 0 if it succeeded"),
            unit="1",
        ),
    )
