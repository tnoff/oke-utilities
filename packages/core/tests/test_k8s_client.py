"""Tests for k8s_client module."""

from unittest.mock import Mock, patch

import pytest
from kubernetes.client.rest import ApiException

from oke_scanner_core.k8s_client import KubernetesClient


class TestKubernetesClient:
    """Tests for KubernetesClient class."""

    @pytest.fixture
    def k8s_client(self):
        """Create a KubernetesClient instance with configured namespaces."""
        with patch('oke_scanner_core.k8s_client.load_k8s_config'), \
             patch('oke_scanner_core.k8s_client.client.CoreV1Api'):
            return KubernetesClient(["default", "production"], [])

    def test_init_loads_k8s_config(self):
        """__init__ delegates to the shared auth bootstrap.

        The incluster/kubeconfig-fallback behavior itself is
        oke_scanner_core.k8s_auth's own responsibility and coverage.
        """
        with patch('oke_scanner_core.k8s_client.load_k8s_config') as load_config, \
             patch('oke_scanner_core.k8s_client.client.CoreV1Api'):
            KubernetesClient([], [])
        load_config.assert_called_once()

    @patch('oke_scanner_core.k8s_client.client.CoreV1Api')
    @patch('oke_scanner_core.k8s_client.load_k8s_config')
    def test_init_mirrors_authorization_to_bearertoken(self, mock_load_config, _mock_core_api):
        """kubernetes==36 stores the bearer token under api_key['authorization'] but the
        generated API methods look it up under 'BearerToken'. KubernetesClient.__init__
        must mirror the value across so outgoing requests carry an Authorization header."""
        from kubernetes import client as k8s_client_mod

        original = k8s_client_mod.Configuration.get_default_copy()
        try:
            def populate_auth_like_v36():
                cfg = k8s_client_mod.Configuration.get_default_copy()
                cfg.api_key = {'authorization': 'bearer fake-token'}
                k8s_client_mod.Configuration.set_default(cfg)
            mock_load_config.side_effect = populate_auth_like_v36

            KubernetesClient([], [])

            final = k8s_client_mod.Configuration.get_default_copy()
            assert final.api_key.get('BearerToken') == 'bearer fake-token'
            assert final.api_key.get('authorization') == 'bearer fake-token'
        finally:
            k8s_client_mod.Configuration.set_default(original)

    @patch('oke_scanner_core.k8s_client.client.CoreV1Api')
    @patch('oke_scanner_core.k8s_client.load_k8s_config')
    def test_init_does_not_overwrite_existing_bearertoken(self, mock_load_config, _mock_core_api):
        """If the loader already populated 'BearerToken' (e.g. on a future fixed client),
        the mirror step must leave it alone."""
        from kubernetes import client as k8s_client_mod

        original = k8s_client_mod.Configuration.get_default_copy()
        try:
            def populate_both():
                cfg = k8s_client_mod.Configuration.get_default_copy()
                cfg.api_key = {'authorization': 'bearer old', 'BearerToken': 'bearer new'}
                k8s_client_mod.Configuration.set_default(cfg)
            mock_load_config.side_effect = populate_both

            KubernetesClient([], [])

            assert k8s_client_mod.Configuration.get_default_copy().api_key['BearerToken'] == 'bearer new'
        finally:
            k8s_client_mod.Configuration.set_default(original)

    def test_get_namespaces_uses_configured_namespaces(self, k8s_client):
        """Test _get_namespaces returns configured namespaces."""
        namespaces = k8s_client._get_namespaces()
        assert namespaces == ["default", "production"]

    def test_get_namespaces_without_config_discovers_all(self):
        """Test _get_namespaces discovers namespaces when none configured."""
        with patch('oke_scanner_core.k8s_client.load_k8s_config'), \
             patch('oke_scanner_core.k8s_client.client.CoreV1Api'):

            # Mock namespace list
            ns1 = Mock()
            ns1.metadata.name = "default"
            ns2 = Mock()
            ns2.metadata.name = "kube-system"
            ns3 = Mock()
            ns3.metadata.name = "production"

            mock_list_result = Mock()
            mock_list_result.items = [ns1, ns2, ns3]

            k8s = KubernetesClient([], ["kube-system"])
            k8s.core_v1.list_namespace.return_value = mock_list_result

            namespaces = k8s._get_namespaces()

            # kube-system should be excluded
            assert "default" in namespaces
            assert "production" in namespaces
            assert "kube-system" not in namespaces

    def _make_pod(self, containers=(), init_containers=(), phase="Running"):
        """Build a pod mock with the given container and init-container images."""
        pod = Mock()
        pod.status.phase = phase
        pod.spec.containers = [Mock(image=img) for img in containers] if containers else None
        pod.spec.init_containers = [Mock(image=img) for img in init_containers] if init_containers else None
        return pod

    def test_get_namespace_images_collects_regular_and_init_containers(self, k8s_client):
        """_get_namespace_images extracts images from both regular and init containers."""
        pod_a = self._make_pod(
            containers=["docker.io/library/nginx:1.27"],
            init_containers=["docker.io/library/busybox:1.36"],
        )
        pod_b = self._make_pod(containers=["iad.ocir.io/ns/app:v1.0.0"])

        list_result = Mock()
        list_result.items = [pod_a, pod_b]
        k8s_client.core_v1.list_namespaced_pod.return_value = list_result

        live, finished = k8s_client._get_namespace_images("default")

        full_names = {img.full_name for img in live}
        assert full_names == {
            "docker.io/library/nginx:1.27",
            "docker.io/library/busybox:1.36",
            "iad.ocir.io/ns/app:v1.0.0",
        }
        assert finished == set()

    def test_get_namespace_images_splits_finished_pods(self, k8s_client):
        """Succeeded/Failed pods land in `finished`, every other phase in `live`."""
        pods = [
            self._make_pod(containers=["iad.ocir.io/ns/live:1"], phase="Running"),
            self._make_pod(containers=["iad.ocir.io/ns/pending:1"], phase="Pending"),
            self._make_pod(containers=["iad.ocir.io/ns/done:1"], phase="Succeeded"),
            self._make_pod(containers=["iad.ocir.io/ns/broke:1"], init_containers=["iad.ocir.io/ns/init:1"],
                           phase="Failed"),
        ]
        no_status = self._make_pod(containers=["iad.ocir.io/ns/nostatus:1"])
        no_status.status = None
        k8s_client.core_v1.list_namespaced_pod.return_value = Mock(items=pods + [no_status])

        live, finished = k8s_client._get_namespace_images("default")

        assert {i.full_name for i in live} == {
            "iad.ocir.io/ns/live:1", "iad.ocir.io/ns/pending:1", "iad.ocir.io/ns/nostatus:1"}
        assert {i.full_name for i in finished} == {
            "iad.ocir.io/ns/done:1", "iad.ocir.io/ns/broke:1", "iad.ocir.io/ns/init:1"}

    def test_get_all_images_finished_only_excludes_images_a_live_pod_uses(self, k8s_client):
        """finished_only_images is finished images minus anything a live pod also runs."""
        def list_pods(namespace):
            if namespace == "default":
                pods = [self._make_pod(containers=["iad.ocir.io/ns/old:1"], phase="Succeeded"),
                        self._make_pod(containers=["iad.ocir.io/ns/shared:1"], phase="Succeeded")]
            else:
                pods = [self._make_pod(containers=["iad.ocir.io/ns/shared:1"], phase="Running")]
            return Mock(items=pods)

        k8s_client.core_v1.list_namespaced_pod.side_effect = list_pods

        images = k8s_client.get_all_images()

        assert {i.full_name for i in images} == {"iad.ocir.io/ns/old:1", "iad.ocir.io/ns/shared:1"}
        assert {i.full_name for i in k8s_client.finished_only_images} == {"iad.ocir.io/ns/old:1"}

    def test_get_namespace_images_returns_empty_on_api_exception(self, k8s_client):
        """_get_namespace_images logs and returns an empty set when the pod list fails."""
        k8s_client.core_v1.list_namespaced_pod.side_effect = ApiException(status=403, reason="Forbidden")

        live, finished = k8s_client._get_namespace_images("restricted")

        assert live == set()
        assert finished == set()

    def test_get_all_images_aggregates_across_namespaces(self, k8s_client):
        """get_all_images merges images from each configured namespace."""
        def list_pods(namespace):
            pod = Mock()
            pod.status.phase = "Running"
            if namespace == "default":
                pod.spec.containers = [Mock(image="docker.io/library/nginx:1.27")]
                pod.spec.init_containers = None
            else:
                pod.spec.containers = [Mock(image="iad.ocir.io/ns/app:v1.0.0")]
                pod.spec.init_containers = None
            result = Mock()
            result.items = [pod]
            return result

        k8s_client.core_v1.list_namespaced_pod.side_effect = list_pods

        images = k8s_client.get_all_images()

        full_names = {img.full_name for img in images}
        assert full_names == {
            "docker.io/library/nginx:1.27",
            "iad.ocir.io/ns/app:v1.0.0",
        }

    def test_get_all_images_reraises_namespace_list_failure(self):
        """get_all_images propagates an ApiException raised by namespace discovery."""
        with patch('oke_scanner_core.k8s_client.load_k8s_config'), \
             patch('oke_scanner_core.k8s_client.client.CoreV1Api'):
            k8s = KubernetesClient([], [])

        k8s.core_v1.list_namespace.side_effect = ApiException(status=500, reason="Boom")

        with pytest.raises(ApiException):
            k8s.get_all_images()


