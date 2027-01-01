FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS trivy-builder

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Trivy ships its own Go dependencies, so most of what the vulnerability scan
# reports against this image is the trivy binary itself. Keep it current: the
# renovate comment below is what makes Renovate see this pin (the dockerfile
# manager does not read an ARG fed to an install script).
# renovate: datasource=github-releases depName=aquasecurity/trivy
ARG TRIVY_VERSION=v0.77.0
RUN curl -sfL https://raw.githubusercontent.com/aquasecurity/trivy/${TRIVY_VERSION}/contrib/install.sh | \
    sh -s -- -b /usr/local/bin ${TRIVY_VERSION}


# No build-essential needed here -- oci (and its crc32c transitive dep, the
# reason build-essential existed in this stage) moved out with
# packages/ocir_cleanup, and scan no longer depends on the OCI SDK at all.
# oke-scanner-core comes from its pinned core-vX.Y.Z tag tarball
# (see pyproject.toml), not from packages/core in this checkout.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS py-builder

WORKDIR /build
COPY packages/scan/pyproject.toml packages/scan/pyproject.toml
COPY packages/scan/VERSION packages/scan/VERSION
COPY packages/scan/src packages/scan/src
RUN pip install --no-cache-dir --prefix=/install ./packages/scan


FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

# Apply security upgrades only; no build tools needed in the final image.
RUN apt-get update && \
    apt-get -y upgrade && \
    rm -rf /var/lib/apt/lists/*

# Copy the trivy binary from the builder stage
COPY --from=trivy-builder /usr/local/bin/trivy /usr/local/bin/trivy

# Copy Python deps installed in the py-builder stage
COPY --from=py-builder /install /usr/local

WORKDIR /app

# Run as non-root user
RUN useradd -m -u 1000 scanner && \
    mkdir -p /home/scanner/.cache/trivy && \
    chown -R scanner:scanner /home/scanner/.cache

USER scanner

ENV PYTHONUNBUFFERED=1
ENV TRIVY_CACHE_DIR=/home/scanner/.cache/trivy

CMD ["python", "-m", "scan"]
