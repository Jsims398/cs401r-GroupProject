"""The gate rule (docs/architecture.md §6.5): one pure, unit-tested function.

The pipeline only reads gate.passed from evaluation.json; this is the single implementation.
"""

GUARDRAIL_MAX_DROP = 0.02


def decide(primary: str, bootstrap: dict, guardrails: dict, parity_ok: bool, has_champion: bool,
           min_improvement: float = 0.0, floors: dict | None = None, quick: bool = False) -> dict:
    """
    primary    name of the primary metric
    bootstrap  {metric: paired_bootstrap(...) result} for the primary and every guardrail metric
    guardrails {metric: allowed drop} (normally GUARDRAIL_MAX_DROP each)
    floors     {metric: minimum lower CI bound}, used only without a champion
    Returns {"passed": bool, "reasons": [failed checks], "checks": [every check with its numbers]}.
    """
    checks, reasons = [], []

    def check(ok: bool, text: str):
        checks.append({"ok": bool(ok), "check": text})
        if not ok:
            reasons.append(text)

    check(parity_ok, "ONNX and PyTorch outputs agree")
    if has_champion:
        lo, hi = bootstrap[primary]["diff_ci95"]
        check(lo > min_improvement,
              f"{primary}: 95% CI of (candidate - champion) = [{lo:.4f}, {hi:.4f}], lower end must be "
              f"> {min_improvement}")
        for name, max_drop in guardrails.items():
            diff = bootstrap[name]["diff"]
            check(diff >= -max_drop, f"{name}: candidate - champion = {diff:+.4f}, may not drop more than {max_drop}")
    else:
        floors = floors or {}
        if not floors:
            check(False, "no champion and no first_model_floors in the contract")
        for name, floor in floors.items():
            if name not in bootstrap:
                check(False, f"{name}: has a floor but was not evaluated (floors must name the primary or a "
                             f"guardrail metric)")
                continue
            lo = bootstrap[name]["candidate_ci95"][0]
            check(lo >= floor, f"{name}: lower 95% bound {lo:.4f} must be >= floor {floor}")
    if quick:
        check(False, "Quick run: never registered")
    return {"passed": not reasons, "reasons": reasons, "checks": checks}
