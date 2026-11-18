"""hermes-pushover-deliverables: severity-tiered Pushover delivery + file attachments.

Import-light on purpose: ``kind: platform`` plugins are deferred, so the
adapter (and its gateway imports) only load when a delivery path first asks
for one of the pushover-* platforms. The agent tool lives in ``tools.py``
and is registered eagerly in every process via ``provides_tools``.
"""


def register(ctx) -> None:
    """Plugin entry point — registers the four severity-tiered platforms."""
    from .adapter import register as _register_adapter

    _register_adapter(ctx)
