from common.notify import publish_alert
from shadow_trials.report import decision_message, subject_safe

PAYLOAD = {
    "modality": "heart", "current_version": "2026-06-01", "shadow_version": "2026-12-08",
    "n": 30, "both_right": 12, "only_current_right": 2, "only_shadow_right": 7, "both_wrong": 9,
    "p_value": 0.0352,
    "by_source": {"confirmed": {"both_right": 5, "only_current_right": 1, "only_shadow_right": 3, "both_wrong": 2},
                  "review": {"both_right": 7, "only_current_right": 1, "only_shadow_right": 4, "both_wrong": 7}},
    "by_reviewer": {"jd": {"n": 20, "only_current_right": 1, "only_shadow_right": 5},
                    "ak": {"n": 10, "only_current_right": 1, "only_shadow_right": 2}},
}
ADMIN = "ai-for-life-local-model-admin"


def test_promote_message_has_counts_pvalue_and_command():
    subject, body = decision_message("promote", PAYLOAD, ADMIN)
    assert subject == "[AI for Life] heart shadow 2026-12-08: ready to promote"
    assert "only shadow right: 7" in body and "p = 0.0352" in body
    assert '"action":"promote","modality":"heart","version":"2026-12-08"' in body


def test_retire_message_subject_and_both_commands():
    subject, body = decision_message("retire", PAYLOAD, ADMIN)
    assert subject == "[AI for Life] heart shadow 2026-12-08: should retire"
    assert '"action":"retire","modality":"heart","version":"2026-12-08"' in body
    assert '"action":"promote"' in body
    assert f"--function-name {ADMIN} --cli-binary-format raw-in-base64-out" in body
    assert "Nothing changes until a person runs" in body


def test_body_has_tables():
    _, body = decision_message("promote", PAYLOAD, ADMIN)
    assert "confirmed" in body and "review" in body and "jd" in body and "ak" in body
    assert "n: 30" in body


def test_subject_safe_truncates_and_strips_newlines():
    assert subject_safe("a\nb" + "x" * 200) == ("a b" + "x" * 200)[:100]


def test_publish_alert_passes_safe_subject():
    calls = []

    class Sns:
        def publish(self, **kw):
            calls.append(kw)

    publish_alert(Sns(), "arn:topic", "a\nb", "msg")
    assert calls == [{"TopicArn": "arn:topic", "Subject": "a b", "Message": "msg"}]
