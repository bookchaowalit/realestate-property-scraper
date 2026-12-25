"""Opt-in Sentry for scheduled runs and the co-agent LINE bot.

Off unless ``SENTRY_DSN`` is set and ``sentry_sdk`` is importable. The runner isolates
each listing type and records a failure (exit code 1) instead of raising, so without this a
failing scheduled run only shows up in the cron log. :func:`report_failures` sends one
event per failed type carrying only its name and the exception class. The bot
(``property.coagent.line_bot``) reports a failed event or reply the same way.

``sentry_sdk.init`` also installs the excepthook, so an uncaught crash is reported too.
Such an event must not carry page content, listing data, tokens or personal data, so
init turns off local variables and request bodies, and :func:`scrub_event` drops frame
variables, exception messages, request data, breadcrumbs and extras from every event
(only exception types, function names and tags remain). ``send_default_pii`` is off.

Log text is free text (URLs with query strings, page data, tokens), so it never becomes
an event or a breadcrumb: init installs the logging integration with every level off
(and stays off if that integration cannot be loaded), and :func:`scrub_event` drops
``logentry`` and any ``message`` that is not the exact :func:`report_failures` format.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Mapping
from importlib import import_module
from types import ModuleType
from typing import Any

log = logging.getLogger(__name__)

_DROPPED_EVENT_KEYS = (
    "request",
    "breadcrumbs",
    "extra",
    "user",
    "contexts",
    "logentry",
)
# The only message this module sends: report_failures'
# "job <name> failed: <ExceptionClass>", where the runner records
# ``type(exc).__name__`` as the error. Any other message is dropped.
_REPORTED_MESSAGE = re.compile(
    r"job (?:[A-Za-z0-9_.-]{1,64}|\?) failed: [A-Za-z_][A-Za-z0-9_]{0,63}"
)


def _strip_frames(container: Any) -> None:
    stacktrace = container.get("stacktrace") if isinstance(container, dict) else None
    frames = stacktrace.get("frames") if isinstance(stacktrace, dict) else None
    for frame in frames if isinstance(frames, list) else []:
        if isinstance(frame, dict):
            for key in ("vars", "pre_context", "context_line", "post_context"):
                frame.pop(key, None)


def scrub_event(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
    """``before_send``: keep exception types, frames' locations and tags; drop the rest."""
    for key in _DROPPED_EVENT_KEYS:
        event.pop(key, None)
    message = event.get("message")
    if not (isinstance(message, str) and _REPORTED_MESSAGE.fullmatch(message)):
        event.pop("message", None)
    for section in ("exception", "threads"):
        block = event.get(section)
        values = block.get("values") if isinstance(block, dict) else None
        for value in values if isinstance(values, list) else []:
            if not isinstance(value, dict):
                continue
            if section == "exception":
                value["value"] = ""
            _strip_frames(value)
    return event


def init_sentry(component: str) -> ModuleType | None:
    """Initialise Sentry for one run; return the SDK, or None when it is off."""
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return None
    try:
        sdk = import_module("sentry_sdk")
        logging_module = import_module("sentry_sdk.integrations.logging")
    except ImportError:
        return None
    try:
        sdk.init(
            dsn=dsn,
            environment=os.environ.get("SENTRY_ENVIRONMENT", "local"),
            send_default_pii=False,
            include_local_variables=False,
            max_request_body_size="never",
            before_send=scrub_event,
            # None, not 0.0: with a rate set, a request carrying a sampled trace header
            # still sends a transaction (URL, query string), which skips before_send.
            traces_sample_rate=None,
            # No log record becomes an event, a breadcrumb or a Sentry log.
            integrations=[
                logging_module.LoggingIntegration(
                    level=None, event_level=None, sentry_logs_level=None
                )
            ],
        )
    except ValueError:  # BadDsn; its text can hold the DSN, so it is not logged
        log.warning("SENTRY_DSN is not valid: error reporting is off")
        return None
    sdk.set_tag("component", component)
    return sdk


def report_failures(
    sdk: ModuleType | None, results: Iterable[Mapping[str, Any]], flush: bool = True
) -> int:
    """Send one ``error`` event per result row with an ``error`` key; return how many.

    ``flush`` waits for delivery, for a run about to exit; a server passes ``False``.
    """
    if sdk is None:
        return 0
    sent = 0
    for result in results:
        error = result.get("error")
        if not error:
            continue
        sdk.capture_message(
            f"job {result.get('job', '?')} failed: {error}", level="error"
        )
        sent += 1
    if sent and flush:
        sdk.flush(timeout=5)
    return sent
