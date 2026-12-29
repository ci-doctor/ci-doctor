# syntax=docker/dockerfile:1
# Two images: the shell (also the internal registry), and the proxy that is a network's only way out.

FROM alpine:3 AS proxy
RUN apk add --no-cache squid
COPY sandbox/squid.conf /etc/squid/squid.conf
COPY sandbox/allow /etc/squid/allow
USER squid
CMD ["squid", "-N", "-f", "/etc/squid/squid.conf"]

FROM python:3.13-slim AS shell
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git less openssl \
    && rm -rf /var/lib/apt/lists/*
# A throwaway certificate for registry.internal, trusted like a company's own CA. Made here, never shared.
RUN mkdir /tls && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=ci-doctor sandbox" \
        -addext "subjectAltName=DNS:registry.internal" -keyout /tls/key.pem -out /tls/cert.pem \
    && chmod 644 /tls/key.pem \
    && cp /tls/cert.pem /usr/local/share/ca-certificates/sandbox.crt && update-ca-certificates
COPY . /src
RUN --mount=type=cache,target=/root/.cache/pip pip install --root-user-action=ignore /src
RUN useradd --create-home dev && install -d -o dev /registry /work
USER dev
# The internal registry: the official matchers, also committed so they can be read over git.
RUN ci-doctor registry mirror official /registry && rm -rf ~/.cache \
    && git config --global user.name sandbox && git config --global user.email sandbox@registry.internal \
    && git config --global init.defaultBranch main \
    && git -C /registry init -q && git -C /registry add -A && git -C /registry commit -qm "official matchers" \
    && git -C /work init -q
COPY sandbox/registry.py sandbox/check.sh /sandbox/
COPY sandbox/failed.log /work/
# What an admin sets for a company CA. HTTPS_PROXY comes from compose.yml.
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
WORKDIR /work
CMD ["bash"]
