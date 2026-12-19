"""Shared fixtures for secret_age tests."""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from secret_age.config import SecretAgeConfig


@pytest.fixture
def cfg():
    """Default tracker config — readers all enabled, default thresholds."""
    return SecretAgeConfig(
        discord_webhook_url="",
        warn_days=90,
        rotate_days=180,
        layer1_configmap_name="layer-1-rotation-ledger",
        layer1_configmap_namespace="security-scanner",
        oci_tenancy_ocid="ocid1.tenancy.oc1..test",
    )


@pytest.fixture
def spans():
    """The spans finished during one test.

    The otel-contract plugin installs the global tracer provider, so a processor is added to it here, per
    test (it cannot be added at import, before the plugin has made the real provider) and taken off after.
    """
    exporter = InMemorySpanExporter()
    processor = SimpleSpanProcessor(exporter)
    trace.get_tracer_provider().add_span_processor(processor)
    yield exporter
    processor.shutdown()
