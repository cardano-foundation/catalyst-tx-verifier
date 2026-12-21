"""The Standard's own tables and worked examples, reproduced by the tool."""

from datetime import datetime, timezone
from fractions import Fraction

import pytest

from catalyst_tx_verifier import payments
from catalyst_tx_verifier.counting import count_period
from catalyst_tx_verifier.models.measures import Credit
from catalyst_tx_verifier.money import LOVELACE
from catalyst_tx_verifier.schedule import assess_rhythm, build_schedule, epoch_floors

from helpers import DELIVERY, PARAMS, day, epoch_time

A = LOVELACE
UTC = timezone.utc
AWARDS = (50_000, 75_000, 100_000, 150_000, 200_000)


@pytest.mark.parametrize(
    "cat,floors,wallets",
    [
        ("oracles", (150, 184, 212, 260, 300), (15, 19, 22, 26, 30)),
        ("stablecoins", (180, 220, 255, 312, 360), (18, 22, 26, 32, 36)),
        ("cip113", (100, 122, 141, 173, 200), (10, 13, 15, 18, 20)),
        ("cip170", (50, 61, 71, 87, 100), (5, 7, 8, 9, 10)),
    ],
)
def test_floor_and_wallet_tables(cat, floors, wallets):  # §3.1, §6.1
    assert tuple(PARAMS.floor_ada(cat, a) for a in AWARDS) == floors
    assert tuple(PARAMS.wallets_required(cat, a) for a in AWARDS) == wallets


def test_ambitious_midpoints():  # §9.2
    mids = {k: c.ambitious_midpoint for k, c in PARAMS.categories.items()}
    assert mids == {"oracles": 675, "stablecoins": 775, "cip113": 460, "cip170": 230}


def test_program_dates():  # Additional Guidelines 1
    assert PARAMS.program_end == datetime(2027, 2, 23, 21, 44, 51, tzinfo=UTC)
    assert PARAMS.epoch_of(datetime(2027, 1, 15, 12, tzinfo=UTC)) == 680
    s = build_schedule(DELIVERY, PARAMS)
    assert (s.window_first, s.window_last, s.window_epochs, s.allowance) == (682, 687, 6, 1)
    assert not s.missed_deadline
    assert s.retention_start == PARAMS.epoch_start(688)
    assert s.retention_end == datetime(2027, 4, 24, 21, 44, 51, tzinfo=UTC)
    assert build_schedule(datetime(2027, 1, 16, tzinfo=UTC), PARAMS).missed_deadline  # §4.2


def test_earned_epochs():  # §7.3
    s = build_schedule(epoch_time(673), PARAMS)  # window 675..687 = 13 epochs
    assert (s.window_first, s.window_epochs, s.allowance) == (675, 13, 2)
    floors = list(epoch_floors(1300, s, PARAMS).values())
    assert floors[:7] == [50 * A] * 7 and floors[7:] == [100 * A] * 6  # middle epoch is gentle
    assert build_schedule(epoch_time(677), PARAMS).allowance == 2  # 9 epochs: 3 earned
    assert build_schedule(epoch_time(678), PARAMS).allowance == 1  # 8 epochs: 2 earned


def _rhythm(fees, target=600):
    s = build_schedule(DELIVERY, PARAMS)
    by_epoch = {682 + i: f * A for i, f in enumerate(fees)}
    total = sum(by_epoch.values())
    return assess_rhythm(by_epoch, target, total >= target * A, s, PARAMS, PARAMS.program_end), total


def _payment(fees, award=100_000, floor=212, target=600):
    r, total = _rhythm(fees, target)
    frac = r.factor * payments.climb(total, target, floor, True)
    return r, payments.adoption_payment(award, frac, PARAMS) / A


