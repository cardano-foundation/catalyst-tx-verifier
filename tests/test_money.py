"""Whole lovelace: nothing is lost or created when an amount is shared or scaled."""

import random
from fractions import Fraction

from catalyst_tx_verifier.counting import count_period
from catalyst_tx_verifier.models.measures import Credit
from catalyst_tx_verifier.money import ada, ratio, split, whole

from helpers import PARAMS, day


def test_split():
    assert split(10, [1, 1, 1]) == [3, 3, 4]
    assert split(7, [0, 0]) == [0, 0] and split(0, [1, 2]) == [0, 0] and split(5, []) == []
    rng = random.Random(1)
    for _ in range(500):
        weights = [rng.randrange(1, 10**6) for _ in range(rng.randrange(1, 30))]
        total = rng.randrange(sum(weights) + 1)
        parts = split(total, weights)
        assert sum(parts) == total
        for part, weight in zip(parts, weights):
            assert 0 <= part <= weight and abs(part - Fraction(total * weight, sum(weights))) < 1


def test_rounding_is_half_up():
    assert [whole(Fraction(n, 2)) for n in (1, 2, 3)] == [1, 1, 2]
    assert ada(1) == "0.000001" and ada(0) == "0.000000"


def test_every_breakdown_adds_up():
    rng = random.Random(2)
    for _ in range(50):
        credits = [
            Credit(
                tx=f"t{i}",
                integration="cip113",
                wallet=f"w{min(i % 7, 3)}",
                time=day(rng.randrange(4)),
                lovelace=rng.randrange(160_000, 2_000_000),
                via="paid",
            )
            for i in range(40)
        ]
        pc = count_period(credits, 1, PARAMS)
        assert pc.discounted_total < pc.eligible_total and pc.capped_days  # both rules applied
        assert (
            pc.counted_total
            == sum(i.counted for i in pc.items)
            == sum(w.counted for w in pc.wallets.values())
        )
        assert pc.counted_total == pc.discounted_total - sum(pc.capped_days.values())
        assert all(i.counted <= i.eligible for i in pc.items)


def test_figures_are_plain_decimals():
    assert ratio(0, 8) == "0.00000000" and ratio(Fraction(67, 10**8), 8) == "0.00000067"
    assert ada(0) == "0.000000" and ada(1) == "0.000001"
