# Own the secret-age tracker's dependency set: kubernetes, oci, requests,
# dappertable. No Trivy binary -- this CronJob never scans images. Logs are plain stdout;
# the OpenTelemetry SDK/exporter come with oke-scanner-core[telemetry] for the opt-in
# OTLP tracing only (OTLP_TRACES_ENABLED). oke-scanner-core comes from its pinned
# core-vX.Y.Z tag tarball (see pyproject.toml), not from packages/core in this checkout.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS py-builder

RUN apt-get update && \
    apt-get install -y --no-install-recommends build-essential && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY packages/secret_age/pyproject.toml packages/secret_age/pyproject.toml
COPY packages/secret_age/VERSION packages/secret_age/VERSION
COPY packages/secret_age/src packages/secret_age/src
RUN pip install --no-cache-dir --prefix=/install ./packages/secret_age


FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

RUN apt-get update && \
    apt-get -y upgrade && \
    rm -rf /var/lib/apt/lists/*

COPY --from=py-builder /install /usr/local

RUN useradd -m -u 1000 scanner
USER scanner

ENV PYTHONUNBUFFERED=1

CMD ["python", "-m", "secret_age"]
