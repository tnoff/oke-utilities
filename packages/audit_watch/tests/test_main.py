"""Tests for the audit pass."""

import ipaddress
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import oci
import pytest

from audit_watch import main as m
from audit_watch.config import WatchConfig

from conftest import NOW, TENANCY, FakeAudit, FakeIdentity, Failing, event


def run(cfg, by_compartment, comps=("c1",), control_plane=frozenset()):
    """Run one pass over fake clients and return (exit code, audit fake)."""
    audit = FakeAudit(by_compartment)
    return m.run(cfg, audit, FakeIdentity(comps), TENANCY, now=NOW, control_plane=control_plane), audit


def test_span_ends_after_the_lag_and_covers_the_window(cfg):
    _, audit = run(cfg, {})
    assert {c[0] for c in audit.calls} == {TENANCY, "c1"}
    _, start, end = audit.calls[0]
    assert end == NOW - timedelta(minutes=5)
    assert start == end - timedelta(minutes=12)


def test_ordinary_traffic_is_logged_unflagged(cfg, caplog):
    events = [event("SummarizeMetricsData")] * 3 + [event("GetVnic")]
    with caplog.at_level(logging.INFO):
        assert run(cfg, {"c1": events})[0] == 0
    assert "seen event=SummarizeMetricsData status=200 count=3" in caplog.text
    assert "flagged=0" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_non_resource_principals_are_ignored(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("DeleteBucket", auth_type="user"), event("GetVnic", auth_type="instance")]})
    assert "resource_events=0" in caplog.text


def test_denied_call_warns_with_source_ip(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("ListInstances", status="404", ip="98.1.2.3")]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == ["audit-watch DENIED event=ListInstances status=404 count=1 ips=98.1.2.3 type=com.oraclecloud.x method=unknown"]
    assert "flagged=1" in caplog.text


def test_unexpected_write_warns_and_known_write_does_not(cfg, caplog):
    events = [event("DeleteBucket"), event("UpdateNetworkLoadBalancer", status="202")]
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": events})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "UNEXPECTED_WRITE event=DeleteBucket" in warnings[0]


def test_control_plane_writes_are_quiet_but_the_same_write_elsewhere_warns(cfg, caplog):
    events = [event("AttachVolume", ip="10.0.0.10"), event("AttachVolume", ip="10.0.119.14")]
    with caplog.at_level(logging.INFO):
        assert run(cfg, {"c1": events}, control_plane=frozenset({"10.0.0.10"}))[0] == 0
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == ["audit-watch UNEXPECTED_WRITE event=AttachVolume status=200 count=1 ips=10.0.119.14 type=com.oraclecloud.x method=unknown"]
    assert "seen event=AttachVolume status=200 count=1 ips=10.0.0.10" in caplog.text
    assert "flagged=1" in caplog.text


def test_control_plane_refusal_still_warns(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("AttachVolume", status="404", ip="10.0.0.10")]}, control_plane=frozenset({"10.0.0.10"}))
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == ["audit-watch DENIED event=AttachVolume status=404 count=1 ips=10.0.0.10 type=com.oraclecloud.x method=unknown"]


def test_without_the_addresses_nothing_is_exempt(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("AttachVolume", ip="10.0.0.10")]})
    assert "UNEXPECTED_WRITE event=AttachVolume" in caplog.text


def test_ips_are_collected_per_group(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("GetVnic", ip="10.0.0.2"), event("GetVnic", ip="10.0.0.1")]})
    assert "ips=10.0.0.1,10.0.0.2" in caplog.text


def test_credentials_never_reach_the_log(cfg, caplog):
    with caplog.at_level(logging.DEBUG):
        run(cfg, {"c1": [event("CreateBucket", credentials="SECRET-TOKEN-VALUE")]})
    assert "SECRET-TOKEN-VALUE" not in caplog.text


def test_missing_fields_are_tolerated(cfg, caplog):
    bare = SimpleNamespace(
        event_type=None,
        data=SimpleNamespace(event_name=None, identity=SimpleNamespace(auth_type="resource"), response=None),
    )
    with caplog.at_level(logging.INFO):
        assert run(cfg, {"c1": [bare]})[0] == 0
    assert "event=unknown status=unknown" in caplog.text


