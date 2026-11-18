"""Plugin settings reader.

Settings live under ``plugins.entries.hermes-pushover-deliverables.settings``
in config.yaml — the same keys ``config_schema`` in plugin.yaml renders as
the form in the Desktop app's Plugins settings, and the same keys
``hermes config set plugins.entries...settings.<key>`` writes.

Values are read through Hermes's own config loader (``load_config_readonly``)
so profile resolution and locking stay with Hermes; this module never parses
config.yaml or .env directly.
"""

PLUGIN_ID = "hermes-pushover-deliverables"

# Schema defaults, mirrored from plugin.yaml. load_settings() merges user
# values over these, so callers always see every knob.
DEFAULTS: dict[str, object] = {
    "send_timeout_seconds": 30,
    "critical_retry_seconds": 60,
    "critical_expire_seconds": 3600,
    "default_device": "",
    "sound_quiet": "",
    "sound_normal": "",
    "sound_high": "",
    "sound_critical": "",
}


def load_settings() -> dict[str, object]:
    """User settings merged over DEFAULTS.

    Fails closed to the defaults: settings are optional behaviour tuning, and
    the reader runs in CLI and cron processes where the full config stack may
    not be initialised.
    """
    merged: dict[str, object] = dict(DEFAULTS)
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
        settings = (
            ((config.get("plugins") or {}).get("entries") or {})
            .get(PLUGIN_ID, {})
            .get("settings")
        ) or {}
    except Exception:  # no config stack in this process — defaults are fine
        return merged
    for key in DEFAULTS:
        value = settings.get(key)
        if value not in (None, ""):
            merged[key] = value
    return merged
