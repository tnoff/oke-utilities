"""Main entry point for the OCIR cleanup sweep.

Split out of the combined oke-security-scanner image
(docs/projects/oke-security-scanner-package-split.md). No deployed
CronJob ever ran scan+cleanup combined in one process (cronjob.yaml sets
ENABLE_CLEANUP=false, ocir-cleanup-cronjob.yaml sets ENABLE_SCAN=false), so there is
no discovered_images hand-off to preserve -- this always discovers images
itself.
"""

import sys
import logging
from logging import getLogger
from typing import Optional

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import SpanKind, Status, StatusCode
from kubernetes.client.rest import ApiException
from oke_scanner_core.image import Image
from oke_scanner_core.k8s_client import KubernetesClient
from oke_scanner_core.log_redaction import install_log_redaction
from oke_scanner_core.telemetry import setup_telemetry, setup_tracing, shutdown_telemetry

from .config import CleanupConfig
from .discord_notifier import DiscordNotifier
from .registry_client import RegistryClient

logger = getLogger(__name__)

# Spans are no-ops until setup_tracing registers a provider (OTLP_TRACES_ENABLED)
TRACER = trace.get_tracer(__name__)


def _notified(send, *args, **kwargs):
    """Send one Discord report inside its own CLIENT span."""
    logger.debug("Sending Discord webhook notification...")
    with TRACER.start_as_current_span("ocir_cleanup.discord.notify", kind=SpanKind.CLIENT) as span:
        send(*args, **kwargs)
        span.set_status(Status(StatusCode.OK))


def _deleted(registry_client: RegistryClient, recommendations, phase: str) -> list[Image]:
    """Delete the recommended images inside one span; `phase` is tags or orphans."""
    with TRACER.start_as_current_span("ocir_cleanup.delete", kind=SpanKind.CLIENT, attributes={"phase": phase}) as span:
        deleted = registry_client.delete_ocir_images(recommendations)
        span.set_attribute("images", len(deleted))
        span.set_status(Status(StatusCode.OK))
        return deleted


def run_cleanup(
    config: CleanupConfig,
    notifier: Optional[DiscordNotifier],
):
    """Run the OCIR tag + orphan-manifest cleanup phase.

    If ``CLEANUP_REPO`` is set, the cleanup is scoped to that single
    OCIR repo (used by producer pipelines that fire a one-off Job after
    pushing). Otherwise it sweeps every deployed image.

    The whole sweep is one INTERNAL root span, `ocir_cleanup.run`: a cron Job, not a request or a message.
    """
    with TRACER.start_as_current_span("ocir_cleanup.run", kind=SpanKind.INTERNAL,
                                      attributes={"enabled": bool(config.ocir_cleanup_enabled)}) as span:
        _sweep(config, notifier, span)
        span.set_status(Status(StatusCode.OK))


