"""Tests for readers.vault: runtime secret ages from the current Vault version."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from secret_age.finding import Layer, Severity
from secret_age.readers.vault import TAG_KEY, TAG_VALUE, _current_version, read_findings

def _secret(name, tags=None):
    tags = {TAG_KEY: TAG_VALUE} if tags is None else tags
    return SimpleNamespace(id=f"ocid1.vaultsecret.{name}", secret_name=name, freeform_tags=tags)


def _version(number, created, stages=()):
    return SimpleNamespace(version_number=number, time_created=created, stages=list(stages))


def _run(cfg, secrets, versions_by_secret):
    """Run read_findings with the OCI client and pagination faked."""
    client = Mock()

    def fake_paginate(call, **kwargs):
        if call is client.list_secrets:
            return SimpleNamespace(data=secrets)
        return SimpleNamespace(data=versions_by_secret[kwargs["secret_id"]])

    with patch("secret_age.readers.vault.build_client", return_value=client), \
         patch("secret_age.readers.vault.oci.pagination.list_call_get_all_results", side_effect=fake_paginate):
        return read_findings(cfg), client


def test_skips_without_tenancy(cfg):
    cfg.oci_tenancy_ocid = ""
    assert not read_findings(cfg)


def test_current_version_prefers_current_stage():
    old = _version(3, datetime(2026, 1, 1, tzinfo=timezone.utc), stages=["PREVIOUS"])
    live = _version(2, datetime(2026, 2, 1, tzinfo=timezone.utc), stages=["CURRENT"])
    assert _current_version([old, live]) is live


def test_current_version_falls_back_to_highest_number():
    a = _version(1, datetime(2026, 1, 1, tzinfo=timezone.utc))
    b = _version(2, datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert _current_version([a, b]) is b
    assert _current_version([]) is None


def test_reports_age_of_current_version(cfg):
    secret = _secret("openweather_api_key")
    created = datetime(2025, 1, 1, tzinfo=timezone.utc)
    findings, client = _run(cfg, [secret], {secret.id: [_version(1, created, ["CURRENT"])]})
    assert len(findings) == 1
    f = findings[0]
    assert f.layer == Layer.VAULT
    assert f.identifier == "vault secret openweather_api_key"
    assert f.last_rotated == created.date()
    assert f.severity == Severity.ROTATE  # well over 180 days
    assert f.rotation_command == ""
    assert "version 1" in f.notes
    # Metadata only: the content API is never touched.
    assert not client.get_secret_bundle.called


def test_ignores_untagged_secrets(cfg):
    other = _secret("not-ours", tags={})
    nothing = SimpleNamespace(id="ocid1.vaultsecret.x", secret_name="no-tags", freeform_tags=None)
    findings, _ = _run(cfg, [other, nothing], {})
    assert not findings


def test_skips_secret_without_versions(cfg):
    secret = _secret("empty")
    findings, _ = _run(cfg, [secret], {secret.id: []})
    assert not findings
