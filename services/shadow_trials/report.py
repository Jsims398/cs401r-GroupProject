"""Plain-text decision email for a finished shadow trial."""

from shadow_trials.scoring import mcnemar_exact_p

SUBJECT_MAX = 100
_VERB = {"promote": "ready to promote", "retire": "should retire"}


def subject_safe(s: str) -> str:
    """SNS subjects must be one line and at most 100 characters."""
    return " ".join(s.splitlines())[:SUBJECT_MAX] if "\r" in s else s.replace("\n", " ")[:SUBJECT_MAX]


def decision_message(decision: str, payload: dict, admin_function: str) -> tuple[str, str]:
    modality, shadow = payload["modality"], payload["shadow_version"]
    subject = subject_safe(f"[AI for Life] {modality} shadow {shadow}: {_VERB[decision]}")
    lines = [
        f"The {modality} shadow model {shadow} finished its trial against {payload['current_version']}.",
        f"Result: {_VERB[decision]}.",
        "",
        f"n: {payload['n']}",
        f"both right: {payload['both_right']}",
        f"only current right: {payload['only_current_right']}",
        f"only shadow right: {payload['only_shadow_right']}",
        f"both wrong: {payload['both_wrong']}",
        f"McNemar exact test: p = {payload['p_value']:.4f}",
        "",
        "By truth source (both right / only current / only shadow / both wrong):",
        *_source_rows(payload["by_source"]),
        "",
        "By reviewer (n / only current right / only shadow right):",
        *_reviewer_rows(payload["by_reviewer"]),
        "",
        "Nothing changes until a person runs one of these commands.",
        "",
        "Promote the shadow model:",
        _command(admin_function, "promote", modality, shadow),
        "",
        "Retire the shadow model:",
        _command(admin_function, "retire", modality, shadow),
    ]
    return subject, "\n".join(lines) + "\n"


def _source_rows(by_source: dict) -> list[str]:
    return [f"  {src}: {c['both_right']} / {c['only_current_right']} / {c['only_shadow_right']} / {c['both_wrong']}"
            for src, c in by_source.items()]


def _reviewer_rows(by_reviewer: dict) -> list[str]:
    return [f"  {rid}: {r['n']} / {r['only_current_right']} / {r['only_shadow_right']}"
            for rid, r in by_reviewer.items()]


def _command(admin_function: str, action: str, modality: str, version: str) -> str:
    return (f"aws lambda invoke --function-name {admin_function} --cli-binary-format raw-in-base64-out "
            f"--payload '{{\"action\":\"{action}\",\"modality\":\"{modality}\",\"version\":\"{version}\"}}' out.json")


def digest_message(rows: list[dict], rule, admin_function: str) -> tuple[str, str] | None:
    """Daily status of every running (open/decided) trial; None when nothing is running."""
    running = [r for r in rows if r["status"] in ("open", "decided")]
    if not running:
        return None
    subject = subject_safe(f"[AI for Life] shadow trials daily: {len(running)} running")
    lines = ["Running shadow trials (n / minimum n, then both right / only current / only shadow / both wrong):", ""]
    for row in running:
        lines += _digest_block(row, rule, admin_function)
    return subject, "\n".join(lines) + "\n"


def _digest_block(row: dict, rule, admin_function: str) -> list[str]:
    c = {k: int(row.get(k, 0)) for k in ("both_right", "only_current_right", "only_shadow_right", "both_wrong")}
    n = sum(c.values())
    p = mcnemar_exact_p(c["only_current_right"], c["only_shadow_right"])
    shadow = row["pair"].split("#", 1)[1]
    lines = [
        f"{row['modality']}: {row['pair']} ({row['status']})",
        f"  n: {n}/{rule.n_min}",
        f"  confirmed: {c['both_right']} / {c['only_current_right']} / {c['only_shadow_right']} / {c['both_wrong']}",
        f"  McNemar exact test: p = {p:.4f}",
    ]
    if row["status"] == "decided":
        lines += ["  decision email sent; nothing changes until a person runs one of these:",
                  f"  promote: {_command(admin_function, 'promote', row['modality'], shadow)}",
                  f"  retire: {_command(admin_function, 'retire', row['modality'], shadow)}"]
    return lines + [""]
