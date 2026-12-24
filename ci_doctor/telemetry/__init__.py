"""Anonymous usage events from the MCP server, sent only with a person's consent (invariant #13).

`client` is the one module that imports PostHog, and only once someone has said yes.
"""

#: The version of the event list a yes covers. Raise it when a new *kind* of data is sent:
#: a yes saved by `telemetry on` names the version, so everyone is asked again.
TELEMETRY_CONTRACT_VERSION = 2
