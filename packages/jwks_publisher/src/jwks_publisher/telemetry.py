"""The publisher's tracer, shared by its modules.

Spans are no-ops until `oke_scanner_core.telemetry.setup_tracing` registers a provider (OTLP_TRACES_ENABLED).
Attributes carry outcomes and counts only: never a key id, a key's value or the key set itself.
"""

from opentelemetry import trace

TRACER = trace.get_tracer(__name__)
