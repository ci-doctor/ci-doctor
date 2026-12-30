"""What to tell someone whose connection failed, instead of the network library's words."""

import logging
from typing import Literal, NamedTuple

import httpx

log = logging.getLogger("ci_doctor.network")


class Outage(NamedTuple):
    """Why a host gave no answer.

    Attributes:
        kind: `address` when it is probably wrong, `certificate` when it isn't trusted, `silent` on
            a timeout, `server` on its own error, `request` when nothing could be sent.
        text: What happened and what to do. Names the host only: a full address can hold a secret.
    """

    kind: Literal["address", "certificate", "silent", "server", "request"]
    text: str


def outage(err: Exception, host: str) -> Outage:
    """Explain a failed connection; the original error goes to the debug log.

    Args:
        err: What the HTTP library raised: httpx, or urllib3 under dulwich.
        host: The host asked.

    Returns:
        The kind of failure, and a sentence for the user.
    """
    if isinstance(err, httpx.LocalProtocolError):  # its message quotes the header, which can be the token
        return Outage(
            "request", f"The request to {host} can't be sent. Check the token for stray characters."
        )
    words = str(err)
    log.debug(f"{host}: {type(err).__name__}: {words}")
    if "not valid for" in words:
        return Outage("address", f"The certificate of {host} is for another name. Check the address.")
    if "certificate" in words.lower():
        return Outage(
            "certificate",
            f"The certificate of {host} isn't trusted. Set REQUESTS_CA_BUNDLE to your company's certificates.",
        )
    if "error responses" in words:  # urllib3, on a 5xx
        return Outage("server", server_error(host))
    if isinstance(err, httpx.TimeoutException) or "timed out" in words:
        return Outage("silent", f"{host} isn't answering. Check your VPN, or try again in a few minutes.")
    return Outage("address", f"Can't reach {host}. Check the address, your VPN or HTTPS_PROXY.")


def server_error(host: str, detail: str = "") -> str:
    """The sentence for a server that answered with a 5xx.

    Args:
        host: The host, or whose service it is.
        detail: The status, if known.

    Returns:
        The sentence.
    """
    return f"{host} has a problem right now{f' ({detail})' if detail else ''}. Try again in a few minutes."
