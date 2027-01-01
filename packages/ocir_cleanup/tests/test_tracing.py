"""The spans the cleanup emits (documented in telemetry.yaml): its phases, and what the sweep recommended and deleted."""

from unittest.mock import Mock, patch

import pytest
from kubernetes.client.rest import ApiException
from opentelemetry.trace import SpanKind, StatusCode
from oke_scanner_core.image import Image
from ocir_cleanup.main import main, run_cleanup
from ocir_cleanup.registry_client import CleanupRecommendation


def one(spans, name, **attributes):
    """The single finished span with this name (and attributes, when several share the name)."""
    (span,) = [span for span in spans.get_finished_spans()
               if span.name == name and all(span.attributes.get(k) == v for k, v in attributes.items())]
    return span


def recommendation(*tags):
    return CleanupRecommendation('iad.ocir.io', 'tnoff/app', [Image(f'iad.ocir.io/tnoff/app:{tag}') for tag in tags])


@pytest.fixture
def registry():
    with patch('ocir_cleanup.main.KubernetesClient') as k8s, patch('ocir_cleanup.main.RegistryClient') as client:
        k8s.return_value.get_all_images.return_value = {Image('iad.ocir.io/tnoff/app:5')}
        k8s.return_value.get_helm_chart_images.return_value = {Image('iad.ocir.io/tnoff/app-chart:0.3.4')}
        client.return_value.oci_registry = 'iad.ocir.io'
        client.return_value.get_old_ocir_images.return_value = [recommendation('1', '2')]
        client.return_value.get_orphaned_manifests.return_value = [recommendation('sha256-3')]
        client.return_value.delete_ocir_images.side_effect = lambda recs: [tag for rec in recs for tag in rec.tags_to_delete]
        yield client.return_value


def test_a_dry_run_recommends_and_deletes_nothing(base_config, registry, spans):
    notifier = Mock()

    run_cleanup(base_config, notifier)

    root = one(spans, 'ocir_cleanup.run')
    assert root.kind == SpanKind.INTERNAL
    assert dict(root.attributes) == {'enabled': False, 'repos': 2, 'recommended': 2, 'deleted': 0}
    assert dict(one(spans, 'ocir_cleanup.k8s.discover').attributes) == {'images': 1, 'charts': 1}
    assert dict(one(spans, 'ocir_cleanup.recommend').attributes) == {'recommended': 2}
    assert dict(one(spans, 'ocir_cleanup.orphans').attributes) == {'orphaned': 1}
    assert not [span for span in spans.get_finished_spans() if span.name == 'ocir_cleanup.delete']
    assert one(spans, 'ocir_cleanup.discord.notify').kind == SpanKind.CLIENT
    registry.delete_ocir_images.assert_not_called()


def test_an_enabled_sweep_deletes_in_two_phases(base_config, registry, spans):
    base_config.ocir_cleanup_enabled = True
    notifier = Mock()

    run_cleanup(base_config, notifier)

    assert dict(one(spans, 'ocir_cleanup.delete', phase='tags').attributes) == {'phase': 'tags', 'images': 2}
    assert dict(one(spans, 'ocir_cleanup.delete', phase='orphans').attributes) == {'phase': 'orphans', 'images': 1}
    assert one(spans, 'ocir_cleanup.delete', phase='tags').kind == SpanKind.CLIENT
    root = one(spans, 'ocir_cleanup.run')
    assert dict(root.attributes) == {'enabled': True, 'repos': 2, 'recommended': 2, 'deleted': 3}
    assert len([span for span in spans.get_finished_spans() if span.name == 'ocir_cleanup.discord.notify']) == 2
    # A clean sweep ends every span OK: none is left UNSET
    assert {span.status.status_code for span in spans.get_finished_spans()} == {StatusCode.OK}


def test_without_a_notifier_there_is_no_notify_span(base_config, registry, spans):
    del registry

    run_cleanup(base_config, None)

    assert not [span for span in spans.get_finished_spans() if span.name == 'ocir_cleanup.discord.notify']


@patch('ocir_cleanup.main.logging')
@patch('ocir_cleanup.main.CleanupConfig')
@patch('ocir_cleanup.main.setup_telemetry', return_value=(None, None))
def test_spans_are_flushed_even_when_the_sweep_raises(_setup, config, _logging, monkeypatch, registry, spans):
    config.from_env.return_value = Mock(namespaces=[], exclude_namespaces=[], discord_webhook_url="",
                                        ocir_cleanup_enabled=False, ocir_cleanup_keep_count=5,
                                        ocir_extra_repositories=[], cleanup_repo="")
    registry.get_old_ocir_images.side_effect = RuntimeError("boom")
    tracer_provider = Mock()
    monkeypatch.setattr('ocir_cleanup.main.setup_tracing', lambda cfg: tracer_provider)

    with pytest.raises(RuntimeError):
        main()

    tracer_provider.force_flush.assert_called_once()
    root = one(spans, 'ocir_cleanup.run')
    assert root.status.status_code == StatusCode.ERROR
    assert one(spans, 'ocir_cleanup.recommend').status.status_code == StatusCode.ERROR


def test_a_refused_release_list_fails_the_discover_span_and_the_sweep_carries_on(base_config, registry, spans):
    with patch('ocir_cleanup.main.KubernetesClient') as k8s:
        k8s.return_value.get_all_images.return_value = {Image('iad.ocir.io/tnoff/app:5')}
        k8s.return_value.get_helm_chart_images.side_effect = ApiException(status=403)
        run_cleanup(base_config, None)

    discover = one(spans, 'ocir_cleanup.k8s.discover')
    assert discover.status.status_code == StatusCode.ERROR
    assert dict(discover.attributes) == {'images': 1}
    assert one(spans, 'ocir_cleanup.run').status.status_code == StatusCode.OK