def test_audit_failure_fails_the_run(cfg, caplog):
    audit = Failing(oci.exceptions.ServiceError(403, "NotAuthorized", {}, "boom"))
    assert m.run(cfg, audit, FakeIdentity([]), TENANCY, now=NOW) == 1
    assert "Cannot list audit events" in caplog.text


def test_compartment_listing_failure_fails_the_run(cfg, caplog):
    identity = Failing(oci.exceptions.ServiceError(404, "NotAuthorizedOrNotFound", {}, "no"))
    assert m.run(cfg, FakeAudit({}), identity, TENANCY, now=NOW) == 1
    assert "Cannot list compartments" in caplog.text


# ---- main -----------------------------------------------------------------------------

def test_main_bad_config(monkeypatch, caplog):
    monkeypatch.setenv("WINDOW_MINUTES", "nope")
    assert m.main([]) == 1
    assert "Bad configuration" in caplog.text


def test_main_signer_failure(monkeypatch, caplog):
    monkeypatch.delenv("WINDOW_MINUTES", raising=False)
    with mock.patch.object(m.oci.auth.signers, "get_resource_principals_signer", side_effect=OSError("no rpst")):
        assert m.main([]) == 1
    assert "resource principal signer" in caplog.text


def test_main_builds_clients_from_the_signer(monkeypatch, caplog):
    monkeypatch.delenv("WINDOW_MINUTES", raising=False)
    signer = SimpleNamespace(region="us-sanjose-1", tenancy_id=TENANCY)
    with mock.patch.object(m.oci.auth.signers, "get_resource_principals_signer", return_value=signer), \
            mock.patch.object(m.oci.audit, "AuditClient") as audit, \
            mock.patch.object(m.oci.identity, "IdentityClient") as identity, \
            mock.patch.object(m, "api_server_ips", return_value=frozenset({"10.0.0.11", "10.0.0.10"})), \
            mock.patch.object(m, "run", return_value=0) as run_, \
            caplog.at_level(logging.INFO):
        assert m.main([]) == 0
    assert run_.call_args.kwargs == {"control_plane": frozenset({"10.0.0.10", "10.0.0.11"})}
    assert "control plane ips=10.0.0.10,10.0.0.11" in caplog.text
    audit.assert_called_once_with({"region": "us-sanjose-1"}, signer=signer)
    identity.assert_called_once_with({"region": "us-sanjose-1"}, signer=signer)
    assert run_.call_args.args[0] == WatchConfig() and run_.call_args.args[3] == TENANCY


def test_main_carries_on_without_the_api_server_addresses(monkeypatch, caplog):
    monkeypatch.delenv("WINDOW_MINUTES", raising=False)
    signer = SimpleNamespace(region="us-sanjose-1", tenancy_id=TENANCY)
    with mock.patch.object(m.oci.auth.signers, "get_resource_principals_signer", return_value=signer), \
            mock.patch.object(m.oci.audit, "AuditClient"), mock.patch.object(m.oci.identity, "IdentityClient"), \
            mock.patch.object(m, "api_server_ips", side_effect=m.ControlPlaneError("HTTP 403")), \
            mock.patch.object(m, "run", return_value=0) as run_:
        assert m.main([]) == 0
    assert run_.call_args.kwargs == {"control_plane": frozenset()}
    assert "Cannot read the API server addresses (HTTP 403); control plane writes will be flagged" in caplog.text


def test_flagged_group_logs_what_made_the_call(cfg, caplog):
    unnamed = event(None, ip="172.24.71.11", event_type="ServiceApi", source="BlockVolumeApi", user_agent="OKE CSI/1.2", action="POST", path="/20160918/volumeAttachments", resource_name="pvc-1")
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [unnamed]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        "audit-watch UNEXPECTED_WRITE event=unknown status=200 count=1 ips=172.24.71.11 type=ServiceApi method=POST",
        "audit-watch detail event=unknown ips=172.24.71.11 source=BlockVolumeApi agent=OKE_CSI/1.2 request=POST_/20160918/volumeAttachments resource=pvc-1",
    ]


