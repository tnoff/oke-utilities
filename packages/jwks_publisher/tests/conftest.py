"""Shared fixtures for jwks_publisher tests."""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from jwks_publisher.config import JwksPublisherConfig


@pytest.fixture
def cfg():
    """Default publisher config."""
    return JwksPublisherConfig(bucket_name="k8s_oidc_jwks")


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
