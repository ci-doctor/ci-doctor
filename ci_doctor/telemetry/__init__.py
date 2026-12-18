"""Anonymous usage events, sent only with a person's consent (invariant #13).

`events` is the contract, `consent` the decision, and `client` the one module that imports
PostHog, and only once the decision is yes. From ci-doctor it imports only `core.models`,
for the enums an event reuses, so any package may use it.
"""
