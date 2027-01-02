"""Base for every config model."""

from typing import Annotated
from urllib.parse import urlsplit

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

#: An address, and a name that ends up inside one: the cloud SDKs build their host from it.
ADDRESS = r"^https?://"
HOST_PART = r"^[a-z0-9-]+$"
#: `core.models.Phase`, which config may not import.
PHASE = r"^(provision|prepare|fetch|script|post|unknown)$"
NOT_AN_ADDRESS = "not a web address, such as https://git.example.com"


def web_address(address: str) -> str:
    """The address, unless the HTTP library would refuse it at the first request.

    Raises:
        ValueError: If it would. Without the address, which can hold a password.
    """
    try:
        fits = not any(c.isspace() for c in address) and urlsplit(address).port != 0
        if fits and httpx.URL(address).host:
            return address
    except (httpx.InvalidURL, ValueError):
        pass
    raise ValueError(NOT_AN_ADDRESS)


WebAddress = Annotated[str, Field(pattern=ADDRESS), AfterValidator(web_address)]


class Strict(BaseModel):
    """Base for every config section: unknown keys raise instead of being ignored."""

    model_config = ConfigDict(extra="forbid")