def test_detail_lines_are_not_alert_matches(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("DeleteBucket", user_agent="curl")]})
    detail = [r.getMessage() for r in caplog.records if " detail " in r.getMessage()]
    assert detail and not any(line.startswith(("audit-watch DENIED", "audit-watch UNEXPECTED_WRITE")) for line in detail)


def test_detail_samples_are_capped_and_ordinary_traffic_has_none(cfg, caplog):
    flagged = [event("DeleteBucket", user_agent=f"agent-{i}") for i in range(m.DETAIL_SAMPLES + 4)]
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": flagged + [event("GetVnic", user_agent="reader")]})
    assert caplog.text.count("audit-watch detail") == m.DETAIL_SAMPLES
    assert "reader" not in caplog.text


def test_request_headers_parameters_and_credentials_never_reach_the_log(cfg, caplog):
    with caplog.at_level(logging.DEBUG):
        run(cfg, {"c1": [event("DeleteBucket", user_agent="curl", action="DELETE", path="/b/x")]})
    assert "SECRET-HEADER" not in caplog.text and "SECRET-PARAM" not in caplog.text and "SECRET-TOKEN-VALUE" not in caplog.text


def test_an_unnamed_get_from_a_service_is_not_flagged(cfg, caplog):
    attachability = event(None, ip="172.24.64.243", event_type="ServiceApi", source="BlockVolumes", action="GET", path="/v1/volumeAttachability/ocid1.volume.x")
    with caplog.at_level(logging.INFO):
        code, _ = run(cfg, {"c1": [attachability]})
    assert code == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "seen event=unknown status=200 count=1 ips=172.24.64.243 method=GET" in caplog.text
    assert "flagged=0" in caplog.text


def test_an_unnamed_post_next_to_an_unnamed_get_is_still_flagged(cfg, caplog):
    same = {"ip": "172.24.64.243", "event_type": "ServiceApi", "source": "BlockVolumes"}
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event(None, action="GET", path="/v1/a", **same), event(None, action="POST", path="/v1/b", **same)]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings[0] == "audit-watch UNEXPECTED_WRITE event=unknown status=200 count=1 ips=172.24.64.243 type=ServiceApi method=POST"
    assert len(warnings) == 2 and "request=POST_/v1/b" in warnings[1]
    assert "seen event=unknown status=200 count=1 ips=172.24.64.243 method=GET" in caplog.text


def test_a_denied_unnamed_get_still_warns(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event(None, status="404", ip="172.24.64.243", event_type="ServiceApi", action="GET", path="/v1/a")]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings[0] == "audit-watch DENIED event=unknown status=404 count=1 ips=172.24.64.243 type=ServiceApi method=GET"


def test_an_unnamed_prelaunch_check_is_not_flagged(cfg, caplog):
    # Block Volumes asks whether an instance can launch with its volumes using a POST, and logs it without a name.
    prelaunch = event(None, ip="172.24.65.226", event_type="ServiceApi", source="BlockVolumes", action="POST", path="/v1/preLaunchAttachability")
    with caplog.at_level(logging.INFO):
        code, _ = run(cfg, {"c1": [prelaunch]})
    assert code == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "seen event=unknown status=200 count=1 ips=172.24.65.226 method=POST check=yes" in caplog.text
    assert "flagged=0" in caplog.text


def test_an_unnamed_post_next_to_a_prelaunch_check_is_still_flagged(cfg, caplog):
    same = {"ip": "172.24.65.226", "event_type": "ServiceApi", "source": "BlockVolumes", "action": "POST"}
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event(None, path="/v1/preLaunchAttachability", **same), event(None, path="/v1/volumes", **same)]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings[0] == "audit-watch UNEXPECTED_WRITE event=unknown status=200 count=1 ips=172.24.65.226 type=ServiceApi method=POST"
    assert len(warnings) == 2 and "request=POST_/v1/volumes" in warnings[1]
    assert "seen event=unknown status=200 count=1 ips=172.24.65.226 method=POST check=yes" in caplog.text


