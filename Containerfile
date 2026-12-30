# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: Containerfile
# Author.....: Stefan Oehrli (oes) stefan.oehrli@oradba.ch
# Editor.....: Stefan Oehrli
# Date.......: 2026.12.30
# Version....: v0.3.0
# Purpose....: Image of the Data Safe audit forwarder (linux/amd64, linux/arm64)
# Notes......: Base image pinned by digest; every Python package pinned with
#              its hashes in requirements.lock (make lock) and installed with
#              --require-hashes; binary wheels only, so no compiler is needed.
# License....: Apache License Version 2.0, January 2004 as shown
#              at http://www.apache.org/licenses/
# ------------------------------------------------------------------------------
ARG PYTHON_IMAGE=docker.io/library/python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.lock ./
RUN python -m venv /opt/dsiem \
    && /opt/dsiem/bin/pip install --only-binary=:all: --require-hashes -r requirements.lock \
    && /opt/dsiem/bin/pip uninstall --yes pip
# The application is plain source on PYTHONPATH: no build backend, nothing unpinned.
COPY src/dsiem_forwarder /opt/dsiem/app/dsiem_forwarder

FROM ${PYTHON_IMAGE}
ARG VERSION
LABEL org.opencontainers.image.source="https://github.com/oehrlis/oci-datasafe-siem" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.title="dsiem-forwarder" \
      org.opencontainers.image.description="Oracle Data Safe audit forwarder for Splunk HEC"
RUN test -n "${VERSION}" || { echo "ERROR: build with --build-arg VERSION=<version> (make build, bin/image-build)" >&2; exit 1; } \
    && test -s /etc/ssl/certs/ca-certificates.crt \
    || { echo "ERROR: CA bundle /etc/ssl/certs/ca-certificates.crt missing or empty" >&2; exit 1; } \
    && groupadd --system --gid 10001 dsiem \
    && useradd --system --uid 10001 --gid dsiem --no-create-home --shell /usr/sbin/nologin dsiem
COPY --from=build --chown=root:root /opt/dsiem /opt/dsiem
ENV PATH=/opt/dsiem/bin:$PATH \
    PYTHONPATH=/opt/dsiem/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
USER 10001:10001
ENTRYPOINT ["/opt/dsiem/bin/python", "-m", "dsiem_forwarder"]
