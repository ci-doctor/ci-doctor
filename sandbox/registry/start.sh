#!/bin/sh
# Make a certificate for this run, share only what to trust, then serve. The key never leaves this container.
set -eu
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=ci-doctor sandbox" \
  -addext "subjectAltName=DNS:registry.internal" -keyout ~/key.pem -out ~/cert.pem 2>/dev/null
cat /etc/ssl/certs/ca-certificates.crt ~/cert.pem >/tls/ca-certificates.crt
exec python /opt/registry/server.py