def test_a_denied_unnamed_prelaunch_check_still_warns(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event(None, status="404", ip="172.24.65.226", event_type="ServiceApi", action="POST", path="/v1/preLaunchAttachability")]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings[0] == "audit-watch DENIED event=unknown status=404 count=1 ips=172.24.65.226 type=ServiceApi method=POST"


@pytest.fixture
def oke_cfg():
    """A config that knows the OKE service's network."""
    return WatchConfig(oke_service_networks=(ipaddress.ip_network("10.240.8.0/24"),))


def test_the_oke_service_replacing_a_node_is_not_flagged(oke_cfg, caplog):
    # The first LaunchInstance attempt is answered 404 and retried a second later; the old instance is terminated.
    events = [
        event("LaunchInstance", status="404", ip="10.240.8.76", action="POST", path="/20160918/instances"),
        event("TerminateInstance", status="204", ip="10.240.8.37", action="DELETE", path="/20160918/instances/x"),
    ]
    with caplog.at_level(logging.INFO):
        code, _ = run(oke_cfg, {"c1": events})
    assert code == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "seen event=LaunchInstance status=404 count=1 ips=10.240.8.76 method=POST oke_service=yes" in caplog.text
    assert "seen event=TerminateInstance status=204 count=1 ips=10.240.8.37 method=DELETE oke_service=yes" in caplog.text
    assert "flagged=0" in caplog.text


def test_the_same_calls_from_a_pod_are_still_flagged(oke_cfg, caplog):
    events = [
        event("LaunchInstance", status="404", ip="10.0.119.14", action="POST"),
        event("TerminateInstance", status="204", ip="10.0.119.14", action="DELETE"),
    ]
    with caplog.at_level(logging.INFO):
        run(oke_cfg, {"c1": events})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "detail" not in r.getMessage()]
    assert warnings == [
        "audit-watch DENIED+UNEXPECTED_WRITE event=LaunchInstance status=404 count=1 ips=10.0.119.14 type=com.oraclecloud.x method=POST",
        "audit-watch UNEXPECTED_WRITE event=TerminateInstance status=204 count=1 ips=10.0.119.14 type=com.oraclecloud.x method=DELETE",
    ]
    assert "flagged=2" in caplog.text


def test_another_write_from_the_oke_service_network_is_still_flagged(oke_cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(oke_cfg, {"c1": [event("DeleteBucket", ip="10.240.8.76", action="DELETE")]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "detail" not in r.getMessage()]
    assert warnings == ["audit-watch UNEXPECTED_WRITE event=DeleteBucket status=200 count=1 ips=10.240.8.76 type=com.oraclecloud.x method=DELETE"]


def test_a_launch_from_the_oke_network_and_one_from_elsewhere_are_separate_groups(oke_cfg, caplog):
    same = {"event_type": "com.oraclecloud.x", "action": "POST"}
    with caplog.at_level(logging.INFO):
        run(oke_cfg, {"c1": [event("LaunchInstance", ip="10.240.8.76", **same), event("LaunchInstance", ip="10.0.119.14", **same)]})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "detail" not in r.getMessage()]
    assert warnings == ["audit-watch UNEXPECTED_WRITE event=LaunchInstance status=200 count=1 ips=10.0.119.14 type=com.oraclecloud.x method=POST"]
    assert "seen event=LaunchInstance status=200 count=1 ips=10.240.8.76 method=POST oke_service=yes" in caplog.text


def test_without_a_configured_network_nothing_is_excused(cfg, caplog):
    with caplog.at_level(logging.INFO):
        run(cfg, {"c1": [event("LaunchInstance", ip="10.240.8.76", action="POST")]})
    assert "audit-watch UNEXPECTED_WRITE event=LaunchInstance" in caplog.text


def test_main_sets_up_otlp_logs_and_flushes_them(monkeypatch):
    monkeypatch.delenv("WINDOW_MINUTES", raising=False)
    logger_provider = mock.Mock()
    with mock.patch.object(m, "setup_telemetry", return_value=(None, logger_provider)) as setup, \
            mock.patch.object(m, "watch", return_value=0):
        assert m.main([]) == 0
    assert setup.call_args.args[0].otlp_metrics_enabled is False
    logger_provider.force_flush.assert_called_once()
    logger_provider.shutdown.assert_called_once()
