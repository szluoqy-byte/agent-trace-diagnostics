"""Recognize temporary model throttling and share its deadline across workers."""

from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import math
import re
import time

import httpx
from filelock import FileLock


RPM_CODE = "tm.00000007"
DEFAULT_WAIT = 60.0
ERROR_FIELDS = ("detail", "error", "error_code", "error_msg", "code", "message", "type")
WINDOW = re.compile(r"\btimes\s*:\s*(\d{1,6})\s*(seconds?|minutes?|hours?)\b", re.IGNORECASE)
HARD_QUOTA = (
    "insufficient_quota", "quota_exhausted", "billing_hard_limit", "insufficient quota",
    "quota exhausted", "exceeded your current quota", "out of credits", "额度不足", "余额不足",
)


def error_texts(value, depth=0):
    if depth >= 6:
        return
    if isinstance(value, dict):
        for key in ERROR_FIELDS:
            yield from error_texts(value.get(key), depth + 1)
    elif isinstance(value, str):
        if value.lstrip().startswith(("{", '"')):
            try:
                decoded = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                yield from error_texts(decoded, depth + 1)
                return
        yield value.strip().lower()


def retry_after(headers, now):
    value = headers.get("retry-after")
    if value:
        try:
            seconds = float(value)
        except ValueError:
            try:
                stamp = parsedate_to_datetime(value)
                seconds = stamp.timestamp() - now if stamp.tzinfo else None
            except (ValueError, TypeError, OverflowError, OSError):
                seconds = None
        if seconds is not None and math.isfinite(seconds):
            return max(0.0, seconds)
    try:
        milliseconds = float(headers.get("retry-after-ms", ""))
    except ValueError:
        return None
    return milliseconds / 1000 if math.isfinite(milliseconds) and milliseconds >= 0 else None


def rate_limit_delay(response, *, now=None):
    if not response.is_error or response.status_code in (401, 402, 403, 404):
        return None
    try:
        texts = tuple(error_texts(response.json()))
    except (ValueError, RecursionError):
        texts = (response.text[:4096].lower(),)
    except httpx.ResponseNotRead:
        texts = ()
    rpm = RPM_CODE in texts
    if not rpm and response.status_code != 429:
        return None
    if any(marker in text for marker in HARD_QUOTA for text in texts):
        return None
    seconds = retry_after(response.headers, time.time() if now is None else now)
    if seconds is None:
        for text in texts:
            if match := WINDOW.search(text):
                number, unit = match.groups()
                seconds = int(number) * {"s": 1, "m": 60, "h": 3600}[unit.lower()[0]]
                break
    return max(0.05, seconds if seconds is not None else DEFAULT_WAIT)


class ModelCooldown:
    def __init__(self, directory, request):
        # Models sharing the same endpoint credentials can hit one gateway limit.
        # Store only a digest and a timestamp, with no credentials in the state file.
        endpoint = request.url.copy_with(fragment=None)
        credentials = tuple(request.headers.get(name, "") for name in ("authorization", "api-key", "x-api-key"))
        key = sha256(json.dumps([str(endpoint), *credentials]).encode()).hexdigest()
        self.path = directory / f"cooldown-{key}"
        self.lock = self.path.with_suffix(".lock")

    def _deadline(self):
        try:
            deadline = float(self.path.read_text(encoding="ascii"))
            return deadline if math.isfinite(deadline) else 0.0
        except (FileNotFoundError, ValueError):
            return 0.0

    def remaining(self):
        if not self.path.exists():
            return 0.0
        with FileLock(self.lock, timeout=1):
            return max(0.0, self._deadline() - time.time())

    def postpone(self, seconds):
        with FileLock(self.lock, timeout=1):
            deadline = time.time() + seconds
            if deadline > self._deadline():
                pending = self.path.with_suffix(".tmp")
                pending.write_text(str(deadline), encoding="ascii")
                pending.replace(self.path)


def request_cooldown(directory, request, *, enabled, stream):
    if not enabled or stream or request.method != "POST":
        return None
    try:
        request.content
    except httpx.RequestNotRead:
        return None
    return ModelCooldown(directory, request)
