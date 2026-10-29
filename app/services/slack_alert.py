"""Slack alerts — Block Kit formatted, mirroring gogig-detections'
app/utils/slack_alert.py so an alert from either service looks the same in
the channel. Shares the same env var (UNHANDLED_SLACK_WEBHOOK_URL / here,
settings.slack_webhook_url) on purpose, so both services' alerts land in the
same place.

Best-effort only: a Slack/network failure here must never mask or replace
the original error, so every exception in this module is swallowed.
"""
from __future__ import annotations

import os
import traceback
from datetime import datetime, timezone

import httpx

from app.core.settings import settings

# Local/dev/test runs never alert — Slack is for deployed environments only.
# Mirrors gogig-detections' _NON_ALERTING_ENVS / gogig-api-nestjs's
# SlackAlertService.NON_ALERTING_ENVS.
_NON_ALERTING_ENVS = {"local", "development", "dev", "test"}

# A section block's text caps at 3000 characters in Slack's API; this leaves
# room for the "*Error:*\n```" wrapper and a truncation note.
_ERROR_BLOCK_LIMIT = 2800


def _environment() -> str:
    return (
        os.environ.get("DEPLOYMENT_ENV")
        or os.environ.get("ENVIRONMENT")
        or os.environ.get("ENV")
        or "production"
    ).lower()


def _truncate(text: str, limit: int = _ERROR_BLOCK_LIMIT) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n… (truncated)"


def _build_payload(title: str, source: str, error_text: str, context: dict) -> dict:
    fields = [
        {"type": "mrkdwn", "text": f"*Source:*\n{source}"},
        {"type": "mrkdwn", "text": f"*Environment:*\n{_environment()}"},
    ]
    for key, value in context.items():
        if value in (None, ""):
            continue
        if len(fields) >= 10:
            break
        fields.append({"type": "mrkdwn", "text": f"*{key}:*\n{value}"})

    return {
        "attachments": [{
            "color": "#E01E5A",  # Slack danger red
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": f"🚨 {title}", "emoji": True},
                },
                {"type": "section", "fields": fields},
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Error:*\n```{_truncate(error_text)}```",
                    },
                },
                {
                    "type": "context",
                    "elements": [
                        {"type": "mrkdwn",
                         "text": f"🕒 {datetime.now(timezone.utc).isoformat()}"},
                    ],
                },
            ],
        }],
    }


def _post(payload: dict) -> None:
    if _environment() in _NON_ALERTING_ENVS:
        return
    webhook_url = settings.slack_webhook_url
    if not webhook_url:
        return
    try:
        httpx.post(webhook_url, json=payload, timeout=5)
    except Exception as slack_error:  # noqa: BLE001
        print(f"⚠️ Failed to send Slack alert: {slack_error}")


def send_unhandled_error_alert(source: str, error: Exception, **context) -> None:
    payload = _build_payload(
        f"Unhandled error - {source}", source, traceback.format_exc(), context,
    )
    _post(payload)


def send_alert(source: str, message: str, **context) -> None:
    payload = _build_payload(f"Alert - {source}", source, message, context)
    _post(payload)
