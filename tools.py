"""Agent tool: deliver files as real Pushover image attachments.

Registered in every Hermes process (CLI and TUI included) via
``provides_tools`` in plugin.yaml, while the gateway adapter stays deferred.
This is the "deliverables" half of the plugin: image-generation jobs, chart
renders and report exports go to the phone as actual attachments rather than
a bare URL the device has to fetch separately.

Pushover accepts exactly one image per message: png, jpeg or gif, at most
5,242,880 bytes (5.0 MB), uploaded as a multipart ``attachment`` field on the
same messages.json endpoint used for text sends. The file's bytes are
sniffed rather than trusted from the extension, so a mislabelled file is
rejected with a specific, actionable error.

Credentials come from ``agent.secret_scope.get_secret`` — the same scoped
route the adapter uses, honouring the active profile. This module never
reads ``os.environ`` or any .env file (catalog admission rule 11).
"""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any, Optional

import httpx

from agent.secret_scope import get_secret

from .settings import load_settings

logger = logging.getLogger(__name__)

TOOLSET = "pushover_deliverables"

API_URL = "https://api.pushover.net/1/messages.json"
MAX_MESSAGE_LENGTH = 1024
MAX_TITLE_LENGTH = 250
MAX_ATTACHMENT_BYTES = 5_242_880  # Pushover attachment limit (5.0 MiB)

SEND_FILE_SCHEMA = {
    "name": "pushover_send_file",
    "description": (
        "Deliver a finished file to the user's phone as a Pushover push notification "
        "with a real image attachment (Pushover accepts png/jpeg/gif only, 5.0 MB "
        "limit). Use for deliverables: generated images, rendered reports, charts, "
        "photos. Returns the Pushover request id; at emergency priority it also "
        "returns the receipt id needed to cancel the repeating alert."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Absolute path of the image file to attach.",
            },
            "message": {
                "type": "string",
                "description": "Message body shown with the attachment (1024 characters max).",
            },
            "title": {
                "type": "string",
                "description": "Notification title (250 characters max). Optional.",
            },
            "priority": {
                "type": "integer",
                "enum": [-1, 0, 1, 2],
                "description": "Pushover priority: -1 quiet, 0 normal, 1 high, 2 emergency (repeats until acknowledged). Default 0.",
            },
            "sound": {
                "type": "string",
                "description": "Pushover sound name; omit for the account default.",
            },
            "device": {
                "type": "string",
                "description": "Deliver to one named device instead of all devices. Optional.",
            },
        },
        "required": ["file_path", "message"],
    },
}


def _fail(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


def _sniff_image_mime(path: pathlib.Path) -> str:
    """Content-sniff the image type; Pushover accepts png, jpeg and gif."""
    with path.open("rb") as handle:
        header = handle.read(12)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def validate_attachment(path_str: str) -> tuple[pathlib.Path, str]:
    """(path, mime) for a deliverable image; ValueError with a caller-facing reason.

    Checks existence, the 5.0 MB Pushover limit, and that the content really
    is an accepted image type — by magic bytes, not by file extension.
    """
    path = pathlib.Path(path_str).expanduser()
    if not path.is_file():
        raise ValueError(f"file not found: {path}")
    size = path.stat().st_size
    if size > MAX_ATTACHMENT_BYTES:
        raise ValueError(
            f"file is {size:,} bytes; Pushover accepts at most {MAX_ATTACHMENT_BYTES:,} (5.0 MB) — "
            "resize or re-encode before sending"
        )
    if size == 0:
        raise ValueError(f"file is empty: {path}")
    mime = _sniff_image_mime(path)
    if not mime:
        raise ValueError(
            "Pushover attachments are images only (png, jpeg or gif); "
            f"{path.name} is not one of those formats"
        )
    return path, mime


def send_file(args: dict, **_kw) -> str:
    """Handler for pushover_send_file: one multipart POST to messages.json."""
    try:
        file_arg = args["file_path"]
        message = str(args["message"]).strip()
    except (KeyError, TypeError) as exc:
        return _fail(f"missing argument: {exc}")
    if not message:
        return _fail("message is required")
    message = message[:MAX_MESSAGE_LENGTH]

    try:
        path, mime = validate_attachment(str(file_arg))
    except ValueError as exc:
        return _fail(str(exc))

    # Validate every caller-supplied argument before touching the credential
    # route, so a bad argument reports itself instead of being masked by a
    # missing-credentials error.
    priority: Optional[int] = args.get("priority")
    try:
        priority = int(priority) if priority is not None else 0
    except (TypeError, ValueError):
        return _fail(f"priority must be one of -1, 0, 1, 2 (got {priority!r})")
    if priority not in (-1, 0, 1, 2):
        return _fail(f"priority must be one of -1, 0, 1, 2 (got {priority})")

    user = get_secret("PUSHOVER_USER_KEY", "").strip()
    token = get_secret("PUSHOVER_APP_TOKEN", "").strip()
    if not (user and token):
        return _fail(
            "PUSHOVER_USER_KEY / PUSHOVER_APP_TOKEN are not configured — "
            "set them in the Desktop plugin settings or with `hermes config`"
        )

    fields: dict[str, Any] = {
        "token": token,
        "user": user,
        "message": message,
        "priority": str(priority),
    }
    title = str(args.get("title") or "").strip()
    if title:
        fields["title"] = title[:MAX_TITLE_LENGTH]
    sound = str(args.get("sound") or "").strip()
    if sound:
        fields["sound"] = sound
    device = str(args.get("device") or "").strip() or str(load_settings()["default_device"])
    if device:
        fields["device"] = device
    if priority == 2:
        settings = load_settings()
        fields["retry"] = str(settings["critical_retry_seconds"])
        fields["expire"] = str(settings["critical_expire_seconds"])

    settings = load_settings()
    try:
        with httpx.Client(timeout=float(settings["send_timeout_seconds"])) as client:
            resp = client.post(
                API_URL,
                data=fields,
                files={"attachment": (path.name, path.read_bytes(), mime)},
            )
    except Exception as exc:
        logger.error("[pushover_send_file] request failed: %s", type(exc).__name__)
        return _fail(f"pushover request failed ({type(exc).__name__})")

    if resp.status_code != 200:
        return _fail(f"pushover HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("status") != 1:
        return _fail("pushover returned an invalid or unsuccessful response")
    result: dict[str, Any] = {
        "ok": True,
        "request_id": str(body.get("request") or ""),
        "bytes_sent": path.stat().st_size,
        "mime": mime,
    }
    if priority == 2 and body.get("receipt"):
        result["receipt"] = body["receipt"]
        result["receipt_note"] = (
            "emergency push repeats until acknowledged or expired; cancel with "
            f"POST /1/receipts/{body['receipt']}/cancel.json (token auth)"
        )
    return json.dumps(result, ensure_ascii=False)


def register_tools(ctx) -> None:
    """Entry point for provides_tools: called in every Hermes process."""
    ctx.register_tool(
        name=SEND_FILE_SCHEMA["name"],
        toolset=TOOLSET,
        schema=SEND_FILE_SCHEMA,
        handler=send_file,
        description=SEND_FILE_SCHEMA["description"],
        emoji="📦",
    )
