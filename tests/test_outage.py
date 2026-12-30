"""One sentence for each way a connection fails."""

import httpx
import pytest
import urllib3

from ci_doctor.lib.outage import outage

VERIFY = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"


@pytest.mark.parametrize(
    ("err", "unreachable", "said"),
    [
        (httpx.ConnectError("[Errno -2] Name or service not known"), True, "Can't reach x.test."),
        (httpx.ProxyError("403 Forbidden"), True, "HTTPS_PROXY"),
        (httpx.ConnectTimeout(""), True, "isn't answering"),
        (urllib3.exceptions.ProtocolError("Read timed out."), True, "isn't answering"),
        (urllib3.exceptions.ResponseError("too many 503 error responses"), False, "a problem right now"),
        (httpx.ConnectError(f"{VERIFY}: self-signed certificate (_ssl.c:1033)"), False, "REQUESTS_CA_BUNDLE"),
        (httpx.ConnectError(f"{VERIFY}: certificate has expired (_ssl.c:1033)"), False, "has expired"),
        (
            httpx.ConnectError(f"{VERIFY}: Hostname mismatch, certificate is not valid for 'x.test'."),
            True,
            "is for another name",
        ),
        (
            urllib3.exceptions.MaxRetryError(None, "/org/certificate-matchers", "Connection refused"),  # type: ignore[arg-type]
            True,
            "Can't reach x.test.",
        ),
        (httpx.LocalProtocolError("Illegal header value b'Bearer s3cret'"), False, "stray characters"),
    ],
)
def test_each_failure_says_what_to_do(caplog, err, unreachable, said):
    """The library's words go to the debug log only, and a quoted token to neither."""
    with caplog.at_level("DEBUG", logger="ci_doctor.network"):
        found = outage(err, "x.test")
    assert found.unreachable is unreachable and said in found.text
    assert "s3cret" not in found.text + caplog.text
