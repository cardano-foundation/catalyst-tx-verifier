"""Schedule and rhythm (§1.1, §4.2, §7; Additional Guidelines 1)."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction

from .models.enums import EpochStatus
from .models.measures import Rhythm, Schedule
from .models.params import Params
from .money import LOVELACE


def build_schedule(delivery: datetime, params: Params) -> Schedule:
    e = params.epoch_of(delivery)
    # §1.1: the entry epoch runs from delivery to the end of the first full epoch after it
    first = e + 2
    n = params.program.end_epoch - first + 1
    missed = delivery.date() > params.program.m1_deadline or n < params.rhythm.min_window_epochs
    earned = max(0, n - params.rhythm.min_window_epochs)
    # §7.3: [1] miss plus [1] more per [3] epochs earned, never more than [2]
    allowance = min(
        params.rhythm.max_allowance,
        params.rhythm.allowance + earned // params.rhythm.earned_epochs_per_extra_miss,
    )
    return Schedule(
        delivery=delivery,
        delivery_epoch=e,
        missed_deadline=missed,
        window_first=first,
        window_last=params.program.end_epoch,
        window_epochs=max(n, 0),
        allowance=allowance,
        period_end=params.program_end,
        retention_start=params.epoch_start(params.retention_first_epoch),
        retention_end=params.epoch_end(params.retention_last_epoch),
    )


def epoch_floors(target_ada: int, schedule: Schedule, params: Params) -> dict:
    """§7.3 floor per window epoch, in lovelace. The first half of the window (the middle
    epoch of an odd window included) carries half the pace, the rest the full pace.
    At [6] epochs this is §7.1: target/12 three times, then target/6 three times."""
    n = schedule.window_epochs
    pace = Fraction(target_ada * LOVELACE, n)
    gentle = (n + 1) // 2
    return {
        epoch: pace * (params.rhythm.gentle_floor_factor if i < gentle else 1)
        for i, epoch in enumerate(schedule.window_range)
    }


def assess_rhythm(
    by_epoch: dict, target_ada: int, target_met: bool, schedule: Schedule, params: Params, tip: datetime
) -> Rhythm:
    """by_epoch: counted fees per epoch over the whole measurement period (entry epoch included)."""
    floors = epoch_floors(target_ada, schedule, params)
    target = target_ada * LOVELACE
    reached, running = None, 0
    if target_met:  # reaching the target requires the wallet minimum (§6.1)
        for epoch in range(schedule.delivery_epoch, schedule.window_last + 1):
            running += by_epoch.get(epoch, 0)
            if running >= target:
                reached = epoch
                break
    status = {
        epoch: EpochStatus.WAIVED
        if reached is not None and epoch > reached  # §7.4
        else EpochStatus.PENDING
        if params.epoch_end(epoch) > tip
        else EpochStatus.MISSED
        if by_epoch.get(epoch, 0) < floor
        else EpochStatus.MET
        for epoch, floor in floors.items()
    }
    misses = [epoch for epoch, s in status.items() if s == EpochStatus.MISSED]
    beyond = max(0, len(misses) - schedule.allowance)
    return Rhythm(
        floors=floors,
        fees={e: by_epoch.get(e, 0) for e in floors},
        target_reached_epoch=reached,
        status=status,
        misses=misses,
        beyond_allowance=beyond,
        factor=(1 - params.rhythm.haircut) ** beyond,
    )
