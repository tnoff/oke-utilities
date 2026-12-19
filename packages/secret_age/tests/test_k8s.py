"""Tests for readers.k8s — enumerates k8s Secrets, prefers annotation."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import Mock, patch

from secret_age.finding import Kind, Severity
from secret_age.readers.k8s import (
    read_findings, _grade, _to_date, ANNOTATION_KEY, EXPIRES_ANNOTATION,
    SENTINEL, _SKIP_SECRET_TYPES, ESO_MANAGED_LABEL, SKIP_ANNOTATION,
)


def _secret(name, namespace, type_="Opaque", annotations=None, created=None, labels=None):
    meta = Mock()
    meta.labels = labels or {}
    meta.name = name
    meta.namespace = namespace
    meta.annotations = annotations or {}
    meta.creation_timestamp = created or datetime(2026, 1, 1, tzinfo=timezone.utc)
    s = Mock()
    s.metadata = meta
    s.type = type_
    return s


def _api_with(secrets):
    api = Mock()
    api.list_secret_for_all_namespaces.return_value = SimpleNamespace(items=secrets)
    return api


def test_grade_thresholds(cfg):
    assert _grade(89, cfg) == Severity.OK
    assert _grade(90, cfg) == Severity.WARN
    assert _grade(181, cfg) == Severity.ROTATE


def test_to_date_handles_str_iso():
    assert _to_date("2026-04-12T00:00:00Z").year == 2026
    assert _to_date(datetime(2026, 1, 1)).year == 2026


def test_read_findings_skips_system_secret_types(cfg):
    secrets = [
        _secret("sa-token", "default", type_="kubernetes.io/service-account-token"),
        _secret("helm-rel", "default", type_="helm.sh/release.v1"),
        _secret("bootstrap", "kube-system", type_="bootstrap.kubernetes.io/token"),
    ]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert findings == []


def test_read_findings_skips_eso_managed_secrets(cfg):
    # An adopted Secret keeps its frozen last-rotated annotation; the Vault reader ages it.
    secrets = [
        _secret("rpst-exchange-creds", "monitoring",
                annotations={ANNOTATION_KEY: "2025-01-01"},
                labels={ESO_MANAGED_LABEL: "true"}),
        _secret("kept", "monitoring", annotations={ANNOTATION_KEY: "2025-01-01"},
                labels={ESO_MANAGED_LABEL: "false"}),
    ]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert [f.identifier for f in findings] == ["kept (monitoring/)"]


SKIP_LABELS = (
    ("controller.cert-manager.io/fao", "true"),
    ("app.kubernetes.io/managed-by", "cert-manager"),
    ("app.kubernetes.io/managed-by", "flux-operator"),
)


def test_read_findings_skips_secrets_matching_skip_labels(cfg):
    secrets = [
        _secret("website-cert", "eastbay", type_="kubernetes.io/tls",
                labels={"controller.cert-manager.io/fao": "true"}),
        _secret("letsencrypt-prod", "cert-manager",
                labels={"app.kubernetes.io/managed-by": "cert-manager"}),
        _secret("flux-operator-entitlement", "flux-system",
                labels={"app.kubernetes.io/managed-by": "flux-operator"}),
        _secret("other-managed", "ns", labels={"app.kubernetes.io/managed-by": "terraform"}),
        _secret("fao-false", "ns", labels={"controller.cert-manager.io/fao": "false"}),
    ]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(replace(cfg, skip_labels=SKIP_LABELS))
    assert [f.identifier for f in findings] == ["other-managed (ns/)", "fao-false (ns/)"]


def test_read_findings_skips_nothing_by_label_without_config(cfg):
    secrets = [_secret("website-cert", "eastbay", labels={"controller.cert-manager.io/fao": "true"})]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert [f.identifier for f in findings] == ["website-cert (eastbay/)"]


def test_read_findings_skips_secrets_with_skip_annotation(cfg):
    secrets = [
        _secret("webhook-cert", "ingress-nginx", annotations={SKIP_ANNOTATION: "true"}),
        _secret("not-skipped", "ns", annotations={SKIP_ANNOTATION: "false"}),
    ]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert [f.identifier for f in findings] == ["not-skipped (ns/)"]


def test_read_findings_skipped_secret_still_reports_expiry(cfg):
    soon = (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()
    secrets = [_secret("tok", "ns", annotations={EXPIRES_ANNOTATION: soon, SKIP_ANNOTATION: "true"},
                       labels={"controller.cert-manager.io/fao": "true"})]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(replace(cfg, skip_labels=SKIP_LABELS))
    assert [f.identifier for f in findings] == ["tok (ns/) [expiry]"]


def test_read_findings_eso_managed_secret_still_reports_expiry(cfg):
    soon = (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()
    secrets = [_secret("tok", "ns", annotations={EXPIRES_ANNOTATION: soon},
                       labels={ESO_MANAGED_LABEL: "true"})]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert len(findings) == 1
    assert "[expiry]" in findings[0].identifier


def test_read_findings_unknown_sentinel_surfaces(cfg):
    secrets = [_secret("flux-system-https", "flux-system", annotations={ANNOTATION_KEY: SENTINEL})]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert len(findings) == 1
    assert findings[0].severity == Severity.UNKNOWN
    assert findings[0].age_days is None


def test_read_findings_annotation_overrides_creation_timestamp(cfg):
    # creation_timestamp is "young" but annotation says "old"
    secrets = [_secret(
        "discord-os-credentials", "discord",
        annotations={ANNOTATION_KEY: "2025-01-01"},
        created=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert len(findings) == 1
    assert findings[0].age_days > 180  # old per annotation
    assert findings[0].severity == Severity.ROTATE


def test_read_findings_falls_back_to_creation_when_no_annotation(cfg):
    secrets = [_secret(
        "discord-metadata", "discord",
        annotations=None,
        created=datetime(2026, 5, 1, tzinfo=timezone.utc),
    )]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert len(findings) == 1
    assert "creationTimestamp" in findings[0].notes


def test_read_findings_malformed_annotation_skipped(cfg):
    secrets = [_secret(
        "bad-anno", "default",
        annotations={ANNOTATION_KEY: "not-a-date"},
    )]
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        findings = read_findings(cfg)
    assert findings == []


def test_to_date_fallback_on_unknown_type():
    # Intentionally pass something neither datetime nor str → today
    assert _to_date(12345) is not None


def _run(cfg, secrets):
    with patch("secret_age.readers.k8s.load_k8s_config"), \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=_api_with(secrets)):
        return read_findings(cfg)


def _expiry_findings(findings):
    return [f for f in findings if f.identifier.endswith("[expiry]")]


def test_expiry_annotation_warns_within_window(cfg):
    # Fresh rotation (OK) but expiry 30 days out → a separate WARN expiry finding.
    today = datetime.now(timezone.utc).date()
    soon = (today + timedelta(days=30)).isoformat()
    secrets = [_secret(
        "flux-system-https", "flux-system",
        annotations={ANNOTATION_KEY: today.isoformat(), EXPIRES_ANNOTATION: soon},
    )]
    exp = _expiry_findings(_run(cfg, secrets))
    assert len(exp) == 1
    assert exp[0].severity == Severity.WARN
    # reader computes "today" after the test, so 29 or 30 days remain.
    assert exp[0].age_days in (29, 30)
    assert "expiry" in exp[0].notes.lower()


def test_expiry_annotation_rotate_when_past(cfg):
    today = datetime.now(timezone.utc).date()
    past = (today - timedelta(days=5)).isoformat()
    secrets = [_secret(
        "flux-system-https", "flux-system",
        annotations={ANNOTATION_KEY: today.isoformat(), EXPIRES_ANNOTATION: past},
    )]
    exp = _expiry_findings(_run(cfg, secrets))
    assert len(exp) == 1
    assert exp[0].severity == Severity.ROTATE
    assert exp[0].age_days <= 0


def test_expiry_annotation_far_out_is_ok_but_still_reported(cfg):
    # Expiry well beyond the warn window → an OK expiry finding, so the metric exists for it too.
    today = datetime.now(timezone.utc).date()
    far = (today + timedelta(days=365)).isoformat()
    secrets = [_secret(
        "flux-system-https", "flux-system",
        annotations={ANNOTATION_KEY: today.isoformat(), EXPIRES_ANNOTATION: far},
    )]
    findings = _run(cfg, secrets)
    (exp,) = _expiry_findings(findings)
    assert exp.severity == Severity.OK
    assert exp.kind == Kind.EXPIRY
    assert (exp.name, exp.namespace) == ("flux-system-https", "flux-system")
    assert len(findings) == 2  # the rotation-age finding as well


def test_findings_carry_name_and_namespace_for_metric_labels(cfg):
    today = datetime.now(timezone.utc).date()
    secrets = [
        _secret("annotated", "apps", annotations={ANNOTATION_KEY: today.isoformat()}),
        _secret("seeded", "apps", annotations={ANNOTATION_KEY: "unknown"}),
    ]
    by_name = {f.name: f for f in _run(cfg, secrets)}
    assert by_name["annotated"].namespace == "apps"
    assert by_name["annotated"].kind == Kind.ROTATION
    assert by_name["seeded"].severity == Severity.UNKNOWN
    assert by_name["seeded"].namespace == "apps"


def test_expiry_annotation_sentinel_and_malformed_ignored(cfg):
    today = datetime.now(timezone.utc).date()
    secrets = [
        _secret("a", "ns", annotations={ANNOTATION_KEY: today.isoformat(), EXPIRES_ANNOTATION: SENTINEL}),
        _secret("b", "ns", annotations={ANNOTATION_KEY: today.isoformat(), EXPIRES_ANNOTATION: "not-a-date"}),
    ]
    assert _expiry_findings(_run(cfg, secrets)) == []


def test_read_findings_loads_k8s_config(cfg):
    # The incluster/kubeconfig-fallback behavior itself is oke_scanner_core's
    # own responsibility and coverage; this only checks read_findings wires it in.
    secrets = []
    api = _api_with(secrets)
    with patch("secret_age.readers.k8s.load_k8s_config") as load_config, \
         patch("secret_age.readers.k8s.client.CoreV1Api", return_value=api):
        findings = read_findings(cfg)
    load_config.assert_called_once()
    assert findings == []
