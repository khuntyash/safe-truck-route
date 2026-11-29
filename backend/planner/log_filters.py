"""Logging filter that hides the TomTom API key.

TomTom only accepts the key as a ?key= query parameter. The requests library
puts the full URL in some exception messages, so we mask any "key=..." text
before a log line is written.
"""

import logging
import re

KEY_PATTERN = re.compile(r"key=[^&\s'\"]+")


def redact(text: str) -> str:
    """Replace every key=<value> with key=***."""
    return KEY_PATTERN.sub("key=***", text)


class RedactKeyFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Build the final message once, clean it, and store it back.
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info:
            # Format the traceback now so we can clean it. The formatter
            # uses record.exc_text if it is already set.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True
