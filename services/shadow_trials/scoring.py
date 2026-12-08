"""Scores the current vs shadow model against clinician labels and decides the trial."""
from dataclasses import dataclass
from math import comb
from typing import Literal

Outcome = Literal["both_right", "only_current_right", "only_shadow_right", "both_wrong"]
Decision = Literal["open", "promote", "retire"]
OUTCOMES: tuple[Outcome, ...] = ("both_right", "only_current_right", "only_shadow_right", "both_wrong")


@dataclass(frozen=True)
class Rule:
    n_min: int
    n_max: int
    p_max: float


def outcome(truth: str, current_label: str, shadow_label: str) -> Outcome:
    """A model is right when its label equals the clinician's (not_listed matches neither)."""
    current_right = current_label == truth
    shadow_right = shadow_label == truth
    if current_right and shadow_right:
        return "both_right"
    if current_right:
        return "only_current_right"
    if shadow_right:
        return "only_shadow_right"
    return "both_wrong"


def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar test on the discordant counts b and c."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(comb(n, k) for k in range(min(b, c) + 1))
    return min(1.0, 2 * tail / 2**n)


def decide(counts: dict, rule: Rule) -> Decision:
    n = sum(int(counts.get(o, 0)) for o in OUTCOMES)
    current_only = int(counts.get("only_current_right", 0))
    shadow_only = int(counts.get("only_shadow_right", 0))
    if n < rule.n_min:
        return "open"
    if shadow_only > current_only and mcnemar_exact_p(current_only, shadow_only) < rule.p_max:
        return "promote"
    if n >= rule.n_max:
        return "retire"
    return "open"
