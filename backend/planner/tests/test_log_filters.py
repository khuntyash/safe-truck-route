import logging

from planner.log_filters import RedactKeyFilter, redact


def test_django_logger_has_only_filtered_handlers():
    """Django's default "django" handlers have no key filter, so settings.LOGGING replaces them."""
    django_logger = logging.getLogger("django")
    # pytest adds its own capture handlers while a test runs; we skip those.
    handlers = [h for h in django_logger.handlers if not type(h).__module__.startswith("_pytest")]
    assert handlers, "the django logger should use our console handler"
    for handler in handlers:
        assert any(isinstance(f, RedactKeyFilter) for f in handler.filters)
    assert django_logger.propagate is False  # otherwise the root handler prints it a second time


def test_redact_masks_key_in_url():
    assert redact("GET /x?key=SECRET&y=1") == "GET /x?key=***&y=1"


def test_filter_cleans_message_args_and_traceback():
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "url was %s", ("https://a/b?key=SECRET123",), None)
    try:
        raise ValueError("failed for url: https://a/b?key=SECRET123&x=1")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()
    RedactKeyFilter().filter(record)
    text = logging.Formatter().format(record)
    assert "SECRET123" not in text
    assert "key=***" in text
