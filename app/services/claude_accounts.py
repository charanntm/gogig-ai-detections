"""Picks which `claude` CLI binary/account to invoke, from the `Actions`
table gogig-detections already uses for action retry config.

Convention (per the user, not something declared anywhere else): a row in
`Actions` with `maxAttempts = 0` is a Claude-account selector, not a real
action -- `actionName` IS the shell command for that account (e.g. a
function/alias on the box running this service, each pointing at a
different Claude Code login). `isActive = 1` marks the currently active
account; everything else (0, or any other value) is an inactive account,
used here as an ordered fallback list if the active one's call fails.

This piggybacks on the same `Actions` table/DB rather than its own config
so switching accounts (e.g. one hit its usage limit) is one UPDATE, no
redeploy -- same reasoning as gogig-detections' Actions.isActive already
being a manual kill switch for retries (app/retry_failed_actions.py).
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.settings import settings

logger = logging.getLogger("claude_accounts")


def list_claude_account_binaries(db: Session) -> list[str]:
    """Ordered list of CLI binaries to try: the active account first (if
    any), then every other configured account as a fallback, deterministic
    order. Falls back to [settings.claude_bin] when the Actions table has
    no account-selector rows, or isn't reachable at all -- a DB hiccup here
    must never block every Claude call.
    """
    try:
        rows = db.execute(
            text(
                "SELECT actionName, isActive FROM Actions"
                " WHERE maxAttempts = 0"
                " ORDER BY (isActive = 1) DESC, actionName"
            )
        ).all()
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not read Claude account rows from Actions: %s", e)
        return [settings.claude_bin]

    if not rows:
        return [settings.claude_bin]

    binaries = [row[0] for row in rows]
    logger.info(
        "Claude account order: %s (active=%s)",
        binaries, binaries[0] if rows[0][1] == 1 else "none configured",
    )
    return binaries
