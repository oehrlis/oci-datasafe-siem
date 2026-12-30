# Image of the alert forwarder function, built with `make build-alert`.
#
# Base images pinned by digest so two builds produce the same bits. Refresh:
#   docker buildx imagetools inspect fnproject/python:3.11-dev
#   docker buildx imagetools inspect fnproject/python:3.11
FROM fnproject/python@sha256:86e385f8fa59bd5a38edf8486778cf457379d6352713ccbb2eb3221e2d39cc93 AS build-stage
WORKDIR /function
COPY requirements.lock func.py ./
# requirements.lock is the runtime closure of constraints.txt with the hash of
# every package (make lock): a changed file fails the build. --no-deps keeps
# fdk's declared test and build tooling (pytest, Cython, ...) out of the image;
# the import check fails the build when the closure misses a runtime package.
# --no-compile plus checked-hash .pyc: pip's own .pyc carry the source mtime,
# which makes otherwise identical builds differ. chmod: Functions do not run
# as root, and COPY keeps the permissions of the checkout.
RUN pip3 install --target /python/ --no-deps --only-binary=:all: --require-hashes -r requirements.lock \
        --no-cache-dir --no-compile \
    && PYTHONPATH=/python /usr/bin/python3.11 -c "import fdk.scripts.fdk, oci.auth.signers, oci.secrets, requests" \
    && /usr/bin/python3.11 -m compileall -q --invalidation-mode checked-hash /python \
    && chmod -R a+rX /function /python

FROM fnproject/python@sha256:28857e94288268d4dcae7a06ffa2c8c93b180f9bbfa642a5c165f965cbec2775
WORKDIR /function
COPY --from=build-stage /function /function
COPY --from=build-stage /python /python
ENV PYTHONPATH=/python
ENTRYPOINT ["/python/bin/fdk", "/function/func.py", "handler"]
