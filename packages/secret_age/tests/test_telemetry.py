"""The gauges (documented in telemetry.yaml) and the refresh loop that feeds them."""

import threading
from datetime import date, datetime, timezone
from unittest.mock import patch

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from secret_age.finding import Finding, Kind, Layer, Severity
from secret_age.main import main, run_forever
from secret_age.telemetry import Snapshot, create_metrics


def finding(name="tok", namespace="apps", layer=Layer.K8S_SECRET, last=date(2026, 1, 1),
            severity=Severity.OK, kind=Kind.ROTATION):
    return Finding(layer=layer, identifier=f"{name} ({namespace}/)", last_rotated=last,
                   age_days=None if last is None else 10, severity=severity,
                   rotation_command="", name=name, namespace=namespace, kind=kind)


def collect(snapshot):
    """{metric name: [(attributes, value)]} as the SDK would export them now."""
    reader = InMemoryMetricReader()
    assert create_metrics(MeterProvider(metric_readers=[reader]), snapshot)
    data = reader.get_metrics_data()
    out = {}
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                out[metric.name] = [(dict(p.attributes), p.value) for p in metric.data.data_points]
    return out


def ts(day):
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()


def test_no_meter_provider_means_no_gauges():
    assert create_metrics(None, Snapshot()) is False


def test_rotation_expiry_and_unknown_are_separate_series():
    snap = Snapshot()
    snap.record_success("k8s", [
        finding("rotated", last=date(2026, 1, 1)),
        finding("expiring", last=date(2027, 2, 3), kind=Kind.EXPIRY),
        finding("seed", last=None, severity=Severity.UNKNOWN),
    ])
    got = collect(snap)
    assert got["secret_last_rotated_timestamp_seconds"] == [
        ({"source": "k8s-secret", "name": "rotated", "namespace": "apps"}, ts(date(2026, 1, 1)))]
    assert got["secret_expires_timestamp_seconds"] == [
        ({"source": "k8s-secret", "name": "expiring", "namespace": "apps"}, ts(date(2027, 2, 3)))]
    assert got["secret_rotation_unknown"] == [
        ({"source": "k8s-secret", "name": "seed", "namespace": "apps"}, 1)]


def test_a_finding_without_a_name_is_labelled_by_its_identifier():
    snap = Snapshot()
    snap.record_success("oci", [Finding(layer=Layer.OCI_IAM, identifier="api_key ab:cd (user x)",
                                        last_rotated=date(2026, 1, 1), age_days=1, severity=Severity.OK,
                                        rotation_command="")])
    ((labels, _),) = collect(snap)["secret_last_rotated_timestamp_seconds"]
    assert labels == {"source": "oci-iam", "name": "api_key ab:cd (user x)", "namespace": ""}


def test_two_findings_with_the_same_labels_report_the_oldest():
    snap = Snapshot()
    snap.record_success("oci", [finding("dup", last=date(2026, 3, 1)), finding("dup", last=date(2026, 1, 1))])
    ((_, value),) = collect(snap)["secret_last_rotated_timestamp_seconds"]
    assert value == ts(date(2026, 1, 1))


def test_reader_health_gauges_and_a_failed_reader_keeps_its_last_findings():
    snap = Snapshot()
    snap.record_success("k8s", [finding("kept")], now=1000.0)
    snap.record_success("vault", [], now=1000.0)
    snap.record_failure("k8s")

    got = collect(snap)

    assert sorted(got["secret_reader_up"], key=lambda o: o[0]["reader"]) == [({"reader": "k8s"}, 0), ({"reader": "vault"}, 1)]
    assert sorted(got["secret_reader_last_success_timestamp_seconds"], key=lambda o: o[0]["reader"]) == [
        ({"reader": "k8s"}, 1000.0), ({"reader": "vault"}, 1000.0)]
    assert [labels["name"] for labels, _ in got["secret_last_rotated_timestamp_seconds"]] == ["kept"]


def test_a_secret_gone_from_a_successful_read_stops_being_reported():
    snap = Snapshot()
    snap.record_success("k8s", [finding("a"), finding("b")])
    snap.record_success("k8s", [finding("a")])
    names = [labels["name"] for labels, _ in collect(snap)["secret_last_rotated_timestamp_seconds"]]
    assert names == ["a"]


def test_the_real_gauges_for_the_contract(otel_meter_provider):
    """Drives every gauge through the real create_metrics so the otel-contract plugin sees them."""
    snap = Snapshot()
    snap.record_success("k8s", [
        finding("rotated"), finding("expiring", kind=Kind.EXPIRY),
        finding("seed", last=None, severity=Severity.UNKNOWN),
    ])
    snap.record_failure("oci")
    create_metrics(otel_meter_provider, snap)
    otel_meter_provider.force_flush()


def test_run_forever_refreshes_until_stopped_and_survives_a_failed_cycle(cfg):
    cfg.refresh_seconds = 5
    stop = threading.Event()
    calls = []

    def cycle(*_args, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        stop.set()

    with patch("secret_age.main.run_cycle", side_effect=cycle), patch.object(stop, "wait") as wait:
        run_forever(cfg, Snapshot(), stop)

    assert len(calls) == 2
    wait.assert_called_with(5)


def test_main_with_a_refresh_interval_loops_and_never_posts_the_report(monkeypatch):
    monkeypatch.setenv("SECRET_AGE_REFRESH_SECONDS", "3600")
    with patch("secret_age.main.run_forever") as loop, patch("secret_age.main.signal.signal") as sig, \
         patch("secret_age.main.send_report") as send:
        assert main() == 0
    loop.assert_called_once()
    assert sig.call_count == 2
    send.assert_not_called()


def test_the_stop_signal_sets_the_event(monkeypatch):
    monkeypatch.setenv("SECRET_AGE_REFRESH_SECONDS", "3600")
    handlers = {}
    with patch("secret_age.main.run_forever") as loop, \
         patch("secret_age.main.signal.signal", side_effect=lambda sig, fn: handlers.setdefault(sig, fn)):
        main()
    stop = loop.call_args.args[2]
    assert not stop.is_set()
    next(iter(handlers.values()))(15, None)
    assert stop.is_set()


def test_discord_report_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("ENABLE_DISCORD_REPORT", "false")
    with patch("secret_age.main.oci_reader.read_findings", return_value=[]), \
         patch("secret_age.main.k8s_reader.read_findings", return_value=[]), \
         patch("secret_age.main.layer1_reader.read_findings", return_value=[]), \
         patch("secret_age.main.send_report") as send:
        assert main() == 0
    send.assert_not_called()
