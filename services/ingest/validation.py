"""Validates app requests at the API boundary. Messages are safe to return to the client."""
import re
from dataclasses import dataclass, field

from common.versions import VERSION_PATTERN, VERSION_RULE
from shadow_trials.labels import ALLOWED, MODALITIES, model_labels

MAX_FILES = 10
MAX_FILE_BYTES = 26_214_400
TRUTH_SOURCES = ("confirmed", "review")

_EXAM_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_REVIEWER = re.compile(r"^[A-Za-z0-9 ._-]{1,64}$")


class BadRequest(Exception):
    """Client sent invalid input (HTTP 400)."""


class TooLarge(BadRequest):
    """A declared file is over the size limit (HTTP 413)."""


@dataclass(frozen=True)
class FileSpec:
    name: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True)
class UploadRequest:
    exam_id: str
    modality: str
    metadata: dict
    files: list = field(default_factory=list)


@dataclass(frozen=True)
class LabelRequest:
    exam_id: str
    modality: str
    truth_label: str
    truth_source: str
    reviewer_id: str
    labeled_at_ms: int
    model_version: str
    current_label: str
    shadow_version: str | None
    shadow_label: str | None

    @property
    def pair(self) -> str | None:
        return f"{self.model_version}#{self.shadow_version}" if self.shadow_version else None


def validate_upload_request(body: dict) -> UploadRequest:
    _require(isinstance(body, dict), "body must be a JSON object")
    exam_id = _exam_id(body.get("examId"))
    metadata = body.get("metadata")
    _require(isinstance(metadata, dict), "metadata must be an object")
    modality = _modality(metadata.get("modality"))
    files = body.get("files")
    _require(isinstance(files, list), "files must be a list")
    _require(len(files) <= MAX_FILES, f"at most {MAX_FILES} files per exam")
    specs = [_file(f) for f in files]
    names = [s.name for s in specs]
    _require(len(names) == len(set(names)), "duplicate file names")
    return UploadRequest(exam_id, modality, metadata, specs)


def validate_label(exam_id: str, body: dict) -> LabelRequest:
    _require(isinstance(body, dict), "body must be a JSON object")
    exam_id = _exam_id(exam_id)
    modality = _modality(body.get("modality"))
    truth = body.get("truthLabel")
    _require(truth in ALLOWED[modality], f"truthLabel must be one of {list(ALLOWED[modality])}")
    source = body.get("truthSource")
    _require(source in TRUTH_SOURCES, f"truthSource must be one of {list(TRUTH_SOURCES)}")
    reviewer = body.get("reviewerId")
    _require(isinstance(reviewer, str) and _REVIEWER.match(reviewer), "reviewerId must be 1-64 letters, digits, space . _ -")
    labeled_at = body.get("labeledAtMs")
    _require(isinstance(labeled_at, int) and not isinstance(labeled_at, bool) and labeled_at > 0,
             "labeledAtMs must be a positive integer")
    model_version = _version(body.get("modelVersion"), "modelVersion")
    current_label = _model_label(body.get("current"), modality, "current.label")

    shadow, shadow_version = body.get("shadow"), body.get("shadowModelVersion")
    _require((shadow is None) == (shadow_version is None),
             "shadow and shadowModelVersion must be sent together")
    shadow_label = None
    if shadow is not None:
        shadow_version = _version(shadow_version, "shadowModelVersion")
        shadow_label = _model_label(shadow, modality, "shadow.label")
    return LabelRequest(exam_id, modality, truth, source, reviewer, labeled_at,
                        model_version, current_label, shadow_version, shadow_label)


def validate_exam_id(value) -> str:
    """Path examId; also used to build S3 keys, so it must be strictly checked."""
    return _exam_id(value)


def _require(ok, message: str) -> None:
    if not ok:
        raise BadRequest(message)


def _exam_id(value) -> str:
    _require(isinstance(value, str) and _EXAM_ID.match(value), "examId must be 8-64 letters, digits or -")
    return value


def _modality(value) -> str:
    _require(value in MODALITIES, f"modality must be one of {list(MODALITIES)}")
    return value


def _version(value, name: str) -> str:
    _require(isinstance(value, str) and VERSION_PATTERN.match(value), f"{name} must be {VERSION_RULE}")
    return value


def _model_label(result, modality: str, name: str) -> str:
    _require(isinstance(result, dict), f"{name.split('.')[0]} must be an object")
    value = result.get("label")
    _require(value in model_labels(modality), f"{name} must be one of {list(model_labels(modality))}")
    return value


def _file(f) -> FileSpec:
    _require(isinstance(f, dict), "each file must be an object")
    name, content_type, size = f.get("name"), f.get("contentType"), f.get("sizeBytes")
    _require(isinstance(name, str) and _FILE_NAME.match(name) and ".." not in name,
             "file name must be 1-128 letters, digits . _ -")
    _require(isinstance(content_type, str) and 0 < len(content_type) <= 100, "contentType is required")
    _require(isinstance(size, int) and not isinstance(size, bool) and size >= 1, "sizeBytes must be a positive integer")
    if size > MAX_FILE_BYTES:
        raise TooLarge(f"{name} is over {MAX_FILE_BYTES} bytes")
    return FileSpec(name, content_type, size)
