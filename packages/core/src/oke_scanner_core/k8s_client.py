"""Kubernetes client for discovering deployed images."""

import re
from logging import getLogger

from kubernetes import client
from kubernetes.client.rest import ApiException

from .image import Image
from .k8s_auth import load_k8s_config

logger = getLogger(__name__)

FINISHED_PHASES = ("Succeeded", "Failed")

# Flux's Helm controller and source controller APIs. A HelmRelease names its chart through a HelmRepository, which
# holds the registry URL; neither kind has a pod, so a chart version only shows up in the cluster through them.
HELM_GROUP, HELM_VERSION, HELM_PLURAL = "helm.toolkit.fluxcd.io", "v2", "helmreleases"
SOURCE_GROUP, SOURCE_VERSION, SOURCE_PLURAL = "source.toolkit.fluxcd.io", "v1", "helmrepositories"
OCI_SCHEME = "oci://"
# A pinned chart version, as opposed to a range such as "0.3.x" or "*", which only the release's history can resolve.
EXACT_VERSION = re.compile(r"^v?\d+\.\d+\.\d+([-+][0-9A-Za-z.+-]+)?$")


class KubernetesClient:
    """Client for discovering container images deployed in the cluster."""

    def __init__(self, namespaces: list[str], exclude_namespaces: list[str]):
        """Initialize Kubernetes client.

        Args:
            namespaces: Namespaces to scan. Empty means "all namespaces
                minus exclude_namespaces".
            exclude_namespaces: Namespaces to skip when namespaces is empty.
        """
        self.namespaces = namespaces
        self.exclude_namespaces = exclude_namespaces
        load_k8s_config()

        # kubernetes==36.0.0 regression: load_*_config() stores the bearer
        # token under api_key['authorization'], but the generated API methods
        # look it up under the 'BearerToken' security-scheme key, so no
        # Authorization header gets sent and every call 401s. Mirror the
        # value across until upstream ships a fix.
        default_cfg = client.Configuration.get_default_copy()
        if default_cfg.api_key.get('authorization') and not default_cfg.api_key.get('BearerToken'):
            default_cfg.api_key['BearerToken'] = default_cfg.api_key['authorization']
            client.Configuration.set_default(default_cfg)

        self.core_v1 = client.CoreV1Api()
        self.custom_objects = client.CustomObjectsApi()
        # Images seen only in finished (Succeeded/Failed) pods, set by
        # get_all_images(). Completed CronJob pods linger in Job history and
        # keep naming a tag that the registry cleanup may since have deleted.
        self.finished_only_images: set[Image] = set()

    def get_all_images(self) -> set[Image]:
        """Get all unique container images deployed in the cluster."""
        live = set()
        finished = set()

        try:
            # Get all namespaces
            namespaces = self._get_namespaces()
            logger.info(f"Found {len(namespaces)} namespaces: {namespaces}")

            # Get images from pods in each namespace
            for namespace in namespaces:
                namespace_live, namespace_finished = self._get_namespace_images(namespace)
                live.update(namespace_live)
                finished.update(namespace_finished)
                logger.info(f"Found {len(namespace_live | namespace_finished)} images in namespace {namespace}")

        except ApiException as e:
            logger.error(f"Kubernetes API error (status {e.status}): {e}")
            raise

        images = live | finished
        self.finished_only_images = finished - live
        logger.info(f"Total unique images discovered: {len(images)}")
        return images

    def _get_namespaces(self) -> list[str]:
        """Get list of namespaces to scan."""
        # If specific namespaces configured, use those
        if self.namespaces:
            return self.namespaces

        # Otherwise, get all namespaces and filter exclusions
        all_namespaces = self.core_v1.list_namespace()
        namespaces = [
            ns.metadata.name
            for ns in all_namespaces.items
            if ns.metadata.name not in self.exclude_namespaces
        ]
        return namespaces

    def _get_namespace_images(self, namespace: str) -> tuple[set[Image], set[Image]]:
        """Get the container images in a namespace as (live, finished).

        `finished` holds images of Succeeded/Failed pods, `live` those of
        every other pod; an image can appear in both.
        """
        live = set()
        finished = set()

        try:
            # Get all pods in namespace
            pods = self.core_v1.list_namespaced_pod(namespace)

            # Extract container images
            for pod in pods.items:
                target = finished if pod.status and pod.status.phase in FINISHED_PHASES else live
                # Regular containers
                if pod.spec.containers:
                    for container in pod.spec.containers:
                        if container.image:
                            target.add(Image(container.image))

                # Init containers
                if pod.spec.init_containers:
                    for container in pod.spec.init_containers:
                        if container.image:
                            target.add(Image(container.image))

        except ApiException as e:
            logger.info(f"Failed to get pods in namespace {namespace}: {e}")
        return live, finished

    def get_helm_chart_images(self) -> set[Image]:
        """Get the chart versions Flux HelmReleases use, as OCI references (`registry/repo/chart:version`).

        A chart pushed to an OCI registry is an artifact like an image, but no pod names it, so pod discovery never
        protects it. Per release this returns the version it pins (when that is an exact version) and every chart
        version in its release history, which also resolves a version range. Only HelmRepositories of type OCI
        count; a chart from an HTTP repository is not in a registry this can sweep.

        Raises ApiException when either list fails, including when Flux is not installed (404) or the account may not
        list the kinds (403). A partial answer would leave versions unprotected, so the caller decides what to skip.
        """
        repositories = {}
        for repo in self.custom_objects.list_cluster_custom_object(
                SOURCE_GROUP, SOURCE_VERSION, SOURCE_PLURAL).get("items", []):
            url = (repo.get("spec") or {}).get("url", "")
            if url.startswith(OCI_SCHEME):
                meta = repo["metadata"]
                repositories[(meta["namespace"], meta["name"])] = url[len(OCI_SCHEME):].rstrip("/")

        images = set()
        for release in self.custom_objects.list_cluster_custom_object(
                HELM_GROUP, HELM_VERSION, HELM_PLURAL).get("items", []):
            namespace = release["metadata"]["namespace"]
            chart = ((release.get("spec") or {}).get("chart") or {}).get("spec") or {}
            source = chart.get("sourceRef") or {}
            base = repositories.get((source.get("namespace") or namespace, source.get("name")))
            if source.get("kind") != "HelmRepository" or base is None or not chart.get("chart"):
                continue
            versions = {h.get("chartVersion") for h in (release.get("status") or {}).get("history") or []}
            if EXACT_VERSION.match(chart.get("version") or ""):
                versions.add(chart["version"])
            for version in sorted(v for v in versions if v):
                # OCI tags cannot hold "+", which Helm writes as "_" when it pushes build metadata.
                images.add(Image(f"{base}/{chart['chart']}:{version.replace('+', '_')}"))
        logger.info(f"Found {len(images)} chart versions across HelmReleases")
        return images
