"""The tracker's gauges: when each secret was last rotated (or will expire) and whether each
reader is working.

Timestamps, not ages, so the value stays correct between runs and the thresholds live in the
alert rules (`time() - secret_last_rotated_timestamp_seconds`). The gauges are observable: they
read a `Snapshot` the refresh loop keeps current, so the SDK re-exports the same values every
export interval (Mimir forgets a series five minutes after its last sample) and a secret that
leaves the snapshot simply stops being reported.
"""

import threading
import time
from datetime import datetime, time as dtime, timezone
from typing import Optional

from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider

from .finding import Finding, Kind, Severity


def _timestamp(f: Finding) -> float:
    """Midnight UTC of the finding's date, as epoch seconds."""
    return datetime.combine(f.last_rotated, dtime.min, tzinfo=timezone.utc).timestamp()


class Snapshot:
    """What the gauges report: each reader's last good findings and whether its last run worked.

    A failing reader keeps its previous findings (its health gauge is what alerts), a
    succeeding one replaces them. Written by the refresh loop, read by the SDK's export thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._findings: dict[str, list[Finding]] = {}
        self._up: dict[str, bool] = {}
        self._last_success: dict[str, float] = {}

    def record_success(self, reader: str, findings: list[Finding], now: Optional[float] = None) -> None:
        with self._lock:
            self._findings[reader] = list(findings)
            self._up[reader] = True
            self._last_success[reader] = time.time() if now is None else now

    def record_failure(self, reader: str) -> None:
        with self._lock:
            self._up[reader] = False

    def findings(self) -> list[Finding]:
        with self._lock:
            return [f for found in self._findings.values() for f in found]

    def health(self) -> tuple[dict[str, bool], dict[str, float]]:
        with self._lock:
            return dict(self._up), dict(self._last_success)


def _labels(f: Finding) -> dict[str, str]:
    return {"source": f.layer.value, "name": f.name or f.identifier, "namespace": f.namespace}


def _secret_observations(snapshot: Snapshot, wanted):
    """One observation per distinct label set from the findings `wanted` selects.

    Two findings can share labels (two OCI auth tokens with one description): the oldest wins,
    the conservative choice for a rotation alert.
    """
    best: dict[tuple, tuple[float, dict[str, str]]] = {}
    for f in snapshot.findings():
        if f.last_rotated is None or not wanted(f):
            continue
        labels = _labels(f)
        key = tuple(sorted(labels.items()))
        value = _timestamp(f)
        if key not in best or value < best[key][0]:
            best[key] = (value, labels)
    return [Observation(value, labels) for value, labels in best.values()]


def create_metrics(meter_provider: Optional[MeterProvider], snapshot: Snapshot) -> bool:
    """Register the gauges against `snapshot`. Returns False, doing nothing, when metrics are disabled."""
    if not meter_provider:
        return False
    meter = meter_provider.get_meter(__name__)

    def rotated(_options: CallbackOptions):
        return _secret_observations(snapshot, lambda f: f.kind == Kind.ROTATION)

    def expires(_options: CallbackOptions):
        return _secret_observations(snapshot, lambda f: f.kind == Kind.EXPIRY)

    def unknown(_options: CallbackOptions):
        seen = {}
        for f in snapshot.findings():
            if f.severity == Severity.UNKNOWN:
                labels = _labels(f)
                seen[tuple(sorted(labels.items()))] = Observation(1, labels)
        return list(seen.values())

    def reader_up(_options: CallbackOptions):
        up, _ = snapshot.health()
        return [Observation(1 if ok else 0, {"reader": name}) for name, ok in up.items()]

    def reader_last_success(_options: CallbackOptions):
        _, last = snapshot.health()
        return [Observation(ts, {"reader": name}) for name, ts in last.items()]

    meter.create_observable_gauge(
        "secret_last_rotated_timestamp_seconds", callbacks=[rotated], unit="s",
        description="When the secret was last rotated (epoch seconds, midnight UTC); age is time() minus this",
    )
    meter.create_observable_gauge(
        "secret_expires_timestamp_seconds", callbacks=[expires], unit="s",
        description="When a provider-enforced expiry (expires-at annotation) lands, epoch seconds",
    )
    meter.create_observable_gauge(
        "secret_rotation_unknown", callbacks=[unknown], unit="1",
        description="1 for a secret whose rotation date is the 'unknown' sentinel, so it has no timestamp series",
    )
    meter.create_observable_gauge(
        "secret_reader_up", callbacks=[reader_up], unit="1",
        description="1 if the reader's last read succeeded, 0 if it failed (its secrets then keep their last good values)",
    )
    meter.create_observable_gauge(
        "secret_reader_last_success_timestamp_seconds", callbacks=[reader_last_success], unit="s",
        description="When the reader last read successfully, epoch seconds",
    )
    return True
