"""Request body parsers.

DRF's JSONParser turns bad JSON into a 400, but only when Python's json module
raises ValueError. Very deeply nested JSON (for example 200,000 "[") raises
RecursionError instead, which would become a 500. This parser makes it a 400 too.
"""

from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser


class SafeJSONParser(JSONParser):
    """JSONParser that also answers 400 for JSON that is nested too deeply."""

    def parse(self, stream, media_type=None, parser_context=None):
        try:
            return super().parse(stream, media_type, parser_context)
        except RecursionError:
            raise ParseError("JSON is nested too deeply.") from None
