"""Base for every config model."""

from pydantic import BaseModel, ConfigDict

#: An address, and a name that ends up inside one: the cloud SDKs build their host from it.
ADDRESS = r"^https?://"
HOST_PART = r"^[a-z0-9-]+$"


class Strict(BaseModel):
    """Base for every config section: unknown keys raise instead of being ignored."""

    model_config = ConfigDict(extra="forbid")
