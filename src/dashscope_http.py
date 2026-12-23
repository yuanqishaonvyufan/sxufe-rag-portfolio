"""Scope SDK logging and prevent redirects or resends for paid requests."""

import logging
from contextlib import contextmanager
from threading import Lock

_LOCK = Lock()
_quiet_users = 0
_previous_disabled = False


@contextmanager
def quiet_sdk():
    global _quiet_users, _previous_disabled

    logger = logging.getLogger("dashscope")
    with _LOCK:
        if _quiet_users == 0:
            _previous_disabled = logger.disabled
            logger.disabled = True
        _quiet_users += 1
    try:
        yield
    finally:
        with _LOCK:
            _quiet_users -= 1
            if _quiet_users == 0:
                logger.disabled = _previous_disabled


class SinglePost:
    def __init__(self, session, url, on_attempt=None):
        self.session, self.url, self.on_attempt = session, url, on_attempt
        self.sent = False

    def post(self, *, url, **kwargs):
        if self.sent or url != self.url:
            raise RuntimeError("Unexpected or repeated DashScope HTTP request")
        if self.on_attempt is not None:
            self.on_attempt({"event": "http_attempt"})
        self.sent = True
        return self.session.post(url, allow_redirects=False, **kwargs)
