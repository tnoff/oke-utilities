"""The spans the tracker emits (documented in telemetry.yaml): its readers, its report and the run."""

from unittest.mock import Mock, patch

import pytest
from opentelemetry.trace import SpanKind, StatusCode

from secret_age.finding import Finding, Layer, Severity
from secret_age.main import main, read_all


def one(spans, name, **attributes):
    """The single finished span with this name (and attributes, when several share the name)."""
    (span,) = [span for span in spans.get_finished_spans()
               if span.name == name and all(span.attributes.get(k) == v for k, v in attributes.items())]
    return span


def finding(severity=Severity.OK):
    return Finding(layer=Layer.OCI_IAM, identifier="x", last_rotated=None, age_days=10,
                   severity=severity, rotation_command="cmd")


@pytest.fixture
def readers():
    """Every reader stubbed to return nothing; tests override the one they care about."""
    with patch("secret_age.main.oci_reader.read_findings", return_value=[finding(), finding()]) as oci, \
         patch("secret_age.main.k8s_reader.read_findings", return_value=[]) as k8s, \
         patch("secret_age.main.layer1_reader.read_findings", return_value=[]) as layer1, \
         patch("secret_age.main.vault_reader.read_findings", return_value=[]) as vault:
        yield {"oci": oci, "k8s": k8s, "layer1": layer1, "vault": vault}


def test_each_enabled_reader_is_a_client_span_with_its_finding_count(cfg, readers, spans):
    cfg.enable_vault_reader = True

    found, failed = read_all(cfg)

    assert (len(found), failed) == (2, 0)
    oci = one(spans, "secret_age.reader", reader="oci")
    assert oci.kind == SpanKind.CLIENT
    assert dict(oci.attributes) == {"reader": "oci", "findings": 2}
    assert {span.attributes["reader"] for span in spans.get_finished_spans()} == {"oci", "k8s", "layer1", "vault"}


def test_a_disabled_reader_has_no_span(cfg, readers, spans):
    cfg.enable_oci_reader = False
    del readers

    read_all(cfg)

    assert not [span for span in spans.get_finished_spans() if span.attributes["reader"] == "oci"]


def test_a_failing_reader_is_an_error_span_and_the_others_still_run(cfg, readers, spans):
    readers["oci"].side_effect = RuntimeError("oci boom")

    found, failed = read_all(cfg)

    assert (found, failed) == ([], 1)
    broken = one(spans, "secret_age.reader", reader="oci")
    assert broken.status.status_code == StatusCode.ERROR
    assert broken.events[0].name == "exception"
    assert "findings" not in broken.attributes
    assert one(spans, "secret_age.reader", reader="k8s").status.status_code == StatusCode.UNSET


def test_main_is_an_internal_root_with_the_report_as_a_client_child(readers, monkeypatch, spans):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    del readers
    with patch("secret_age.main.send_report"):
        assert main() == 0

    root = one(spans, "secret_age.run")
    assert root.kind == SpanKind.INTERNAL
    assert dict(root.attributes) == {"findings": 2, "actionable": 0, "readers_failed": 0}
    assert root.status.status_code == StatusCode.UNSET
    assert one(spans, "secret_age.report").kind == SpanKind.CLIENT
    assert one(spans, "secret_age.report").parent.span_id == root.context.span_id


def test_a_failed_reader_makes_the_run_an_error_though_it_still_exits_zero(readers, monkeypatch, spans):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    readers["k8s"].side_effect = RuntimeError("boom")
    with patch("secret_age.main.send_report"):
        assert main() == 0

    root = one(spans, "secret_age.run")
    assert root.attributes["readers_failed"] == 1
    assert root.status.status_code == StatusCode.ERROR


def test_the_tracer_provider_is_flushed_even_when_the_run_raises(readers, monkeypatch, spans):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    del readers
    tracer_provider = Mock()
    monkeypatch.setattr("secret_age.main.setup_tracing", lambda cfg: tracer_provider)
    with patch("secret_age.main.send_report", side_effect=RuntimeError("discord down")), pytest.raises(RuntimeError):
        main()

    tracer_provider.force_flush.assert_called_once()
    assert one(spans, "secret_age.run").status.status_code == StatusCode.ERROR
