"""Short-lived, single-read feedback for form POST/redirect/GET flows."""
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True)
class Feedback:
    browser: str
    page: str
    expires: float
    status: int
    fields: dict[str, str]


_pending: OrderedDict[str, Feedback] = OrderedDict()
_lock = threading.Lock()


def remember_feedback(browser: str, page: str, *, status: int = 200, **fields: str) -> str:
    ticket = secrets.token_urlsafe(18)
    with _lock:
        now = time.monotonic()
        while _pending and next(iter(_pending.values())).expires <= now:
            _pending.popitem(last=False)
        # Repeated submissions in one browser must not push other operators' feedback out.
        same_browser = [key for key, item in _pending.items() if item.browser == browser]
        if len(same_browser) >= 16:
            del _pending[same_browser[0]]
        if len(_pending) >= 512:
            _pending.popitem(last=False)
        _pending[ticket] = Feedback(browser, page, now + 60, status, fields)
    return ticket


def take_feedback(browser: str, page: str, ticket: str) -> Feedback | None:
    with _lock:
        item = _pending.get(ticket)
        if item and item.browser == browser and item.page == page and item.expires > time.monotonic():
            return _pending.pop(ticket)
    return None
