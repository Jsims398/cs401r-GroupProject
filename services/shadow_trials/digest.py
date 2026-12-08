"""Daily digest Lambda: emails the ML engineer the status of every running shadow trial."""
import json
import logging
import os
from dataclasses import dataclass
from typing import Callable

import boto3

from shadow_trials.admin import _rows
from shadow_trials.labels import MODALITIES
from shadow_trials.report import digest_message
from shadow_trials.scoring import Rule
from common.notify import publish_alert

log = logging.getLogger()
log.setLevel(logging.INFO)


@dataclass
class Deps:
    trials: object
    notify: Callable[[str, str], None]
    topic_arn: str
    rule: Rule
    admin_function: str


def default_deps() -> Deps:
    sns = boto3.client("sns")
    topic_arn = os.environ["ALERT_TOPIC_ARN"]
    return Deps(
        trials=boto3.resource("dynamodb").Table(os.environ["TRIALS_TABLE"]),
        notify=lambda subject, body: publish_alert(sns, topic_arn, subject, body),
        topic_arn=topic_arn,
        rule=Rule(int(os.environ["N_MIN"]), int(os.environ["N_MAX"]), float(os.environ["P_MAX"])),
        admin_function=os.environ["MODEL_ADMIN_FUNCTION"],
    )


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    deps = deps or default_deps()
    rows = [row for modality in MODALITIES for row in _rows(deps.trials, modality)]
    message = digest_message(rows, deps.rule, deps.admin_function)
    trials = sum(1 for r in rows if r["status"] in ("open", "decided"))
    if message:
        deps.notify(*message)
    result = {"sent": message is not None, "trials": trials}
    log.info(json.dumps({"action": "digest", **result}))
    return result
