"""What to tell someone whose connection failed, instead of the network library's words."""

import logging
from typing import NamedTuple

import httpx

log = logging.getLogger("ci_doctor.network")


class Outage(NamedTuple):
    """Why a host gave no answer.

    Attributes:
        unreachable: Whether another address, or a copy of what is there, could help.
        text: What happened and what to do. Names the host only: a full address can hold a secret.
    """

    unreachable: bool
    text: str


def outage(err: Exception, host: str) -> Outage:
    """Explain a failed connection; the original error goes to the debug log.

    Args:
        err: What the HTTP library raised: httpx, or urllib3 under dulwich.
        host: The host asked.

    Returns:
        A sentence for the user, and whether the host is out of reach.
    """
    # The first one's message quotes the header, which can be the token.
    if isinstance(err, (httpx.LocalProtocolError, UnicodeEncodeError)):
        return Outage(False, f"The request to {host} can't be sent. Check the token for stray characters.")
    words = str(err)
    log.debug(f"{host}: {type(err).__name__}: {words}")
    if "certificate verify failed" in words:  # OpenSSL's words; "certificate" alone can be in the URL
        if "not valid for" in words:
            return Outage(True, f"The certificate of {host} is for another name. Check the address.")
        if "has expired" in words:
            return Outage(False, f"The certificate of {host} has expired. Its owner has to renew it.")
        fix = "Set REQUESTS_CA_BUNDLE to your company's certificates."
        return Outage(False, f"The certificate of {host} isn't trusted. {fix}")
    if "error responses" in words:  # urllib3, on a 5xx
        return Outage(False, server_error(host))
    if isinstance(err, httpx.TimeoutException) or "timed out" in words:
        return Outage(True, f"{host} isn't answering. Check your VPN, or try again in a few minutes.")
    return Outage(True, f"Can't reach {host}. Check the address, your VPN or HTTPS_PROXY.")


def server_error(host: str, detail: str = "") -> str:
    """The sentence for a server that answered with a 5xx.

    Args:
        host: The host, or whose service it is.
        detail: The status, if known.

    Returns:
        The sentence.
    """
    return f"{host} has a problem right now{f' ({detail})' if detail else ''}. Try again in a few minutes."
