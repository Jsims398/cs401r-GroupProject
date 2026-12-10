"""Model version strings.

VERSION_PATTERN: what the ingest API and model-admin accept as a version label at all (bundled
baseline models use names like "baseline-1").
RELEASE_PATTERN: what the phone app accepts for a downloaded (OTA) model, so every version
published to a slot must match it; otherwise phones silently refuse the manifest.
"""
import re

VERSION_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}", re.ASCII)
VERSION_RULE = "1-64 letters, digits . _ -"

RELEASE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(\.[0-9]+)?", re.ASCII)
RELEASE_RULE = "YYYY-MM-DD or YYYY-MM-DD.N (the format the phone app accepts)"


def is_valid_version(value: object) -> bool:
    return isinstance(value, str) and VERSION_PATTERN.fullmatch(value) is not None


def is_release_version(value: object) -> bool:
    return isinstance(value, str) and RELEASE_PATTERN.fullmatch(value) is not None
