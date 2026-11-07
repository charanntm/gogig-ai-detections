"""Slack alerts for the worker, so an unattended laptop can tell someone.

Why not app/services/slack_alert.py: that module imports app.core.settings,
which requires DB_URL and JWT_SECRET. The worker deliberately holds neither, so
reusing it would drag a database credential onto the laptop. The Block Kit
payload here mirrors it exactly instead, so an alert from the worker looks the
same in the channel as one from the service or from gogig-detections — same
webhook, same shape.

Two rules keep a long outage from flooding the channel:

  * a problem alerts only after it has happened `alert_after_failures` times in
    a row — one failed poll on a flaky home wifi is not worth a notification;
  * after that it repeats at most once per `alert_cooldown_minutes`.

And a recovery alert is sent only when a problem of that kind was actually
announced, so the channel is never left believing the worker is still down.

Best-effort throughout: every exception is swallowed. An alert that could not
be delivered must never take down the worker that was trying to report.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone

import httpx

from app.worker.settings import settings

logger = logging.getLogger("worker.alerting")

# Local/dev/test runs never alert. Mirrors gogig-ai-detections'
# slack_alert._NON_ALERTING_ENVS and gogig-detections' own list. Note the
# default is "production": a laptop with nothing set DOES alert, which is the
# point of it being there.
_NON_ALERTING_ENVS = {"local", "development", "dev", "test"}

# Slack caps a section block's text at 3000 characters.
_ERROR_BLOCK_LIMIT = 2800

_DANGER = "#E01E5A"
_GOOD = "#2EB67D"

_lock = threading.Lock()
# kind -> consecutive failures seen
_streaks: dict[str, int] = {}
# kind -> monotonic time of the last alert we actually sent
_last_sent: dict[str, float] = {}


def _environment() -> str:
    return (
        os.environ.get("DEPLOYMENT_ENV")
        or os.environ.get("ENVIRONMENT")
        or os.environ.get("ENV")
        or "production"
    ).lower()


def _truncate(text: str, limit: int = _ERROR_BLOCK_LIMIT) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n… (truncated)"


def _payload(title: str, source: str, body: str, context: dict, colour: str) -> dict:
    fields = [
        {"type": "mrkdwn", "text": f"*Source:*\n{source}"},
        {"type": "mrkdwn", "text": f"*Environment:*\n{_environment()}"},
        {"type": "mrkdwn", "text": f"*Worker:*\n{settings.worker_name}"},
    ]
    for key, value in context.items():
        if value in (None, ""):
            continue
        if len(fields) >= 10:
            break
        fields.append({"type": "mrkdwn", "text": f"*{key}:*\n{value}"})

    return {
        "attachments": [{
            "color": colour,
            "blocks": [
                {"type": "header",
                 "text": {"type": "plain_text", "text": title, "emoji": True}},
                {"type": "section", "fields": fields},
                {"type": "section",
                 "text": {"type": "mrkdwn", "text": f"*Detail:*\n```{_truncate(body)}```"}},
                {"type": "context",
                 "elements": [{"type": "mrkdwn",
                               "text": f"🕒 {datetime.now(timezone.utc).isoformat()}"}]},
            ],
        }],
    }


def _post(payload: dict) -> bool:
    if _environment() in _NON_ALERTING_ENVS:
        logger.debug("not alerting in env=%s", _environment())
        return False
    if not settings.slack_webhook_url:
        logger.debug("no webhook configured, not alerting")
        return False
    try:
        response = httpx.post(settings.slack_webhook_url, json=payload, timeout=10)
        if response.status_code >= 300:
            logger.warning("slack returned %s: %s", response.status_code,
                           response.text[:200])
            return False
        return True
    except Exception as e:  # noqa: BLE001 — an alert must never break the worker
        logger.warning("could not send the slack alert: %s", e)
        return False


def failure(kind: str, message: str, **context) -> None:
    """Record a failure of `kind`, alerting once it has repeated enough.

    `kind` groups what counts as "the same problem" — "poll" for the
    gogig-detections API, "model" for Ollama — so one being down does not reset
    the other's streak.
    """
    with _lock:
        _streaks[kind] = streak = _streaks.get(kind, 0) + 1
        threshold = settings.alert_after_failures
        if streak < threshold:
            logger.debug("%s failure %d/%d, not alerting yet", kind, streak, threshold)
            return
        last = _last_sent.get(kind)
        cooldown = settings.alert_cooldown_minutes * 60
        if last is not None and (time.monotonic() - last) < cooldown:
            logger.debug("%s still failing (%d in a row), within the alert cooldown",
                         kind, streak)
            return
        _last_sent[kind] = time.monotonic()

    sent = _post(_payload(
        f"🚨 AI worker: {kind} failing",
        f"app/worker ({kind})",
        message,
        {"Consecutive failures": streak, **context},
        _DANGER,
    ))
    logger.error("%s has failed %d time(s) in a row%s", kind, streak,
                 " — alerted" if sent else "")


def recovery(kind: str, message: str = "") -> None:
    """Clear `kind`'s streak, and announce it only if a problem was announced.

    Without the second half, a blip that never alerted would still post a
    "recovered" message for something the channel never heard about.
    """
    with _lock:
        streak = _streaks.pop(kind, 0)
        announced = _last_sent.pop(kind, None) is not None

    if not announced:
        if streak:
            logger.info("%s recovered after %d failure(s) (never alerted)", kind, streak)
        return

    _post(_payload(
        f"✅ AI worker: {kind} recovered",
        f"app/worker ({kind})",
        message or f"{kind} is working again after {streak} consecutive failure(s).",
        {"Failures before recovery": streak},
        _GOOD,
    ))
    logger.info("%s recovered after %d failure(s) — alerted", kind, streak)


def fatal(kind: str, message: str, **context) -> None:
    """Alert immediately, no streak and no cooldown.

    For the preflight: the worker is about to exit, so there is no second
    occurrence coming to cross a threshold. A laptop that reboots into a bad
    config would otherwise fail silently forever.
    """
    with _lock:
        _last_sent[kind] = time.monotonic()
    sent = _post(_payload(
        f"🚨 AI worker will not start: {kind}",
        f"app/worker ({kind})",
        message,
        context,
        _DANGER,
    ))
    logger.error("%s: %s%s", kind, message, " — alerted" if sent else "")


def reset() -> None:
    """Drop all state. For tests."""
    with _lock:
        _streaks.clear()
        _last_sent.clear()
