"""The tracker's gauges: when each secret was last rotated (or will expire).

Whether a reader is working is not a gauge: its `secret_age.reader` span ends in error when it fails.

Timestamps, not ages, so the value stays correct between runs and the thresholds live in the
alert rules (`time() - secret_last_rotated_timestamp_seconds`). The gauges are observable: they
read a `Snapshot` the refresh loop keeps current, so the SDK re-exports the same values every
export interval (Mimir forgets a series five minutes after its last sample) and a secret that
leaves the snapshot simply stops being reported.
"""

import threading
from datetime import datetime, time as dtime, timezone
from typing import Optional

from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider

from .finding import Finding, Kind, Severity


def _timestamp(f: Finding) -> float:
    """Midnight UTC of the finding's date, as epoch seconds."""
    return datetime.combine(f.last_rotated, dtime.min, tzinfo=timezone.utc).timestamp()


class Snapshot:
    """What the gauges report: each reader's last good findings.

    A succeeding reader replaces its findings; a failing one is never recorded, so it keeps the
    previous ones (its error span is what alerts). Written by the refresh loop, read by the SDK's
    export thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._findings: dict[str, list[Finding]] = {}

    def record_success(self, reader: str, findings: list[Finding]) -> None:
        with self._lock:
            self._findings[reader] = list(findings)

    def findings(self) -> list[Finding]:
        with self._lock:
            return [f for found in self._findings.values() for f in found]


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
    return True
