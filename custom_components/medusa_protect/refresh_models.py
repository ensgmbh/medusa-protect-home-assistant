"""Private, purpose-bound state for an interrupted session renewal."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from math import isfinite
from uuid import UUID

from .models import MedusaTokens

MAX_REFRESH_RECOVERY_SECONDS = 86400


@dataclass(frozen=True, slots=True)
class MedusaRefreshAttempt:
    """One renewal identity; these old credentials are never an active session."""

    tokens: MedusaTokens = field(repr=False)
    idempotency_key: str = field(repr=False)
    started_at: float
    recovery_expires_at: float
    retry_not_before: float = 0


def validate_refresh_attempt(
    attempt: MedusaRefreshAttempt, *, now: float | None = None
) -> None:
    """Reject corrupt, extended or expired journals without exposing credentials."""

    if not isinstance(attempt, MedusaRefreshAttempt):
        raise ValueError("Invalid Medusa renewal state")
    try:
        key = UUID(attempt.idempotency_key)
        current = time.time() if now is None else now
        values = (
            attempt.started_at,
            attempt.recovery_expires_at,
            attempt.tokens.refresh_token_expires_at,
            current,
        )
        if (
            not isinstance(attempt.idempotency_key, str)
            or str(key) != attempt.idempotency_key
            or key.version != 4
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
                for value in values
            )
            or attempt.started_at > current
            or attempt.recovery_expires_at <= current
            or attempt.recovery_expires_at <= attempt.started_at
            or attempt.recovery_expires_at
            > attempt.started_at + MAX_REFRESH_RECOVERY_SECONDS
            or attempt.recovery_expires_at > attempt.tokens.refresh_token_expires_at
            or isinstance(attempt.retry_not_before, bool)
            or not isinstance(attempt.retry_not_before, (int, float))
            or not isfinite(attempt.retry_not_before)
            or attempt.retry_not_before < 0
            or attempt.retry_not_before > attempt.recovery_expires_at
        ):
            raise ValueError
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("Invalid Medusa renewal state") from None
