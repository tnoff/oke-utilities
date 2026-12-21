"""Entrypoint for the secret-age tracker CronJob.

Invoked as `python -m secret_age` from the CronJob's `command:`.
"""

import logging
import signal
import sys
import threading
from logging import getLogger

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from oke_scanner_core.log_redaction import install_log_redaction
from oke_scanner_core.telemetry import setup_telemetry, setup_tracing, shutdown_telemetry

from .aggregator import Report, aggregate
from .config import SecretAgeConfig
from .discord_report import send_report
from .finding import Finding
from .readers import k8s as k8s_reader
from .readers import layer1_ledger as layer1_reader
from .readers import oci_iam as oci_reader
from .readers import vault as vault_reader
from .telemetry import Snapshot, create_metrics

logger = getLogger(__name__)

# Spans are no-ops until setup_tracing registers a provider (OTLP_TRACES_ENABLED)
TRACER = trace.get_tracer(__name__)

# (name on the span, label in the failure log, SecretAgeConfig switch, reader module), in run order
READERS = (
    ("oci", "OCI", "enable_oci_reader", oci_reader),
    ("k8s", "K8s", "enable_k8s_reader", k8s_reader),
    ("layer1", "Layer-1 ledger", "enable_layer1_reader", layer1_reader),
    ("vault", "Vault", "enable_vault_reader", vault_reader),
)


def read_all(cfg: SecretAgeConfig, snapshot: Snapshot | None = None) -> tuple[list[Finding], int]:
    """Run every enabled reader and return (findings, readers that failed).

    Each reader is its own CLIENT span (`reader`, `findings`), and one failing never blocks the others: its
    span ends in error and the run goes on without its findings. With a `snapshot`, each successful reader's
    findings are recorded there for the gauges; a failed one leaves its previous findings in place.
    """
    findings: list[Finding] = []
    failed = 0
    for name, label, switch, reader in READERS:
        if not getattr(cfg, switch):
            continue
        with TRACER.start_as_current_span(
            "secret_age.reader", kind=SpanKind.CLIENT, attributes={"reader": name},
            record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                found = reader.read_findings(cfg)
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("%s reader failed — continuing with other readers", label)
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, f"{name} reader failed"))
                failed += 1
                continue
            span.set_attribute("findings", len(found))
            span.set_status(Status(StatusCode.OK))
            findings.extend(found)
            if snapshot:
                snapshot.record_success(name, found)
    return findings, failed


def run_cycle(cfg: SecretAgeConfig, snapshot: Snapshot, send_discord_report: bool) -> Report:
    """One pass: read every source, aggregate, and (one-shot only) post the Discord report."""
    # A cron Job or a refresh pass, not a request or a message: an INTERNAL root
    with TRACER.start_as_current_span("secret_age.run", kind=SpanKind.INTERNAL) as span:
        findings, failed = read_all(cfg, snapshot)
        report = aggregate(findings)
        if send_discord_report:
            with TRACER.start_as_current_span("secret_age.report", kind=SpanKind.CLIENT) as report_span:
                send_report(cfg.discord_webhook_url, report)
                report_span.set_status(Status(StatusCode.OK))
        span.set_attributes({"findings": report.total, "actionable": report.actionable, "readers_failed": failed})
        if failed:
            span.set_status(Status(StatusCode.ERROR, f"{failed} readers failed"))
        else:
            span.set_status(Status(StatusCode.OK))
    logger.info("Run complete: %d actionable / %d total", report.actionable, report.total)
    return report


def run_forever(cfg: SecretAgeConfig, snapshot: Snapshot, stop: threading.Event) -> None:
    """Refresh the snapshot every `refresh_seconds` until `stop` is set. The gauges read the snapshot, and
    the SDK re-exports it on its own interval. Never posts the Discord report."""
    while not stop.is_set():
        try:
            run_cycle(cfg, snapshot, send_discord_report=False)
        except Exception:  # pylint: disable=broad-except
            # The readers are already isolated; this is the aggregation or a span. Stay up: the gauges
            # keep their last values and the reader spans say which reader is failing.
            logger.exception("Refresh failed — will retry in %ds", cfg.refresh_seconds)
        stop.wait(cfg.refresh_seconds)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    install_log_redaction()
    logger.info("Initializing secret-age tracker")

    cfg = SecretAgeConfig.from_env()
    tracer_provider = setup_tracing(cfg)
    meter_provider, logger_provider = setup_telemetry(cfg)
    snapshot = Snapshot()
    create_metrics(meter_provider, snapshot)
    try:
        if cfg.refresh_seconds > 0:
            stop = threading.Event()
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: stop.set())
            logger.info("Refreshing every %ds until stopped", cfg.refresh_seconds)
            run_forever(cfg, snapshot, stop)
        else:
            run_cycle(cfg, snapshot, send_discord_report=cfg.enable_discord_report)
    finally:
        shutdown_telemetry(meter_provider, logger_provider, logger, tracer_provider)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
