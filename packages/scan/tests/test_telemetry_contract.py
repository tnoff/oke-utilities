"""Drives the scanner's real gauges so the otel-contract plugin sees them (telemetry.yaml).

test_main.py replaces the instruments with mocks; this goes through the real ones.
"""

from oke_scanner_core.image import Image
from scan.main import send_scan_metrics
from scan.scanner import CompleteScanResult, ScanResult
from scan.telemetry import create_metrics


def test_send_scan_metrics_through_the_real_gauges(otel_meter_provider):
    complete = CompleteScanResult()
    scan = ScanResult(Image("test.ocir.io/ns/app:v1.0.0"))
    scan.critical_count = 2
    scan.high_count = 5
    complete.add_result(scan, scan.image)
    complete.failed_images.append(Image("test.ocir.io/ns/broken:v1.0.0"))

    send_scan_metrics(create_metrics(otel_meter_provider), complete)
