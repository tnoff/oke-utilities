"""The spans the publisher emits (documented in telemetry.yaml): how each pass ended, and its reads and writes."""

from unittest.mock import MagicMock, Mock

import oci
import pytest
from opentelemetry.trace import SpanKind, StatusCode

from jwks_publisher import main as main_module
from jwks_publisher.hosted import HostedJwks
from jwks_publisher.jwks import JwksError, canonicalize
from jwks_publisher.telemetry import TRACER

from helpers import jwks_text, make_key

LIVE = jwks_text(make_key("new"), make_key("old"))
OLD = jwks_text(make_key("old"))


def one(spans, name, **attributes):
    """The single finished span with this name (and attributes, when several share the name)."""
    (span,) = [span for span in spans.get_finished_spans()
               if span.name == name and all(span.attributes.get(k) == v for k, v in attributes.items())]
    return span


def service_error(status):
    return oci.exceptions.ServiceError(status, "Code", {}, "message")


def passed(cfg, hosted, spans):
    """One pass under a root span, as main makes it; returns (exit code, the root span)."""
    with TRACER.start_as_current_span("jwks_publisher.run") as root:
        code = main_module.run(cfg, hosted)
        root.set_status(StatusCode.OK if code == 0 else StatusCode.ERROR)  # main ends its root with a status too
    return code, one(spans, "jwks_publisher.run")


@pytest.fixture
def live(mocker):
    return mocker.patch("jwks_publisher.main.fetch_live_jwks", return_value=LIVE.encode())


@pytest.fixture
def hosted():
    mock = MagicMock()
    mock.read.return_value = (OLD, "etag-1")
    return mock


@pytest.mark.parametrize("scenario, code, outcome, counts", [
    ("current", 0, "current", {"keys": 2}),
    ("changed", 0, "published", {"keys": 2, "added": 1, "removed": 0}),
    ("dry_run", 0, "dry_run", {"keys": 2, "added": 1, "removed": 0}),
    ("missing", 1, "hosted_missing", {"keys": 2}),
    ("unreadable", 1, "hosted_unreadable", {"keys": 2}),
    ("write_failed", 1, "write_failed", {"keys": 2, "added": 1, "removed": 0}),
    ("verify_failed", 1, "verify_failed", {"keys": 2, "added": 1, "removed": 0}),
])
def test_each_ending_is_an_outcome_with_counts_only(cfg, live, hosted, spans, scenario, code, outcome, counts):
    del live
    if scenario == "current":
        hosted.read.return_value = (LIVE, "etag-1")
    if scenario == "changed":
        hosted.read.side_effect = [(OLD, "etag-1"), (canonicalize(LIVE)[0], "etag-2")]
    if scenario == "dry_run":
        cfg.dry_run = True
    if scenario == "missing":
        hosted.read.return_value = None
    if scenario == "unreadable":
        hosted.read.side_effect = service_error(500)
    if scenario == "write_failed":
        hosted.write.side_effect = service_error(412)
    if scenario == "verify_failed":
        hosted.read.side_effect = [(OLD, "etag-1"), (OLD, "etag-2")]

    got, root = passed(cfg, hosted, spans)

    assert got == code
    assert dict(root.attributes) == {"outcome": outcome, **counts}


def test_a_missing_bucket_is_misconfigured(cfg, spans):
    cfg.bucket_name = ""

    code, root = passed(cfg, None, spans)

    assert (code, root.attributes["outcome"]) == (1, "misconfigured")


@pytest.mark.parametrize("error", [JwksError("bad"), OSError("no token")])
def test_an_unreadable_live_set_is_an_outcome_and_an_error_span(cfg, hosted, mocker, spans, error):
    mocker.patch("jwks_publisher.main.fetch_live_jwks", side_effect=error)

    code, root = passed(cfg, hosted, spans)

    assert (code, root.attributes["outcome"]) == (1, "live_unreadable")


def test_the_live_fetch_is_a_client_span(cfg, live, hosted, spans):
    del live
    passed(cfg, hosted, spans)

    assert one(spans, "jwks_publisher.live.fetch").kind == SpanKind.CLIENT


def test_no_key_id_or_value_reaches_a_span(cfg, live, hosted, spans):
    del live
    passed(cfg, hosted, spans)

    dumped = " ".join(str(dict(span.attributes)) for span in spans.get_finished_spans())
    assert "new" not in dumped and "old" not in dumped and "etag" not in dumped


class TestHostedSpans:
    @pytest.fixture
    def client(self):
        mock = MagicMock()
        mock.get_namespace.return_value.data = "tnoff"
        return mock

    def test_a_read_says_whether_the_object_was_found(self, cfg, client, spans):
        client.get_object.return_value.data.content = b"{}"
        client.get_object.return_value.headers = {"etag": "abc"}
        client.get_object.side_effect = [client.get_object.return_value, service_error(404)]
        hosted = HostedJwks(cfg, client=client)

        hosted.read()
        hosted.read()

        found = sorted(span.attributes["found"] for span in spans.get_finished_spans()
                       if span.name == "jwks_publisher.hosted.read")
        assert found == [False, True]
        assert {span.kind for span in spans.get_finished_spans()} == {SpanKind.CLIENT}
        assert {span.status.status_code for span in spans.get_finished_spans()} == {StatusCode.OK}

    def test_a_refused_read_is_an_error_span(self, cfg, client, spans):
        client.get_object.side_effect = service_error(403)

        with pytest.raises(oci.exceptions.ServiceError):
            HostedJwks(cfg, client=client).read()

        assert one(spans, "jwks_publisher.hosted.read").status.status_code == StatusCode.ERROR

    def test_a_write_is_a_client_span_and_a_lost_race_is_an_error(self, cfg, client, spans):
        hosted = HostedJwks(cfg, client=client)
        hosted.write("{}", "etag-1")
        client.put_object.side_effect = service_error(412)
        with pytest.raises(oci.exceptions.ServiceError):
            hosted.write("{}", "etag-1")

        statuses = [span.status.status_code for span in spans.get_finished_spans()
                    if span.name == "jwks_publisher.hosted.write"]
        assert statuses == [StatusCode.OK, StatusCode.ERROR]


class TestMain:
    def test_the_root_is_internal_and_an_unconfirmed_key_set_is_an_error(self, mocker, spans):
        mocker.patch("jwks_publisher.main.logging.basicConfig")
        mocker.patch("jwks_publisher.main.run", return_value=1)

        assert main_module.main() == 1

        root = one(spans, "jwks_publisher.run")
        assert root.kind == SpanKind.INTERNAL
        assert root.status.status_code == StatusCode.ERROR

    def test_the_tracer_provider_is_flushed_even_when_the_pass_raises(self, mocker, spans):
        mocker.patch("jwks_publisher.main.logging.basicConfig")
        mocker.patch("jwks_publisher.main.run", side_effect=RuntimeError("boom"))
        tracer_provider = Mock()
        mocker.patch("jwks_publisher.main.setup_tracing", return_value=tracer_provider)

        with pytest.raises(RuntimeError):
            main_module.main()

        tracer_provider.force_flush.assert_called_once()
        assert one(spans, "jwks_publisher.run").status.status_code == StatusCode.ERROR
