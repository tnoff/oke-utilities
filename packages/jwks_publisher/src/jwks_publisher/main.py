"""Entrypoint for the JWKS publisher CronJob.

Invoked as `python -m jwks_publisher` from the CronJob's `command:`. Each run
mirrors the cluster's live ServiceAccount key set into the hosted object that OCI
Identity Domains fetches on every token exchange (tnoff/terraform#191).
"""

import logging
import sys
from logging import getLogger
from typing import Optional

import oci
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from oke_scanner_core.telemetry import setup_telemetry, setup_tracing, shutdown_telemetry

from .config import JwksPublisherConfig
from .hosted import HostedJwks
from .jwks import JwksError, canonicalize, fetch_live_jwks
from .telemetry import TRACER

logger = getLogger(__name__)


def outcome(result: str, **counts: int) -> int:
    """Record how a pass ended on the current span (the `jwks_publisher.run` root) and return its exit code.

    `result` is one of misconfigured, live_unreadable, hosted_unreadable, hosted_missing, current, dry_run,
    write_failed, verify_failed or published; `counts` are key counts (never ids).
    """
    trace.get_current_span().set_attributes({"outcome": result, **counts})
    return 0 if result in ("current", "dry_run", "published") else 1


def run(cfg: JwksPublisherConfig, hosted: Optional[HostedJwks] = None) -> int:
    """One mirror pass. Returns 0 when the hosted set is current, 1 on any failure."""
    if not cfg.bucket_name:
        logger.error("JWKS_BUCKET is not set")
        return outcome("misconfigured")

    try:
        with TRACER.start_as_current_span("jwks_publisher.live.fetch", kind=SpanKind.CLIENT) as span:
            raw = fetch_live_jwks(cfg.jwks_url, cfg.service_account_dir, cfg.request_timeout)
            span.set_status(Status(StatusCode.OK))
        live, live_kids = canonicalize(raw)
    except (JwksError, OSError) as exc:
        logger.error("Cannot read a publishable key set from the API server; hosted copy left alone: %s", exc)
        return outcome("live_unreadable")

    try:
        hosted = hosted or HostedJwks(cfg)
        current = hosted.read()
    except oci.exceptions.ServiceError as exc:
        logger.error("Cannot read the hosted key set: %s %s", exc.status, exc.message)
        return outcome("hosted_unreadable", keys=len(live_kids))
    if current is None:
        logger.error(
            "Hosted object %s/%s does not exist. terraform seeds it; the publisher cannot create it",
            cfg.bucket_name,
            cfg.object_name,
        )
        return outcome("hosted_missing", keys=len(live_kids))
    current_body, etag = current

    try:
        current_canonical, current_kids = canonicalize(current_body)
    except JwksError as exc:
        # The terraform placeholder (an empty key set) lands here on the first run.
        logger.warning("Hosted key set is not a valid key set (%s); it will be replaced", exc)
        current_canonical, current_kids = None, []

    if current_canonical == live:
        logger.info("Hosted key set is current: kids=%s", live_kids)
        return outcome("current", keys=len(live_kids))

    added, removed = set(live_kids) - set(current_kids), set(current_kids) - set(live_kids)
    logger.warning(
        "Hosted key set differs from the cluster's: added=%s removed=%s kept=%s",
        sorted(added),
        sorted(removed),
        sorted(set(live_kids) & set(current_kids)),
    )
    counts = {"keys": len(live_kids), "added": len(added), "removed": len(removed)}
    if cfg.dry_run:
        logger.info("DRY_RUN is set; not writing")
        return outcome("dry_run", **counts)

    try:
        hosted.write(live, etag)
    except oci.exceptions.ServiceError as exc:
        # 412 means the object changed between our read and write; the next run retries.
        logger.error("Could not overwrite the hosted key set: %s %s", exc.status, exc.message)
        return outcome("write_failed", **counts)

    verify = hosted.read()
    if verify is None or verify[0] != live:
        logger.error("Hosted key set does not match what was just written")
        return outcome("verify_failed", **counts)
    logger.info("Published key set: kids=%s", live_kids)
    return outcome("published", **counts)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    logger.info("Initializing JWKS publisher")
    cfg = JwksPublisherConfig.from_env()
    _, logger_provider = setup_telemetry(cfg)
    tracer_provider = setup_tracing(cfg)
    try:
        # A cron Job, not a request or a message: an INTERNAL root; any outcome that is not a current or
        # published key set is an error
        with TRACER.start_as_current_span("jwks_publisher.run", kind=SpanKind.INTERNAL) as span:
            code = run(cfg)
            if code:
                span.set_status(Status(StatusCode.ERROR, "the hosted key set is not known to be current"))
            else:
                span.set_status(Status(StatusCode.OK))
            return code
    finally:
        shutdown_telemetry(None, logger_provider, logger, tracer_provider)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
