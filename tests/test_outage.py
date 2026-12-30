"""One sentence for each way a connection fails."""

import httpx
import pytest
import urllib3

from ci_doctor.lib.outage import outage


@pytest.mark.parametrize(
    ("err", "kind", "said"),
    [
        (httpx.ConnectError("[Errno -2] Name or service not known"), "address", "Can't reach x.test."),
        (httpx.ProxyError("403 Forbidden"), "address", "HTTPS_PROXY"),
        (httpx.ConnectTimeout(""), "silent", "isn't answering"),
        (urllib3.exceptions.ProtocolError("Read timed out."), "silent", "isn't answering"),
        (urllib3.exceptions.ResponseError("too many 503 error responses"), "server", "a problem right now"),
        (httpx.ConnectError("[SSL] self-signed certificate"), "certificate", "REQUESTS_CA_BUNDLE"),
        (httpx.ConnectError("certificate is not valid for 'x.test'"), "address", "is for another name"),
        (httpx.LocalProtocolError("Illegal header value b'Bearer s3cret'"), "request", "stray characters"),
    ],
)
def test_each_failure_says_what_to_do(caplog, err, kind, said):
    """The library's words go to the debug log only, and a quoted token to neither."""
    with caplog.at_level("DEBUG", logger="ci_doctor.network"):
        found = outage(err, "x.test")
    assert found.kind == kind and said in found.text
    assert "s3cret" not in found.text + caplog.text
