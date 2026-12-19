"""The spans the scan emits (documented in telemetry.yaml): what each says about how its step ended."""

import json
import subprocess
from unittest.mock import Mock, patch

import pytest
from opentelemetry.trace import SpanKind, StatusCode
from oke_scanner_core.image import Image
from scan.main import describe_run, main, run_scan
from scan.telemetry import TRACER
from scan.scanner import CompleteScanResult, ImageNotFoundError, ScanResult, TrivyScanner

IMAGE = Image("iad.ocir.io/tnoff/app:1")


def one(spans, name):
    """The single finished span with this name."""
    (span,) = [span for span in spans.get_finished_spans() if span.name == name]
    return span


@pytest.fixture
def scanner(base_config):
    with patch('scan.scanner.logger'):
        return TrivyScanner(base_config)


def trivy_output(*severities):
    out = Mock()
    out.stdout = json.dumps({"Results": [{"Vulnerabilities": [
        {"VulnerabilityID": f"CVE-{i}", "Severity": severity} for i, severity in enumerate(severities)]}]})
    return out


class TestScanImageSpan:
    @patch('scan.scanner.subprocess.run')
    def test_a_clean_scan_records_counts(self, mock_run, scanner, spans):
        mock_run.return_value = trivy_output("CRITICAL", "HIGH", "HIGH")

        scanner.scan_image(IMAGE)

        span = one(spans, 'scan.image')
        assert span.kind == SpanKind.CLIENT
        assert dict(span.attributes) == {'image': 'tnoff/app', 'attempts': 1, 'outcome': 'ok', 'critical': 1, 'high': 2}
        assert span.status.status_code == StatusCode.UNSET

    @patch('scan.scanner.sleep')
    @patch('scan.scanner.subprocess.run')
    def test_a_retried_scan_counts_its_attempts(self, mock_run, _sleep, scanner, spans):
        mock_run.side_effect = [subprocess.CalledProcessError(1, "trivy", stderr="unexpected EOF"), trivy_output()]

        scanner.scan_image(IMAGE)

        assert one(spans, 'scan.image').attributes['attempts'] == 2
        assert one(spans, 'scan.image').attributes['outcome'] == 'ok'

    @patch('scan.scanner.subprocess.run')
    def test_a_missing_image_is_not_an_error(self, mock_run, scanner, spans):
        mock_run.side_effect = subprocess.CalledProcessError(1, "trivy", stderr="MANIFEST_UNKNOWN")

        with pytest.raises(ImageNotFoundError):
            scanner.scan_image(IMAGE)

        span = one(spans, 'scan.image')
        assert span.attributes['outcome'] == 'not_found'
        assert span.status.status_code == StatusCode.UNSET
        assert not span.events

    @pytest.mark.parametrize("failure, outcome", [
        (subprocess.CalledProcessError(1, "trivy", stderr="boom"), 'failed'),
        (subprocess.TimeoutExpired("trivy", 30), 'timeout'),
    ])
    @patch('scan.scanner.subprocess.run')
    def test_failures_are_errors_with_their_outcome(self, mock_run, failure, outcome, scanner, spans):
        mock_run.side_effect = failure

        assert scanner.scan_image(IMAGE) is None

        span = one(spans, 'scan.image')
        assert span.attributes['outcome'] == outcome
        assert span.status.status_code == StatusCode.ERROR

    @patch('scan.scanner.subprocess.run')
    def test_unparseable_output_is_bad_output(self, mock_run, scanner, spans):
        mock_run.return_value = Mock(stdout="not json")

        assert scanner.scan_image(IMAGE) is None

        assert one(spans, 'scan.image').attributes['outcome'] == 'bad_output'
        assert one(spans, 'scan.image').status.status_code == StatusCode.ERROR

    @patch('scan.scanner.subprocess.run')
    def test_output_without_results_is_an_error(self, mock_run, scanner, spans):
        mock_run.return_value = Mock(stdout="{}")

        assert scanner.scan_image(IMAGE) is None

        assert one(spans, 'scan.image').attributes['outcome'] == 'no_results'
        assert one(spans, 'scan.image').status.status_code == StatusCode.ERROR


class TestUpdateDatabaseSpan:
    @pytest.mark.parametrize("failure, updated", [(None, True), (subprocess.TimeoutExpired("trivy", 120), False)])
    @patch('scan.scanner.subprocess.run')
    def test_records_whether_the_database_was_updated(self, mock_run, failure, updated, scanner, spans):
        mock_run.side_effect = failure

        assert scanner.update_database() is updated

        span = one(spans, 'scan.trivy.update_db')
        assert span.kind == SpanKind.CLIENT
        assert dict(span.attributes) == {'updated': updated}


class TestRunSpans:
    def test_discovery_and_notification_are_spans(self, base_config, spans):
        notifier = Mock()
        with patch('scan.main.TrivyScanner') as scanner, patch('scan.main.KubernetesClient') as k8s:
            scanner.return_value.update_database.return_value = True
            scanner.return_value.scan_image.return_value = ScanResult(IMAGE)
            k8s.return_value.get_all_images.return_value = {IMAGE}
            k8s.return_value.finished_only_images = set()

            run_scan(base_config, None, notifier)

        assert dict(one(spans, 'scan.k8s.discover').attributes) == {'images': 1}
        assert one(spans, 'scan.discord.notify').kind == SpanKind.CLIENT

    @patch('scan.main.logger')
    def test_the_root_span_carries_the_totals(self, _logger, spans):
        results = CompleteScanResult()
        done = ScanResult(IMAGE)
        done.critical_count, done.high_count = 1, 3
        results.add_result(done, IMAGE)
        results.skipped_images.append(Image("iad.ocir.io/tnoff/old:1"))

        with TRACER.start_as_current_span('scan.run') as span:
            describe_run(span, results)

        root = one(spans, 'scan.run')
        assert dict(root.attributes) == {'images': 1, 'failed': 0, 'skipped': 1, 'critical': 1, 'high': 3}
        assert root.status.status_code == StatusCode.UNSET

    def test_a_failed_scan_makes_the_run_an_error(self, spans):
        results = CompleteScanResult()
        results.add_result(None, IMAGE)

        with TRACER.start_as_current_span('scan.run') as span:
            describe_run(span, results)

        root = one(spans, 'scan.run')
        assert root.attributes['failed'] == 1
        assert root.status.status_code == StatusCode.ERROR


class TestMainFlushesTheTracerProvider:
    @patch('scan.main.logging')
    @patch('scan.main.Config')
    @patch('scan.main.setup_telemetry', return_value=(None, None))
    @patch('scan.main.TrivyScanner')
    @patch('scan.main.KubernetesClient')
    def test_spans_are_flushed_even_when_the_run_raises(self, _k8s, scanner, _setup, config, _logging, monkeypatch, spans):
        config.from_env.return_value = Mock(extra_images=[], discord_webhook_url="")
        scanner.return_value.update_database.side_effect = RuntimeError("boom")
        tracer_provider = Mock()
        monkeypatch.setattr('scan.main.setup_tracing', lambda cfg: tracer_provider)

        with pytest.raises(RuntimeError):
            main()

        tracer_provider.force_flush.assert_called_once()
        tracer_provider.shutdown.assert_called_once()
        root = one(spans, 'scan.run')
        assert root.status.status_code == StatusCode.ERROR
        assert root.events[0].name == 'exception'
