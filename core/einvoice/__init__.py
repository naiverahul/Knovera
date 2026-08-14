"""E-invoicing: turn a Bill into an IRP payload and talk to the portal.

Nothing in here touches the network except the provider modules, so the payload
builder can be unit tested on its own.
"""
from .payload import SCHEMA_VERSION, build_payload, preflight  # noqa: F401
