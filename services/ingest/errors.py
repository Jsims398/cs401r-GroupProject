"""HTTP-mapped errors for the ingest API (messages are safe to show the client)."""
from ingest.validation import BadRequest, TooLarge


class NotFound(Exception):
    """HTTP 404."""


class LabelConflict(Exception):
    """HTTP 409: the exam already has a label that cannot be replaced."""


class TransientConflict(Exception):
    """HTTP 503: a temporary write conflict; the client should retry the same request."""


__all__ = ["BadRequest", "TooLarge", "NotFound", "LabelConflict", "TransientConflict"]