class TestHelmChartImages:
    """Chart versions named by Flux HelmReleases."""

    @pytest.fixture
    def k8s(self):
        """A client whose custom-objects API returns what each test sets."""
        with patch('oke_scanner_core.k8s_client.load_k8s_config'), \
             patch('oke_scanner_core.k8s_client.client.CoreV1Api'), \
             patch('oke_scanner_core.k8s_client.client.CustomObjectsApi'):
            return KubernetesClient([], [])

    @staticmethod
    def _serve(k8s, repositories, releases):
        """Make list_cluster_custom_object answer by kind."""
        def listing(group, _version, plural):
            assert group in ("source.toolkit.fluxcd.io", "helm.toolkit.fluxcd.io")
            return {"items": repositories if plural == "helmrepositories" else releases}
        k8s.custom_objects.list_cluster_custom_object.side_effect = listing

    @staticmethod
    def _repo(name="tnoff-ocir", namespace="flux-system", url="oci://iad.ocir.io/tnoff"):
        return {"metadata": {"name": name, "namespace": namespace}, "spec": {"url": url}}

    @staticmethod
    def _release(chart="app-chart", version="1.2.3", history=(), namespace="apps", source=None):
        return {
            "metadata": {"name": "app", "namespace": namespace},
            "spec": {"chart": {"spec": {
                "chart": chart, "version": version,
                "sourceRef": source or {"kind": "HelmRepository", "name": "tnoff-ocir", "namespace": "flux-system"},
            }}},
            "status": {"history": [{"chartVersion": v} for v in history]},
        }

    def test_pinned_version_and_history_are_returned(self, k8s):
        """The pinned version and the versions Helm has deployed are all named."""
        self._serve(k8s, [self._repo()], [self._release(version="1.2.3", history=["1.2.3", "1.2.2"])])

        names = {im.full_name for im in k8s.get_helm_chart_images()}

        assert names == {"iad.ocir.io/tnoff/app-chart:1.2.3", "iad.ocir.io/tnoff/app-chart:1.2.2"}

    def test_repo_name_is_the_oci_repo_the_sweep_scans(self, k8s):
        """The image parses to the registry and repository ocir_cleanup compares against."""
        self._serve(k8s, [self._repo()], [self._release()])

        image = next(iter(k8s.get_helm_chart_images()))

        assert (image.registry, image.repo_name, image.tag) == ("iad.ocir.io", "tnoff/app-chart", "1.2.3")
        assert image.is_ocir_image

    def test_version_range_is_resolved_only_through_history(self, k8s):
        """A range names no version, so only what the release deployed is protected."""
        self._serve(k8s, [self._repo()], [self._release(version="1.x", history=["1.4.0"])])

        names = {im.full_name for im in k8s.get_helm_chart_images()}

        assert names == {"iad.ocir.io/tnoff/app-chart:1.4.0"}

    def test_build_metadata_plus_becomes_underscore(self, k8s):
        """Helm pushes 1.0.0+build as the tag 1.0.0_build."""
        self._serve(k8s, [self._repo()], [self._release(version="1.0.0+build")])

        names = {im.full_name for im in k8s.get_helm_chart_images()}

        assert names == {"iad.ocir.io/tnoff/app-chart:1.0.0_build"}

    def test_source_namespace_defaults_to_the_release_namespace(self, k8s):
        """A sourceRef without a namespace resolves in the release's own namespace."""
        self._serve(k8s, [self._repo(namespace="apps")], [self._release(
            namespace="apps", source={"kind": "HelmRepository", "name": "tnoff-ocir"})])

        assert len(k8s.get_helm_chart_images()) == 1

    @pytest.mark.parametrize("repos,source", [
        ([{"metadata": {"name": "tnoff-ocir", "namespace": "flux-system"}, "spec": {"url": "https://charts.example"}}], None),
        ([], None),
        ([{"metadata": {"name": "tnoff-ocir", "namespace": "flux-system"}, "spec": {"url": "oci://iad.ocir.io/tnoff"}}],
         {"kind": "GitRepository", "name": "tnoff-ocir", "namespace": "flux-system"}),
    ])
    def test_releases_without_an_oci_helm_repository_are_skipped(self, k8s, repos, source):
        """HTTP repositories, unknown repositories and other source kinds name nothing in a registry."""
        self._serve(k8s, repos, [self._release(source=source)])

        assert k8s.get_helm_chart_images() == set()

    def test_release_without_a_chart_is_skipped(self, k8s):
        """A release that uses chartRef (no spec.chart) has nothing to name here."""
        release = {"metadata": {"name": "app", "namespace": "apps"}, "spec": {"chartRef": {"name": "x"}}}
        self._serve(k8s, [self._repo()], [release])

        assert k8s.get_helm_chart_images() == set()

    def test_trailing_slash_on_the_repository_url_is_ignored(self, k8s):
        """oci://host/ns/ and oci://host/ns name the same registry path."""
        self._serve(k8s, [self._repo(url="oci://iad.ocir.io/tnoff/")], [self._release()])

        assert {im.full_name for im in k8s.get_helm_chart_images()} == {"iad.ocir.io/tnoff/app-chart:1.2.3"}

    def test_api_failure_is_raised(self, k8s):
        """A failed list must not look like "no charts": the caller decides what that means."""
        k8s.custom_objects.list_cluster_custom_object.side_effect = ApiException(status=403)

        with pytest.raises(ApiException):
            k8s.get_helm_chart_images()
