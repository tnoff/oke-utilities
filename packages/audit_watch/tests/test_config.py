"""Tests for configuration."""

import pytest

from audit_watch.config import ConfigError, WatchConfig


def test_defaults(monkeypatch):
    for name in ("WINDOW_MINUTES", "LAG_MINUTES", "KNOWN_WRITE_EVENTS"):
        monkeypatch.delenv(name, raising=False)
    cfg = WatchConfig.from_env()
    assert (cfg.window_minutes, cfg.lag_minutes) == (12, 5)
    assert cfg.known_writes == {"UpdateInternalVnic", "UpdateNetworkLoadBalancer"}


def test_overrides(monkeypatch):
    monkeypatch.setenv("WINDOW_MINUTES", "30")
    monkeypatch.setenv("LAG_MINUTES", "0")
    monkeypatch.setenv("KNOWN_WRITE_EVENTS", " A , B ,,")
    cfg = WatchConfig.from_env()
    assert (cfg.window_minutes, cfg.lag_minutes, cfg.known_writes) == (30, 0, {"A", "B"})


@pytest.mark.parametrize("env", [{"WINDOW_MINUTES": "x"}, {"LAG_MINUTES": "1.5"}, {"WINDOW_MINUTES": "0"}, {"LAG_MINUTES": "-1"}])
def test_rejects_bad_values(monkeypatch, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError):
        WatchConfig.from_env()


def test_no_network_is_excused_by_default(monkeypatch):
    monkeypatch.delenv("OKE_SERVICE_CIDRS", raising=False)
    assert WatchConfig.from_env().oke_service_networks == ()


def test_oke_service_networks_are_parsed(monkeypatch):
    monkeypatch.setenv("OKE_SERVICE_CIDRS", " 10.240.8.0/24 , 192.0.2.7/32 ,,")
    nets = WatchConfig.from_env().oke_service_networks
    assert [str(n) for n in nets] == ["10.240.8.0/24", "192.0.2.7/32"]


@pytest.mark.parametrize("value", ["not-a-network", "10.240.8.0/24,300.1.1.1/8", "10.240.8.5/24"])
def test_rejects_bad_networks(monkeypatch, value):
    monkeypatch.setenv("OKE_SERVICE_CIDRS", value)
    with pytest.raises(ConfigError):
        WatchConfig.from_env()


def test_traces_are_off_by_default_and_enabled_by_env(monkeypatch):
    monkeypatch.delenv("OTLP_TRACES_ENABLED", raising=False)
    assert WatchConfig.from_env().otlp_traces_enabled is False

    monkeypatch.setenv("OTLP_TRACES_ENABLED", "true")

    assert WatchConfig.from_env().otlp_traces_enabled is True


def test_logs_are_off_by_default_and_enabled_by_env(monkeypatch):
    monkeypatch.delenv("OTLP_LOGS_ENABLED", raising=False)
    assert WatchConfig.from_env().otlp_logs_enabled is False

    monkeypatch.setenv("OTLP_LOGS_ENABLED", "true")

    assert WatchConfig.from_env().otlp_logs_enabled is True


def test_metrics_are_never_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("OTLP_METRICS_ENABLED", "true")
    assert WatchConfig.from_env().otlp_metrics_enabled is False
