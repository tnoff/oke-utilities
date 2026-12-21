"""The spans the watcher emits (documented in telemetry.yaml): its listings, its lookup and the run."""

import logging
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock

import oci
import pytest
from opentelemetry.trace import SpanKind, StatusCode

from audit_watch import main as m
from audit_watch.control_plane import ControlPlaneError

from conftest import NOW, TENANCY, FakeAudit, FakeIdentity, Failing, event


def one(spans, name):
    """The single finished span with this name."""
    (span,) = [span for span in spans.get_finished_spans() if span.name == name]
    return span


def named(spans, name):
    return [span for span in spans.get_finished_spans() if span.name == name]


def traced_run(cfg, by_compartment, comps=("c1",), identity=None, audit=None):
    """One pass under a root span, as main makes it."""
    with m.TRACER.start_as_current_span("audit_watch.run") as root:
        code = m.run(cfg, audit or FakeAudit(by_compartment), identity or FakeIdentity(comps), TENANCY, now=NOW)
        root.set_status(StatusCode.OK if code == 0 else StatusCode.ERROR)  # main ends its root with a status too
        return code


def test_the_run_carries_its_totals_and_each_compartment_is_a_listing(cfg, spans):
    code = traced_run(cfg, {
        "c1": [event("GetThing"), event("UpdateThing", ip="10.0.0.9")],
        "c2": [event("GetThing", auth_type="user")],
    }, comps=("c1", "c2"))

    assert code == 0
    root = one(spans, "audit_watch.run")
    assert dict(root.attributes) == {"compartments": 3, "resource_events": 2, "flagged": 1}
    listings = named(spans, "audit_watch.audit.list")
    assert sorted(span.attributes["resource_events"] for span in listings) == [0, 0, 2]
    assert {span.kind for span in listings} == {SpanKind.CLIENT}
    assert all(span.parent.span_id == root.context.span_id for span in listings)
    assert dict(one(spans, "audit_watch.compartments.list").attributes) == {"compartments": 3}


def test_no_credential_reaches_a_span(cfg, spans):
    traced_run(cfg, {"c1": [event("UpdateThing", credentials="SECRET-TOKEN-VALUE", path="/secret/path")]})

    dumped = " ".join(str(dict(span.attributes)) for span in spans.get_finished_spans())
    assert "SECRET" not in dumped and "/secret/path" not in dumped and "10.0.0.5" not in dumped


def test_a_failed_listing_is_an_error_span_and_the_run_returns_one(cfg, spans):
    error = oci.exceptions.ServiceError(403, "NotAuthorized", {}, "message")

    code = traced_run(cfg, {}, audit=Failing(error))

    assert code == 1
    assert one(spans, "audit_watch.audit.list").status.status_code == StatusCode.ERROR


def test_a_failed_compartment_listing_is_an_error_span(cfg, spans):
    error = oci.exceptions.ServiceError(404, "Code", {}, "message")

    assert traced_run(cfg, {}, identity=Failing(error)) == 1

    assert one(spans, "audit_watch.compartments.list").status.status_code == StatusCode.ERROR


class TestMain:
    @pytest.fixture
    def clients(self, monkeypatch):
        monkeypatch.delenv("WINDOW_MINUTES", raising=False)
        signer = SimpleNamespace(region="us-sanjose-1", tenancy_id=TENANCY)
        with mock.patch.object(m.oci.auth.signers, "get_resource_principals_signer", return_value=signer), \
                mock.patch.object(m.oci.audit, "AuditClient"), mock.patch.object(m.oci.identity, "IdentityClient"):
            yield

    def test_a_clean_pass_is_an_ok_internal_root_with_the_lookup_as_a_client_child(self, clients, spans):
        del clients
        with mock.patch.object(m, "api_server_ips", return_value=frozenset({"10.0.0.10", "10.0.0.11"})), \
                mock.patch.object(m, "run", return_value=0):
            assert m.main([]) == 0

        root = one(spans, "audit_watch.run")
        assert root.kind == SpanKind.INTERNAL
        assert root.status.status_code == StatusCode.OK
        lookup = one(spans, "audit_watch.control_plane.lookup")
        assert (lookup.kind, dict(lookup.attributes)) == (SpanKind.CLIENT, {"addresses": 2})
        assert lookup.parent.span_id == root.context.span_id

    def test_a_pass_that_could_not_audit_is_an_error_root(self, clients, spans):
        del clients
        with mock.patch.object(m, "api_server_ips", return_value=frozenset()), mock.patch.object(m, "run", return_value=1):
            assert m.main([]) == 1

        assert one(spans, "audit_watch.run").status.status_code == StatusCode.ERROR

    def test_a_failed_lookup_is_an_error_span_but_the_run_carries_on(self, clients, spans, caplog):
        del clients
        with mock.patch.object(m, "api_server_ips", side_effect=ControlPlaneError("HTTP 403")), \
                mock.patch.object(m, "run", return_value=0), caplog.at_level(logging.WARNING):
            assert m.main([]) == 0

        assert one(spans, "audit_watch.control_plane.lookup").status.status_code == StatusCode.ERROR
        assert one(spans, "audit_watch.run").status.status_code == StatusCode.OK

    def test_the_tracer_provider_is_flushed_even_when_the_pass_raises(self, clients, spans, monkeypatch):
        del clients
        tracer_provider = Mock()
        monkeypatch.setattr(m, "setup_tracing", lambda cfg: tracer_provider)
        with mock.patch.object(m, "api_server_ips", return_value=frozenset()), \
                mock.patch.object(m, "run", side_effect=RuntimeError("boom")), pytest.raises(RuntimeError):
            m.main([])

        tracer_provider.force_flush.assert_called_once()
        assert one(spans, "audit_watch.run").status.status_code == StatusCode.ERROR

    def test_a_bad_config_starts_no_trace(self, monkeypatch, spans):
        monkeypatch.setenv("WINDOW_MINUTES", "nope")

        assert m.main([]) == 1

        assert not spans.get_finished_spans()