def test_epoch_floors_base_case():  # §7.1
    r, _ = _rhythm([0] * 6)
    assert [f // A for f in r.floors.values()] == [50, 50, 50, 100, 100, 100]


@pytest.mark.parametrize(
    "fees,misses,factor,approx",
    [
        ([50, 60, 70, 100, 100, 100], [], 1, 27_630),  # A
        ([50, 60, 70, 100, 90, 110], [686], 1, 27_630),  # B
        ([0, 0, 120, 120, 120, 120], [682, 683], Fraction(85, 100), 23_480),  # C
        ([70, 80, 90, 110, 120, 130], [], 1, 40_000),  # D
    ],
)
def test_adoption_worked_examples(fees, misses, factor, approx):  # §8.2
    r, pay = _payment(fees)
    assert r.misses == misses and r.factor == factor
    assert abs(pay - approx) < 10


def test_third_miss_and_below_floor():  # §8.2
    _, pay = _payment([0, 0, 0, 160, 160, 160])
    assert abs(pay - 19_960) < 10
    assert _payment([30] * 6)[1] == 0  # 180 ADA, below the 212 floor


def test_target_lock_waives_later_floors():  # §7.4
    r, _ = _rhythm([300, 300, 0, 0, 0, 0])
    assert r.target_reached_epoch == 683 and r.misses == []
    assert [e for e, s in r.status.items() if s == "waived"] == [684, 685, 686, 687]


def test_ranking_worked_example():  # §9.2 to §9.4
    teams = [
        ("oracle-small", "oracles", 50_000, 150, 825),
        ("oracle-large", "oracles", 200_000, 300, 1650),
        ("identity", "cip170", 50_000, 50, 395),
        ("stable", "stablecoins", 100_000, 255, 1000),
    ]
    cands = [
        (s, a, payments.ranking_score(c * A, f, a, PARAMS.categories[cat].ambitious_midpoint, PARAMS), True)
        for s, cat, a, f, c in teams
    ]
    scores = {slug: round(float(score), 2) for slug, _, score, _ in cands}
    assert scores == {"oracle-small": 1.0, "oracle-large": 1.0, "identity": 1.5, "stable": 0.68}
    winners = payments.rank_bonus(cands, PARAMS, cohort_size=10)
    assert [(w.slug, w.rank) for w in winners] == [("identity", 1), ("oracle-large", 2), ("oracle-small", 2)]
    assert [Fraction(w.bonus_ada) for w in winners] == [25_000, 100_000, 25_000]
    assert Fraction(winners[0].paid_at_ranking_ada) == 15_000


def test_bonus_pool_is_a_ceiling():  # §9.4
    cands = [(f"p{i}", 200_000, Fraction(5 - i), False) for i in range(5)]
    winners = payments.rank_bonus(cands, PARAMS, cohort_size=13)
    assert len(winners) == 4 and sum(Fraction(w.bonus_ada) for w in winners) == 400_000
    assert all(Fraction(w.paid_after_retention_ada) == 0 for w in winners)  # §9.5 pace not held


def test_tied_teams_get_the_same_bonus():  # §9.3, §9.4
    cands = [(s, 300_000, Fraction(1), True) for s in "abc"]
    winners = payments.rank_bonus(cands, PARAMS, cohort_size=7)  # 3 x 150,000 against a 400,000 pool
    assert [w.bonus_ada for w in winners] == ["133333.333333"] * 3
    assert all(
        Fraction(w.paid_at_ranking_ada) + Fraction(w.paid_after_retention_ada) == Fraction(w.bonus_ada)
        for w in winners
    )


def _credits(amounts):
    """amounts: [(wallet, ada, day)]"""
    return [
        Credit(tx=f"tx{i}", integration="cip113", wallet=w, lovelace=int(a * A), time=day(d), via="paid")
        for i, (w, a, d) in enumerate(amounts)
    ]


def test_concentration_example():  # A5.2 (559 of 639 ADA -> about 391)
    rows = [("coastal", 55.9, d) for d in range(10)] + [(f"w{d}", 8, d) for d in range(10)]
    pc = count_period(_credits(rows), 10, PARAMS)
    assert pc.eligible_total == 639 * A
    assert abs(pc.wallets["coastal"].counted / A - Fraction("391.325")) < Fraction(1, 1000)
    assert len(pc.wallets) == 11 and pc.wallet_minimum_met and not pc.capped_days


def test_daily_cap():  # §6.3
    rows = [(f"w{i}", 10, 0) for i in range(5)] + [(f"v{i}", 10, 1 + i) for i in range(5)]
    pc = count_period(_credits(rows), 5, PARAMS)
    assert pc.counted_total == 70 * A  # the 50 ADA day is cut to 20% of 100
    assert sum(i.counted for i in pc.items if i.time.date() == day(0).date()) == 20 * A


def test_kicker_pace_bounds():  # §10.1
    floor, ceiling = 212, PARAMS.ambitious_ceiling_ada("oracles", 100_000)
    assert payments.window_pace(60 * A, 6, floor, ceiling, PARAMS) == Fraction(212 * A, 6)
    assert payments.window_pace(9000 * A, 6, floor, ceiling, PARAMS) == ceiling * A / 6
    pace = payments.window_pace(600 * A, 6, floor, ceiling, PARAMS)
    assert pace == 100 * A
    assert payments.retention_met(600 * A, pace, PARAMS)
    assert not payments.retention_met(599 * A, pace, PARAMS)
