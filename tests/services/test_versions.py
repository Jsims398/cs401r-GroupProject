import pytest

from common.versions import is_release_version, is_valid_version


@pytest.mark.parametrize("v", ["2026-12-10", "2026-12-10.2", "2026-12-10.99", "baseline-1", "local-test"])
def test_valid_version_accepts_safe_names(v):
    assert is_valid_version(v)


@pytest.mark.parametrize("v", ["", "v#1", "v 1", "v'1", "a/b", "x" * 65, "v1\n", None, 7])
def test_valid_version_rejects_unsafe_names(v):
    assert not is_valid_version(v)


@pytest.mark.parametrize("v", ["2026-12-10", "2026-12-10.2", "2026-12-10.99"])
def test_release_version_accepts_the_app_format(v):
    assert is_release_version(v)


@pytest.mark.parametrize("v", ["2026-12-10-shadowtest", "2026-12-10.2.3", "2026-12-10.", "26-12-10",
                               "baseline-1", "2026-12-10\n", "２０２６-12-10", None])
def test_release_version_rejects_names_the_app_refuses(v):
    assert not is_release_version(v)
