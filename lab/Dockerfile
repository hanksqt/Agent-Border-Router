# One image for all 12 nodes. The source code is mounted from the repo, so after a change the
# roles have to start again, and nobody has to build anything (Phase 8 of PROJECT_SPEC.md).
FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 iputils-ping procps tcpdump \
    && rm -rf /var/lib/apt/lists/*

# The locked runtime dependencies without the project itself, for the Python that is already here
COPY pyproject.toml uv.lock /opt/abr/
RUN pip install --no-cache-dir --root-user-action=ignore uv==0.14.0 \
    && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --directory /opt/abr --locked --no-dev \
        --no-install-project --no-python-downloads --no-cache --compile-bytecode

COPY vendor/coredns /usr/local/bin/coredns

RUN mkdir -p /run/abr /var/lib/abr /var/log/abr
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/abr/src ABR_LAB=1
CMD ["sleep", "infinity"]
