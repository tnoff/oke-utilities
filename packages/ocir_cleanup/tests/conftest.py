"""Shared test fixtures for cleanup tests."""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from unittest.mock import Mock
from ocir_cleanup.config import CleanupConfig


@pytest.fixture
def base_config():
    """Create a base test configuration with all required fields."""
    return CleanupConfig(
        otlp_endpoint="http://localhost:4318",
        otlp_insecure=True,
        otlp_metrics_enabled=True,
        otlp_logs_enabled=True,
        otlp_traces_enabled=False,
        namespaces=[],
        exclude_namespaces=["kube-system", "kube-public"],
        discord_webhook_url="",
        ocir_cleanup_enabled=False,
        ocir_cleanup_keep_count=5,
        ocir_extra_repositories=[],
        cleanup_protect_tags_regex="",
        cleanup_group_by_regex="",
        cleanup_repo="",
    )


@pytest.fixture
def mock_logger_provider():
    """Create a mock logger provider."""
    return Mock()


@pytest.fixture(autouse=True)
def no_real_tracer_provider(monkeypatch):
    """main() tests hand it Mock configs, whose otlp_traces_enabled is truthy; never build a real OTLP exporter."""
    monkeypatch.setattr('ocir_cleanup.main.setup_tracing', lambda config: None)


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
