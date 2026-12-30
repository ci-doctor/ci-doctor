"""Which certificates an HTTPS connection trusts."""

import ssl
from collections.abc import Mapping
from pathlib import Path


def tls_verify(ca_bundle: str | None, verify_ssl: bool, environ: Mapping[str, str]) -> ssl.SSLContext | bool:
    """The `verify=` value for a provider's endpoint, or for a registry.

    httpx ignores `REQUESTS_CA_BUNDLE`, which the docs say is honoured, so it is read
    here. httpx reads `SSL_CERT_FILE` and `SSL_CERT_DIR` itself.

    Args:
        ca_bundle: `<vendor>.ca_bundle` from the config; None for a registry, which has no such key.
        verify_ssl: `<vendor>.verify_ssl` from the config.
        environ: The environment to read the CA variables from.

    Returns:
        False, True (system roots), or a context trusting the bundle file or directory.

    Raises:
        ValueError: If the CA bundle cannot be read.
    """
    if ca_bundle:
        path = ca_bundle
    elif not verify_ssl:
        return False
    else:
        path = environ.get("REQUESTS_CA_BUNDLE") or environ.get("CURL_CA_BUNDLE") or ""
        if not path:
            return True
    try:
        if Path(path).is_dir():
            return ssl.create_default_context(capath=path)
        return ssl.create_default_context(cafile=path)
    except (OSError, ssl.SSLError) as err:
        raise ValueError(f"CA bundle {path} cannot be read: {err}") from None
