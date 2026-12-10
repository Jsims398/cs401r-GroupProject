"""Model version strings, validated identically by the ingest API and the model-admin Lambda."""
import re

VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
VERSION_RULE = "1-64 letters, digits . _ -"


def is_valid_version(value: object) -> bool:
    return isinstance(value, str) and VERSION_PATTERN.match(value) is not None
