"""Base for every config model."""

from typing import Annotated
from urllib.parse import urlsplit

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

#: An address, and a name that ends up inside one: the cloud SDKs build their host from it.
ADDRESS = r"^https?://"
HOST_PART = r"^[a-z0-9-]+$"


def _usable(address: str) -> str:
    """Refuse here what the HTTP library would refuse at the first request."""
    try:
        if httpx.URL(address).host and urlsplit(address).port != 0:
            return address
    except (httpx.InvalidURL, ValueError):
        pass
    raise ValueError(
        "not a web address, such as https://git.example.com"
    )  # without it: it can hold a password


WebAddress = Annotated[str, Field(pattern=ADDRESS), AfterValidator(_usable)]


class Strict(BaseModel):
    """Base for every config section: unknown keys raise instead of being ignored."""

    model_config = ConfigDict(extra="forbid")
