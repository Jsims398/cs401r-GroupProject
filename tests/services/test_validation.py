import copy

import pytest

from ingest.validation import BadRequest, TooLarge, validate_label, validate_upload_request

EXAM = "3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f"
UPLOAD = {
    "examId": EXAM,
    "metadata": {"modality": "heart", "label": "normal", "sex": "F", "ageRange": "40-49"},
    "files": [{"name": "heart_1796047509000_raw.wav", "contentType": "audio/wav", "sizeBytes": 123456}],
}
LABEL = {
    "modality": "ear",
    "truthLabel": "AOM",
    "truthSource": "review",
    "reviewerId": "jd",
    "labeledAtMs": 1796047509000,
    "modelVersion": "baseline-1",
    "current": {"label": "AOM", "scores": {"AOM": 0.81}},
    "shadowModelVersion": "3",
    "shadow": {"label": "COM", "scores": {"COM": 0.62}},
}


def upload(**changes):
    body = copy.deepcopy(UPLOAD)
    body.update(changes)
    return body


def label(**changes):
    body = copy.deepcopy(LABEL)
    for key, value in changes.items():
        if value is None:
            body.pop(key, None)
        else:
            body[key] = value
    return body


def test_valid_upload():
    req = validate_upload_request(upload())
    assert req.exam_id == EXAM
    assert req.modality == "heart"
    assert req.files[0].name == "heart_1796047509000_raw.wav"
    assert req.files[0].size_bytes == 123456


def test_empty_files_allowed():
    assert validate_upload_request(upload(files=[])).files == []


def test_eleven_files_rejected():
    files = [{"name": f"f{i}.wav", "contentType": "audio/wav", "sizeBytes": 1} for i in range(11)]
    with pytest.raises(BadRequest, match="10 files"):
        validate_upload_request(upload(files=files))


def test_file_over_25mb_is_too_large():
    files = [{"name": "big.wav", "contentType": "audio/wav", "sizeBytes": 26_214_401}]
    with pytest.raises(TooLarge):
        validate_upload_request(upload(files=files))


def test_zero_byte_file_rejected():
    with pytest.raises(BadRequest):
        validate_upload_request(upload(files=[{"name": "a.wav", "contentType": "audio/wav", "sizeBytes": 0}]))


@pytest.mark.parametrize("name", ["../x.wav", "a/b.wav", "", "x" * 129, "bad name.wav"])
def test_bad_file_names_rejected(name):
    with pytest.raises(BadRequest):
        validate_upload_request(upload(files=[{"name": name, "contentType": "audio/wav", "sizeBytes": 1}]))


def test_duplicate_file_names_rejected():
    f = {"name": "a.wav", "contentType": "audio/wav", "sizeBytes": 1}
    with pytest.raises(BadRequest, match="duplicate"):
        validate_upload_request(upload(files=[f, dict(f)]))


def test_unknown_modality_rejected():
    with pytest.raises(BadRequest, match="modality"):
        validate_upload_request(upload(metadata={"modality": "eye"}))


@pytest.mark.parametrize("exam_id", ["short", "has space-1234", "x" * 65, None])
def test_bad_exam_id_rejected(exam_id):
    with pytest.raises(BadRequest, match="examId"):
        validate_upload_request(upload(examId=exam_id))


def test_valid_label_with_shadow():
    req = validate_label(EXAM, label())
    assert (req.modality, req.truth_label, req.truth_source, req.reviewer_id) == ("ear", "AOM", "review", "jd")
    assert (req.model_version, req.current_label) == ("baseline-1", "AOM")
    assert (req.shadow_version, req.shadow_label) == ("3", "COM")


def test_valid_label_without_shadow():
    req = validate_label(EXAM, label(shadow=None, shadowModelVersion=None))
    assert req.shadow_version is None and req.shadow_label is None


def test_not_listed_accepted_as_truth():
    assert validate_label(EXAM, label(truthLabel="not_listed")).truth_label == "not_listed"


def test_truth_label_is_case_sensitive():
    with pytest.raises(BadRequest, match="truthLabel"):
        validate_label(EXAM, label(truthLabel="aom"))


def test_model_label_cannot_be_not_listed():
    with pytest.raises(BadRequest, match="current.label"):
        validate_label(EXAM, label(current={"label": "not_listed"}))


def test_shadow_without_version_rejected():
    with pytest.raises(BadRequest, match="shadow"):
        validate_label(EXAM, label(shadowModelVersion=None))


def test_version_without_shadow_rejected():
    with pytest.raises(BadRequest, match="shadow"):
        validate_label(EXAM, label(shadow=None))


def test_bad_truth_source_rejected():
    with pytest.raises(BadRequest, match="truthSource"):
        validate_label(EXAM, label(truthSource="guess"))


@pytest.mark.parametrize("reviewer", ["", "x" * 65, "a<b>"])
def test_bad_reviewer_rejected(reviewer):
    with pytest.raises(BadRequest, match="reviewerId"):
        validate_label(EXAM, label(reviewerId=reviewer))


def test_bad_exam_id_in_label_path_rejected():
    with pytest.raises(BadRequest, match="examId"):
        validate_label("../etc", label())


def test_bad_version_rejected():
    with pytest.raises(BadRequest, match="modelVersion"):
        validate_label(EXAM, label(modelVersion="v 1/2"))


def test_labeled_at_must_be_positive_int():
    with pytest.raises(BadRequest, match="labeledAtMs"):
        validate_label(EXAM, label(labeledAtMs="yesterday"))
