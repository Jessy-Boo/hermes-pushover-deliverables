"""Pushover delivery adapter: severity-tiered cron delivery.

Design — why four platforms instead of one:

The gateway's cron delivery selector shows one checkbox per registered
platform. Pushover's priority scale maps onto distinct delivery intents —
silent status lines, normal reports, high-priority alerts and emergency
paging that repeats until acknowledged — and each intent wants its own
sound and home target. Registering one platform per severity turns that
scale into four first-class delivery targets (pushover-quiet,
pushover-normal, pushover-high, pushover-critical) that a cron job picks
with a plain ``deliver=pushover-high``.

Pushover is send-only: no inbound message surface exists, so no inbound
authorization policy applies and ``send()`` is the whole protocol surface.

Emergency pushes (priority 2) repeat every ``critical_retry_seconds`` until
``critical_expire_seconds`` elapses or the notification is acknowledged in
the Pushover app. The API response to a priority-2 send carries a
``receipt`` id; ``POST /1/receipts/<receipt>/cancel.json`` (with the app
token) is the only remote way to stop the repeats, so the id is surfaced in
send results wherever the caller can act on it.

Credentials come exclusively through Hermes's scoped secret route
(``get_scoped_secret``), which honours the active profile under a
multiplexed gateway. This module deliberately never reads ``os.environ``:
one process may be serving several profiles, and a bare environment read
could pick up another profile's key (catalog admission rule 11).

Behaviour knobs resolve in a fixed order — per-platform YAML extra
(``gateway.platforms.pushover-<severity>.extra.<key>``), then the plugin
settings form (``plugins.entries...settings.<key>``, see settings.py), then
the built-in severity default. Priorities themselves are not configurable:
the fixed per-severity mapping is the point of the four-platform design.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

try:
    import httpx

    HTTPX_AVAILABLE = True
except ImportError:  # httpx is a Hermes core dependency; missing only in dev checkouts
    HTTPX_AVAILABLE = False
    httpx = None  # type: ignore[assignment]

from gateway.config import Platform, PlatformConfig
from gateway.platforms._shared import (
    extra_or_secret,
    get_scoped_secret,
    seed_extra_from_env,
    send_error,
)
from gateway.platforms.base import BasePlatformAdapter, SendResult

from .settings import load_settings

logger = logging.getLogger(__name__)

API_URL = "https://api.pushover.net/1/messages.json"
MAX_MESSAGE_LENGTH = 1024  # Pushover message body limit
MAX_TITLE_LENGTH = 250

# severity -> (priority, sound). Fixed by design: the four platforms exist so
# each severity has its own name, sound and home target in the cron editor.
# An empty sound string means "omit the field", deferring to the account's
# per-priority default sound set in the Pushover dashboard.
SEVERITY_DEFAULTS: dict[str, dict[str, Any]] = {
    "quiet": {"priority": -1, "sound": "none"},
    "normal": {"priority": 0, "sound": ""},
    "high": {"priority": 1, "sound": ""},
    "critical": {"priority": 2, "sound": "siren"},
}

VALID_SEVERITIES = tuple(SEVERITY_DEFAULTS)


def _creds() -> tuple[str, str]:
    """(user_key, app_token) from Hermes's profile-scoped secret route only."""
    user = get_scoped_secret("PUSHOVER_USER_KEY", "").strip()
    token = get_scoped_secret("PUSHOVER_APP_TOKEN", "").strip()
    return user, token


def _creds_configured() -> bool:
    user, token = _creds()
    return bool(user) and bool(token)


