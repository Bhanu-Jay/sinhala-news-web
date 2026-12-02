import hashlib
import logging


class ThrottleFilter(logging.Filter):
    """Lets the same error through at most once per window.

    Used on the alert-email handler: if something breaks for every visitor,
    you get one email per distinct error every few minutes, not hundreds.
    Every occurrence still reaches the log files.
    """

    def __init__(self, seconds: int = 600):
        super().__init__()
        self.seconds = seconds

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from django.core.cache import cache
            # Same logger + same message template (not its arguments) = same error.
            fingerprint = f'{record.name}:{record.levelno}:{record.msg}'
            key = 'logthrottle:' + hashlib.sha1(fingerprint.encode('utf-8', 'replace')).hexdigest()
            return cache.add(key, 1, self.seconds)
        except Exception:
            return True  # never lose an alert because the cache is unavailable
