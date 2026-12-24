"""Small, opt-in retry policy for idempotent read requests."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import random
import time


def retry_after(value, now=None):
    if value is None:
        return None
    try:
        seconds = float(value.strip())
        return max(0.0, seconds) if seconds >= 0 else None
    except (ValueError, AttributeError):
        pass
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        current = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
        return max(0.0, (date - current).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def delay(attempt, header=None, now=None, random_value=None):
    hinted = retry_after(header, now)
    if hinted is not None:
        return hinted
    unit = random.random() if random_value is None else random_value
    return unit * 0.25 * (2 ** min(3, max(0, attempt - 1)))