def _extra_get(extra: Any, key: str) -> str:
    """Read a string knob from a platform's YAML ``extra`` mapping."""
    if isinstance(extra, dict):
        value = extra.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _severity_fields(
    severity: str,
    content: str,
    title: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the Pushover API field dict for one delivery.

    Knob order: platform YAML extra -> plugin settings (config_schema) ->
    built-in severity default. Priority stays pinned to the severity.
    """
    defaults = SEVERITY_DEFAULTS[severity]
    settings = load_settings()

    priority = int(defaults["priority"])
    sound = _extra_get(extra, "sound") or str(settings[f"sound_{severity}"]) or str(defaults["sound"])
    device = _extra_get(extra, "device") or str(settings["default_device"])

    fields: dict[str, Any] = {
        "priority": str(priority),
        "message": content[:MAX_MESSAGE_LENGTH],
    }
    if title:
        fields["title"] = title[:MAX_TITLE_LENGTH]
    if sound:
        fields["sound"] = sound
    if device:
        fields["device"] = device
    if priority == 2:
        # Priority 2 is an emergency push: the API requires a retry interval
        # and an expiry. Both are safety-relevant, so they are clamped to
        # Pushover's documented ranges regardless of misconfiguration.
        retry = max(30, min(int(_extra_get(extra, "critical_retry_seconds") or settings["critical_retry_seconds"] or 60), 10800))
        expire = max(60, min(int(_extra_get(extra, "critical_expire_seconds") or settings["critical_expire_seconds"] or 3600), 10800))
        fields["retry"] = str(retry)
        fields["expire"] = str(expire)
    return fields


def _resolve_severity(adapter_severity: str, chat_id: Optional[str]) -> str:
    """A chat_id that names a severity re-routes the send to that severity.

    Lets one registered variant serve every severity when a caller pins the
    target explicitly (``deliver=pushover-normal`` on any variant resolves
    identically); unknown ids keep the adapter's own severity.
    """
    token = (chat_id or "").strip().lower()
    return token if token in SEVERITY_DEFAULTS else adapter_severity


class PushoverAdapter(BasePlatformAdapter):
    """Send-only Pushover adapter for one severity variant."""

    MAX_MESSAGE_LENGTH = MAX_MESSAGE_LENGTH

    def __init__(self, config: PlatformConfig, severity: str):
        super().__init__(config=config, platform=Platform(f"pushover-{severity}"))
        self._severity = severity
        self._client: Optional["httpx.AsyncClient"] = None

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        if not HTTPX_AVAILABLE:
            logger.warning("[pushover-%s] httpx not installed", self._severity)
            return False
        if not _creds_configured():
            logger.warning(
                "[pushover-%s] PUSHOVER_USER_KEY / PUSHOVER_APP_TOKEN not configured",
                self._severity,
            )
            return False
        self._client = httpx.AsyncClient(timeout=15.0)
        self._mark_connected()
        logger.info("[pushover-%s] Connected (send-only delivery target)", self._severity)
        self._wire_plugin_handlers(None)
        return True

    async def disconnect(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
        self._mark_disconnected()
        logger.info("[pushover-%s] Disconnected", self._severity)

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> SendResult:
        if not self._client:
            return SendResult(success=False, error="HTTP client not initialized")
        severity = _resolve_severity(self._severity, chat_id)
        extra = getattr(self.config, "extra", None)
        title = (metadata or {}).get("title")
        if len(content) > MAX_MESSAGE_LENGTH:
            logger.warning(
                "[pushover-%s] truncating %d -> %d chars",
                self._severity,
                len(content),
                MAX_MESSAGE_LENGTH,
            )
        try:
            user, token = _creds()
            if not user or not token:
                return SendResult(success=False, error="Pushover credentials not configured")
            resp = await self._client.post(
                API_URL,
                data={"token": token, "user": user, **_severity_fields(severity, content, title, extra)},
            )
            if resp.status_code == 200:
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and body.get("status") == 1:
                    receipt = body.get("receipt") if severity == "critical" else None
                    if isinstance(receipt, str) and receipt:
                        # The Kanban notifier discards raw_response; retain a way
                        # to cancel an emergency push from the gateway log.
                        safe_receipt = receipt.replace(token, "[redacted]").replace(user, "[redacted]")
                        logger.info("[pushover-critical] emergency receipt: %s", safe_receipt)
                    else:
                        receipt = None
                    safe_response = {"receipt": receipt} if receipt else None
                    return SendResult(success=True, message_id=str(body.get("request") or ""), raw_response=safe_response)
                logger.warning("[pushover-%s] invalid or unsuccessful API response", self._severity)
                return SendResult(success=False, error="Pushover returned an invalid or unsuccessful response")
            logger.warning("[pushover-%s] send failed HTTP %d", self._severity, resp.status_code)
            return SendResult(success=False, error=f"Pushover HTTP {resp.status_code}")
        except Exception as exc:
            logger.error("[pushover-%s] send error: %s", self._severity, type(exc).__name__)
            return SendResult(success=False, error=f"Pushover send failed ({type(exc).__name__})")

    async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
        return {"name": chat_id or self._severity, "type": "dm"}


async def _standalone_send(
    pconfig,
    chat_id: str,
    message: str,
    *,
    thread_id: Optional[str] = None,
    media_files: Optional[list[str]] = None,
    force_document: bool = False,
) -> dict[str, Any]:
    """Out-of-process delivery for cron jobs that run apart from the gateway.

    ``thread_id``/``media_files``/``force_document`` are signature parity
    only: Pushover takes one image attachment through a separate message
    field, and the cron delivery path is text. File deliverables should go
    through the ``pushover_send_file`` tool instead.
    """
    if not HTTPX_AVAILABLE:
        return send_error("pushover standalone send: httpx not installed")
    if not _creds_configured():
        return send_error(
            "pushover standalone send: PUSHOVER_USER_KEY / PUSHOVER_APP_TOKEN not configured"
        )
    extra = getattr(pconfig, "extra", None) or {}
    severity = _resolve_severity(extra.get("severity", "normal"), chat_id)
    try:
        resp = await _post(API_URL, _severity_fields(severity, message, extra=extra))
    except Exception as exc:
        return send_error(f"pushover standalone send failed ({type(exc).__name__})")
    if resp.status_code != 200:
        return send_error(f"pushover HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("status") != 1:
        return send_error("pushover returned an invalid or unsuccessful response")
    result: dict[str, Any] = {
        "success": True,
        "platform": f"pushover-{severity}",
        "chat_id": severity,
    }
    if severity == "critical" and isinstance(body.get("receipt"), str) and body["receipt"]:
        receipt = body["receipt"]
        user, token = _creds()
        safe_receipt = receipt
        for secret in (token, user):
            if secret:
                safe_receipt = safe_receipt.replace(secret, "[redacted]")
        # Current cron callers may discard the returned result.
        logger.info("[pushover-critical] standalone emergency receipt: %s", safe_receipt)
        result["receipt"] = receipt
    return result


async def _post(url: str, fields: dict[str, Any], *, timeout: float = 15.0):
    """One POST to the Pushover API with the scoped credentials attached."""
    user, token = _creds()
    data = {"token": token, "user": user, **fields}
    async with httpx.AsyncClient(timeout=timeout) as client:
        return await client.post(url, data=data)


def check_requirements() -> bool:
    """PASSIVE probe: httpx importable + credentials visible (never installs)."""
    return HTTPX_AVAILABLE and _creds_configured()


def validate_config(config) -> bool:
    return _creds_configured()


def is_connected(config) -> bool:
    return _creds_configured()


def _make_env_enablement(severity: str):
    """Per-variant env_enablement_fn: seed creds + the variant's home target.

    The home channel defaults to the severity token itself so a bare
    ``deliver=pushover-high`` routes correctly; the per-variant env var
    (declared in optional_env) overrides it.
    """

    def env_enablement() -> dict | None:
        if not _creds_configured():
            return None
        seed = seed_extra_from_env(
            (),
            home_env=f"PUSHOVER_{severity.upper()}_HOME_CHANNEL",
            home_default=severity,
        )
        return {"user_key": _creds()[0], "app_token": _creds()[1], "severity": severity, **seed}

    return env_enablement


def _make_factory(severity: str):
    return lambda cfg: PushoverAdapter(cfg, severity)


_HINT = (
    "You are delivering via Pushover push notifications (send-only; the user cannot reply here). "
    "Keep reports concise — Pushover shows 1024 characters per message. "
    "Plain text; use short scannable markers (✅/🔴/🟡)."
)


def register(ctx) -> None:
    """Plugin entry point: register one platform per severity variant."""
    common = dict(
        dashboard_description="Pushover push notifications as a cron delivery target (send-only).",
        check_fn=check_requirements,
        validate_config=validate_config,
        is_connected=is_connected,
        required_env=["PUSHOVER_USER_KEY", "PUSHOVER_APP_TOKEN"],
        install_hint="httpx is already a Hermes dependency",
        standalone_sender_fn=_standalone_send,
        max_message_length=MAX_MESSAGE_LENGTH,
        pii_safe=True,
        platform_hint=_HINT,
    )
    presets = [
        ("quiet", "Pushover (quiet)", "🔕", "PUSHOVER_QUIET_HOME_CHANNEL"),
        ("normal", "Pushover (normal)", "🔔", "PUSHOVER_NORMAL_HOME_CHANNEL"),
        ("high", "Pushover (high)", "📣", "PUSHOVER_HIGH_HOME_CHANNEL"),
        ("critical", "Pushover (critical)", "🚨", "PUSHOVER_CRITICAL_HOME_CHANNEL"),
    ]
    for severity, label, emoji, home_var in presets:
        ctx.register_platform(
            name=f"pushover-{severity}",
            label=label,
            adapter_factory=_make_factory(severity),
            env_enablement_fn=_make_env_enablement(severity),
            cron_deliver_env_var=home_var,
            emoji=emoji,
            **common,
        )
