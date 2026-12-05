"""HTTP retry timing shared by source clients."""

import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def retry_after_seconds(value: str | None) -> float | None:
    """Parse a Retry-After delay or HTTP date into seconds from now."""
    try:
        seconds = int(value)
        return max(0, seconds) if math.isfinite(seconds) else None
    except (TypeError, ValueError, OverflowError):
        try:
            date = parsedate_to_datetime(value)
            date = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
