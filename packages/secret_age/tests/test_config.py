"""Test SecretAgeConfig env-var loading."""

import os

import pytest

from secret_age.config import SecretAgeConfig, parse_label_selectors


def test_defaults_when_env_empty(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("SECRET_AGE_", "K8S_", "LAYER1_", "OCI_TENANCY_", "ENABLE_", "DISCORD_")):
            monkeypatch.delenv(k, raising=False)
    cfg = SecretAgeConfig.from_env()
    assert cfg.warn_days == 90
    assert cfg.rotate_days == 180
    assert cfg.layer1_configmap_name == "layer-1-rotation-ledger"
    assert cfg.enable_oci_reader is True
    assert cfg.skip_labels == ()


def test_thresholds_override(monkeypatch):
    monkeypatch.setenv("SECRET_AGE_WARN_DAYS", "30")
    monkeypatch.setenv("SECRET_AGE_ROTATE_DAYS", "60")
    cfg = SecretAgeConfig.from_env()
    assert cfg.warn_days == 30
    assert cfg.rotate_days == 60


def test_reader_toggle_off(monkeypatch):
    monkeypatch.setenv("ENABLE_OCI_READER", "false")
    cfg = SecretAgeConfig.from_env()
    assert cfg.enable_oci_reader is False
    assert cfg.enable_k8s_reader is True


def test_skip_labels_from_env(monkeypatch):
    monkeypatch.setenv("K8S_SKIP_LABELS", "a/b=true, app.kubernetes.io/managed-by=cert-manager ,,")
    cfg = SecretAgeConfig.from_env()
    assert cfg.skip_labels == (("a/b", "true"), ("app.kubernetes.io/managed-by", "cert-manager"))


def test_parse_label_selectors_empty_and_empty_value():
    assert parse_label_selectors("") == ()
    assert parse_label_selectors("k=") == (("k", ""),)


@pytest.mark.parametrize("raw", ["novalue", "=v", "k=v,bad"])
def test_parse_label_selectors_rejects_malformed(raw):
    with pytest.raises(ValueError):
        parse_label_selectors(raw)


def test_traces_are_off_by_default_and_enabled_by_env(monkeypatch):
    monkeypatch.delenv("OTLP_TRACES_ENABLED", raising=False)
    assert SecretAgeConfig.from_env().otlp_traces_enabled is False

    monkeypatch.setenv("OTLP_TRACES_ENABLED", "true")

    assert SecretAgeConfig.from_env().otlp_traces_enabled is True


def test_metrics_refresh_and_discord_report_settings(monkeypatch):
    for k in ("OTLP_METRICS_ENABLED", "SECRET_AGE_REFRESH_SECONDS", "ENABLE_DISCORD_REPORT"):
        monkeypatch.delenv(k, raising=False)
    cfg = SecretAgeConfig.from_env()
    assert (cfg.otlp_metrics_enabled, cfg.refresh_seconds, cfg.enable_discord_report) == (False, 0, True)
    assert cfg.otlp_logs_enabled is False

    monkeypatch.setenv("OTLP_METRICS_ENABLED", "true")
    monkeypatch.setenv("SECRET_AGE_REFRESH_SECONDS", "3600")
    monkeypatch.setenv("ENABLE_DISCORD_REPORT", "false")
    cfg = SecretAgeConfig.from_env()
    assert (cfg.otlp_metrics_enabled, cfg.refresh_seconds, cfg.enable_discord_report) == (True, 3600, False)
