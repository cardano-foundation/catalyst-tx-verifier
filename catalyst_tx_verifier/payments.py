"""The formulas of §8 (adoption payment), §9 (bonus) and §10 (kicker). Pure arithmetic."""

from __future__ import annotations

from fractions import Fraction

from .models.params import Params
from .models.results import Winner
from .money import LOVELACE, whole


def clamp(x: Fraction, lo=Fraction(0), hi=Fraction(1)) -> Fraction:
    return max(lo, min(hi, x))


def climb(counted: int, target_ada: int, floor_ada: int, wallet_minimum_met: bool) -> Fraction:
    """§8.1 clamp((min(counted, target) - floor) / (target - floor), 0, 1).
    Below the wallet minimum the fees are treated as below the floor (§6.1)."""
    if not wallet_minimum_met:
        return Fraction(0)
    target, floor = target_ada * LOVELACE, floor_ada * LOVELACE
    return clamp(Fraction(min(counted, target) - floor, target - floor))


def adoption_fraction(parts: list) -> Fraction:
    """§5.4 overall fraction: per-integration (rhythm factor x climb), weighted by each
    integration's share of the combined declared target.
    parts: [(target_ada, rhythm_factor, climb)]"""
    combined = sum(t for t, _, _ in parts)
    return sum((Fraction(t, combined) * r * c for t, r, c in parts), Fraction(0))


def adoption_payment(award_ada: int, fraction: Fraction, params: Params) -> int:
    """§8.1, in lovelace."""
    return whole(params.payments.adoption * award_ada * LOVELACE * fraction)


def window_pace(
    window_counted: int, window_epochs: int, floors_ada: int, ceilings_ada: Fraction, params: Params
) -> Fraction:
    """§10.1 average counted fees per window epoch, bounded by floor / [6] and the
    Ambitious ceiling / [6] (both scaled to the award, summed across integrations)."""
    lo = Fraction(floors_ada * LOVELACE, params.retention.pace_bound_divisor)
    hi = ceilings_ada * LOVELACE / params.retention.pace_bound_divisor
    return clamp(Fraction(window_counted, window_epochs), lo, hi)


def retention_met(retention_counted: int, pace: Fraction, params: Params) -> bool:
    """§9.5, §10.1 average per-epoch counted fees over the [12] epochs >= [50%] of the pace."""
    return Fraction(retention_counted, params.retention.epochs) >= params.retention.pace_share * pace


def ranking_score(
    counted: int, floors_ada: int, award_ada: int, midpoints_ada: Fraction, params: Params
) -> Fraction:
    """§9.2 (counted - floor) / sqrt(award / 50,000) / Ambitious midpoint at the reference
    award. Counted fees, floors and midpoints sum across a project's integrations."""
    above = counted - floors_ada * LOVELACE
    return above / params.scale(award_ada) / (midpoints_ada * LOVELACE)


def rank_bonus(candidates: list, params: Params, cohort_size: int | None = None) -> list[Winner]:
    """§9.2 to §9.5. candidates: [(slug, award_ada, score, retention_met)], eligible teams only."""
    slots = params.bonus_winner_count(cohort_size)
    ranked = sorted(candidates, key=lambda c: (-c[2], c[0]))
    if len(ranked) > slots:
        ranked = [c for c in ranked if c[2] >= ranked[slots - 1][2]]  # ties expand the winner list
    full = [whole(params.bonus.max_share_of_grant * award_ada * LOVELACE) for _, award_ada, _, _ in ranked]
    total = sum(full)
    paid = min(total, params.bonus.pool_ada * LOVELACE)  # §9.4: the pool is a ceiling, shared pro rata
    bonuses = [
        whole(Fraction(paid * amount, total)) for amount in full
    ]  # not split(): tied teams get the same
    out, position, previous = [], 0, None
    for i, ((slug, _, score, retention_met), bonus) in enumerate(zip(ranked, bonuses)):
        if score != previous:
            position, previous = i + 1, score
        at_ranking = whole(bonus * params.bonus.paid_at_ranking)
        out.append(
            Winner(
                slug=slug,
                rank=position,
                score=score,
                bonus_ada=bonus,
                paid_at_ranking_ada=at_ranking,
                retention_met=retention_met,
                paid_after_retention_ada=bonus - at_ranking if retention_met else 0,
            )
        )
    return out
