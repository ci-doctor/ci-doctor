# syntax=docker/dockerfile:1
# This checkout's ci-doctor and a copy of the official matchers. The registry container runs the same image.
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git less openssl \
    && rm -rf /var/lib/apt/lists/*

# ci-doctor, from the repository root.
COPY pyproject.toml README.md LICENSE /src/
COPY --exclude=**/__pycache__ ci_doctor /src/ci_doctor
RUN --mount=type=cache,target=/root/.cache/pip pip install --only-binary :all: --root-user-action=ignore /src
RUN useradd --create-home dev && install -d -o dev /registry /work /tls
USER dev

# The matchers as a folder, also committed so they can be read over git. No cache left: a shell is a first run.
RUN ci-doctor registry mirror official /registry && rm -rf ~/.cache \
    && git config --global user.name sandbox && git config --global user.email sandbox@registry.internal \
    && git config --global init.defaultBranch main \
    && git -C /registry init -q && git -C /registry add -A && git -C /registry commit -qm "official matchers" \
    && git -C /work init -q

COPY sandbox/registry /opt/registry
COPY --chmod=755 sandbox/shell/check.sh /usr/local/bin/sandbox-check
COPY sandbox/shell/failed.log /work/

# What an admin sets for a company CA; registry/start.sh writes the file.
ENV SSL_CERT_FILE=/tls/ca-certificates.crt
WORKDIR /work
CMD ["bash"]