def _sweep(config: CleanupConfig, notifier: Optional[DiscordNotifier], span):
    """The tag and orphan sweep; puts its totals on the run's root span."""
    k8s_client = KubernetesClient(config.namespaces, config.exclude_namespaces)
    with TRACER.start_as_current_span("ocir_cleanup.k8s.discover", kind=SpanKind.CLIENT) as discover:
        discovered_images = k8s_client.get_all_images()
        discover.set_attribute("images", len(discovered_images))
        try:
            charts = k8s_client.get_helm_chart_images()
        except ApiException as e:
            # No chart list means no chart repository is swept at all (they are found only through the releases that
            # name them), so images are still cleaned and no chart version loses its protection. The span is marked
            # failed so the missing grant or a broken Flux CRD shows up rather than passing as "no charts".
            logger.error(f"Could not list Helm releases, skipping chart repositories: {e}")
            discover.record_exception(e)
            discover.set_status(Status(StatusCode.ERROR, "could not list Helm releases"))
        else:
            # A chart version is an OCIR artifact no pod names: the releases that pin or have deployed one are what
            # protects it, and the release's chart repository is what makes it a repository worth sweeping.
            discovered_images |= charts
            discover.set_attribute("charts", len(charts))
            discover.set_status(Status(StatusCode.OK))

    if config.cleanup_repo:
        logger.info(f"Cleanup scoped to repo: {config.cleanup_repo}")
        images = {
            im for im in discovered_images
            if im.is_ocir_image and im.repo_name == config.cleanup_repo
        }
        # Always include the target repo in extras so cleanup runs even if
        # nothing is currently deployed (e.g. first push of a new repo).
        extras = [config.cleanup_repo]
    else:
        images = discovered_images
        extras = config.ocir_extra_repositories

    registry_client = RegistryClient(config)

    logger.info("Checking for OCIR cleanup recommendations...")
    with TRACER.start_as_current_span("ocir_cleanup.recommend", kind=SpanKind.CLIENT) as recommend:
        cleanup_recommendations = registry_client.get_old_ocir_images(
            images, keep_count=config.ocir_cleanup_keep_count,
            extra_repositories=extras,
        )
        recommended = sum(len(rec.tags_to_delete) for rec in cleanup_recommendations)
        recommend.set_attribute("recommended", recommended)
        recommend.set_status(Status(StatusCode.OK))
    # The scan augments `images` in place with the configured extras; union the
    # extras explicitly too so the per-repo "nothing deleted" report stays
    # complete regardless of that in-place augmentation.
    scanned_repos = {f'{im.registry}/{im.repo_name}' for im in images if im.is_ocir_image}
    scanned_repos.update(f'{registry_client.oci_registry}/{extra}' for extra in extras)
    scanned_repos = sorted(scanned_repos)
    span.set_attributes({"repos": len(scanned_repos), "recommended": recommended})
    deleted = 0

    if config.ocir_cleanup_enabled:
        deletion_results = _deleted(registry_client, cleanup_recommendations, "tags")
        deleted += len(deletion_results)
        if notifier:
            _notified(notifier.send_deletion_results, deletion_results, scanned_repos)
    elif notifier:
        _notified(notifier.send_cleanup_recommendations, cleanup_recommendations)

    logger.info("Checking for orphaned platform manifests...")
    with TRACER.start_as_current_span("ocir_cleanup.orphans", kind=SpanKind.CLIENT) as orphans:
        orphan_recommendations = registry_client.get_orphaned_manifests(
            images, extra_repositories=extras,
        )
        orphans.set_attribute("orphaned", sum(len(rec.tags_to_delete) for rec in orphan_recommendations))
        orphans.set_status(Status(StatusCode.OK))
    for rec in orphan_recommendations:
        logger.info(f"Found {len(rec.tags_to_delete)} orphaned manifests in {rec.repository}")

    if config.ocir_cleanup_enabled:
        orphans_deleted = _deleted(registry_client, orphan_recommendations, "orphans")
        deleted += len(orphans_deleted)
        if orphans_deleted:
            logger.info(f"Deleted {len(orphans_deleted)} orphaned platform manifests")
        if notifier:
            _notified(notifier.send_deletion_results, orphans_deleted, scanned_repos, is_orphaned=True)
    span.set_attribute("deleted", deleted)


def main() -> int:
    """Run the OCIR cleanup sweep."""
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout)
        ]
    )
    install_log_redaction()
    logger.info("Initializing OCIR cleanup sweep")

    meter_provider = None
    logger_provider = None
    tracer_provider: Optional[TracerProvider] = None

    try:
        logger.debug("Loading configuration from environment variables")
        config = CleanupConfig.from_env()
    except ValueError as e:
        logger.error(f"Configuration error: {e}")
        return 1

    try:
        meter_provider, logger_provider = setup_telemetry(config)
        tracer_provider = setup_tracing(config)
        notifier = DiscordNotifier(config.discord_webhook_url) if config.discord_webhook_url else None

        run_cleanup(config, notifier)

        logger.info("Run completed successfully")

    finally:
        shutdown_telemetry(meter_provider, logger_provider, logger, tracer_provider)

    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
