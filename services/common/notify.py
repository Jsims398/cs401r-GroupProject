"""SNS alert publishing."""
from shadow_trials.report import subject_safe


def publish_alert(sns, topic_arn: str, subject: str, message: str) -> None:
    sns.publish(TopicArn=topic_arn, Subject=subject_safe(subject), Message=message)
