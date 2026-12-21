"""Counted fees for one integration over one measured period (§6.1 to §6.3, A5.2).

§6.4 order after eligibility: wallet minimum, concentration discount, daily cap. §6.5: the same
pass runs for every measured period, on that period's own totals.
"""

from __future__ import annotations

from fractions import Fraction

from .models.measures import Counted, PeriodCount, WalletCount
from .models.params import Params
from .money import split, whole


def _totals(groups: list, amounts: list[int]) -> dict:
    out: dict = {}
    for group, amount in zip(groups, amounts):
        out[group] = out.get(group, 0) + amount
    return out


def _reduced(groups: list, amounts: list[int], limits: dict) -> list[int]:
    """The amounts, each group's scaled down in proportion to add up to its limit."""
    out = list(amounts)
    for group, limit in limits.items():
        members = [i for i, g in enumerate(groups) if g == group]
        for i, part in zip(members, split(limit, [amounts[i] for i in members])):
            out[i] = part
    return out


def count_period(credits: list, wallet_minimum: int, params: Params) -> PeriodCount:
    """credits: eligibility credits of one integration inside one period."""
    credits = sorted(credits, key=lambda c: (c.time, c.tx, c.wallet))
    wallets = [c.wallet for c in credits]
    days = [c.time.date().isoformat() for c in credits]
    eligible = [c.lovelace for c in credits]
    total = sum(eligible)

    # §6.1 distinct external wallets (common-source groups count once, A5.1)
    per_wallet = _totals(wallets, eligible)

    # §6.2 beyond [35%] of the period total counts at [half]; the 35% is taken on the total
    # after eligibility and grouping, before any discount (A5.2). Spread proportionally.
    threshold = params.concentration.threshold * total
    kept = {
        w: whole(threshold + (amount - threshold) * params.concentration.factor)
        for w, amount in per_wallet.items()
        if amount > threshold
    }
    discounted = _reduced(wallets, eligible, kept)
    discounted_total = sum(discounted)

    # §6.3 no UTC day contributes more than [20%] of the (discounted) period total
    cap = whole(params.daily_cap.share * discounted_total)
    over_cap = {day: amount for day, amount in _totals(days, discounted).items() if amount > cap}
    counted = _reduced(days, discounted, dict.fromkeys(over_cap, cap))

    wallet_counted = _totals(wallets, counted)
    return PeriodCount(
        items=[
            Counted(
                tx=c.tx, wallet=c.wallet, time=c.time, eligible=c.lovelace, discounted=after, counted=amount
            )
            for c, after, amount in zip(credits, discounted, counted)
        ],
        eligible_total=total,
        discounted_total=discounted_total,
        counted_total=sum(counted),
        wallets={
            w: WalletCount(eligible=amount, counted=wallet_counted[w], share=Fraction(amount, total))
            for w, amount in per_wallet.items()
        },
        wallet_minimum=wallet_minimum,
        wallet_minimum_met=len(per_wallet) >= wallet_minimum,
        daily_cap=cap,
        capped_days={day: amount - cap for day, amount in over_cap.items()},
    )
